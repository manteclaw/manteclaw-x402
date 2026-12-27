"""Targeted tests for Worker A rail medium/low fixes (Dec 27, 2026).

Rail modules import the x402 SDK / httpx, which are not installed in
this environment, so helpers are extracted by AST and exec'd with a
stub namespace. Run: python3 -m unittest tests.test_rail_medium_fixes
"""
import ast
import ipaddress
import os
import pathlib
import re
import threading
import time
import types
import unittest
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parent.parent


def extract(path, names, extra=None):
    src = (ROOT / path).read_text()
    tree = ast.parse(src)
    ns = {"re": re, "ipaddress": ipaddress, "os": os, "time": time,
          "threading": threading, "urllib": urllib.parse}
    if extra:
        ns.update(extra)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name in names:
            code = compile(ast.Module(body=[node], type_ignores=[]),
                           str(path), "exec")
            exec(code, ns)
    missing = [n for n in names if n not in ns]
    assert not missing, f"{path}: missing {missing}"
    return ns


class SanitizeUrl(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ns = extract("polygon/polygon_lib.py",
                         ["_sanitize_upstream_url", "_safe_url",
                          "_safe_err", "_trusted_client_ip"])

    def test_traversal_and_injection_neutralized(self):
        f = self.ns["_sanitize_upstream_url"]
        out = f("https://api.example.com/v1/../../admin")
        self.assertNotIn("..", urllib.parse.urlsplit(out).path.split("/"))
        self.assertIn("%2E%2E", out)
        out = f("https://api.example.com/tvl/a%2Fb%3Fx%3D1")
        self.assertIn("a%2Fb%3Fx", out)
        out = f("https://api.example.com/x?q=1#frag")
        self.assertNotIn("frag", out)

    def test_private_and_credential_urls_rejected(self):
        f = self.ns["_sanitize_upstream_url"]
        for bad in ("http://127.0.0.1/admin",
                    "http://10.0.0.5/",
                    "http://169.254.169.254/latest/meta-data",
                    "https://user:pass@api.example.com/",
                    "file:///etc/passwd",
                    "http://localhost:8080/"):
            self.assertIsNone(f(bad), bad)
        self.assertIsNotNone(
            f("http://127.0.0.1:8545/", allow_private=True))

    def test_safe_err_redacts(self):
        err = self.ns["_safe_err"](
            Exception("GET https://rpc.example.com/v2/SECRETKEY"
                      "?api_key=abc123 failed token=xyz"))
        self.assertNotIn("SECRETKEY", err)
        self.assertNotIn("abc123", err)
        self.assertIn("https://rpc.example.com", err)
        self.assertEqual(self.ns["_safe_url"](
            "https://rpc.example.com:8443/v2/key?x=1"),
            "https://rpc.example.com:8443")


class TrustedClientIp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = staticmethod(extract(
            "polygon/polygon_lib.py",
            ["_trusted_client_ip"])["_trusted_client_ip"])

    def req(self, peer, headers):
        return types.SimpleNamespace(
            client=types.SimpleNamespace(host=peer), headers=headers)

    def test_spoofed_xff_ignored_from_public_peer(self):
        os.environ.pop("FLY_APP_NAME", None)
        r = self.req("203.0.113.9", {"x-forwarded-for": "1.2.3.4",
                                     "fly-client-ip": "5.6.7.8"})
        self.assertEqual(self.f(r), "203.0.113.9")

    def test_xff_trusted_from_loopback_proxy(self):
        r = self.req("127.0.0.1", {"x-forwarded-for": "1.2.3.4"})
        self.assertEqual(self.f(r), "1.2.3.4")
        r = self.req("127.0.0.1", {"x-forwarded-for": "not-an-ip"})
        self.assertEqual(self.f(r), "127.0.0.1")

    def test_fly_header_only_on_fly(self):
        os.environ["FLY_APP_NAME"] = "test"
        try:
            r = self.req("203.0.113.9", {"fly-client-ip": "5.6.7.8"})
            self.assertEqual(self.f(r), "5.6.7.8")
        finally:
            os.environ.pop("FLY_APP_NAME", None)


class FrontProxy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ns = extract("consolidated/front_proxy.py",
                         ["_route", "_forward_headers"],
                         {"HOST_TO_RAIL": {
                             "manteclaw-x402-solana.fly.dev": "solana"},
                          "HOP_BY_HOP": {"connection", "keep-alive"}})

    def test_rail_header_cannot_override_host(self):
        route = self.ns["_route"]
        self.assertEqual(route({"host": "manteclaw-x402-solana.fly.dev",
                                "x-manteclaw-rail": "base"})[0], "solana")
        # unknown host + rail header: default base, header ignored
        self.assertEqual(route({"host": "example.com",
                                "x-manteclaw-rail": "solana"})[0], "base")

    def test_xff_overwritten_with_edge_ip(self):
        out = self.ns["_forward_headers"](
            {"x-forwarded-for": "1.2.3.4",
             "x-manteclaw-rail": "base", "accept": "*/*",
             "host": "manteclaw-x402-solana.fly.dev"},
            "solana", client_ip="9.9.9.9")
        self.assertEqual(out.get("x-forwarded-for"), "9.9.9.9")
        self.assertNotIn("x-manteclaw-rail", out)


class DiscountReserve(unittest.TestCase):
    def test_reservation_is_atomic_bound(self):
        ns = extract("server-v5.py",
                     ["_discount_reserve", "_discount_release"],
                     {"INTRO_OFFER_LIMIT": 2,
                      "_discount_lock": threading.Lock(),
                      "_discount_reservations": {}, "_DISCOUNT_RESERVATION_TTL": 600,
                      "_discount_store_load": lambda: {"payer": 1}})
        self.assertTrue(ns["_discount_reserve"]("payer"))
        # settled 1 + reserved 1 = limit 2: next reserve fails
        self.assertFalse(ns["_discount_reserve"]("payer"))
        ns["_discount_release"]("payer")
        self.assertTrue(ns["_discount_reserve"]("payer"))


class BrowseWalletDay(unittest.TestCase):
    def test_new_session_does_not_reset(self):
        ns = extract("polygon/server-polygon.py",
                     ["_browse_budget_ok"],
                     {"_browse_usage": {}, "_siwx_lock": threading.Lock(),
                      "_BROWSE_MAX_CALLS_PER_SESSION": 3,
                      "_BROWSE_MAX_CALLS_PER_MINUTE": 100})
        ok = ns["_browse_budget_ok"]
        # different session_exp (re-sign) must not reset the cap
        self.assertTrue(ok("0xabc", 111))
        self.assertTrue(ok("0xabc", 222))
        self.assertTrue(ok("0xabc", 333))
        self.assertFalse(ok("0xabc", 444))
        self.assertTrue(ok("0xdef", 444))


class A2aAdmit(unittest.TestCase):
    def test_rate_cap(self):
        ns = extract("polygon/server-polygon.py", ["_a2a_admit"],
                     {"_A2A_RATE": {},
                      "_trusted_client_ip": lambda r: "1.2.3.4"})
        admit = ns["_a2a_admit"]
        for _ in range(60):
            self.assertTrue(admit(None))
        self.assertFalse(admit(None))


if __name__ == "__main__":
    unittest.main()
