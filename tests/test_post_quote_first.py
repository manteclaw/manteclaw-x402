#!/usr/bin/env python3
"""POST quote-first + Voidpay HMAC scoping (Dec 28, 2026, item 9).

Plain-assert, no network/payment:
    python3 tests/test_post_quote_first.py
A fake upstream rail records what the proxy forwards and answers a
402 challenge; assertions cover: direct unpaid POST -> translated
GET -> 402 quote (incl. Base /defi/gas-tracker, no longer 401),
Voidpay gateway POST still HMAC-gated, unpaid invalid body still
quotes, paid invalid body rejected 400 before forwarding (no
settlement), native free POST routes untouched.
"""
import asyncio
import importlib.util
import json
import pathlib
import sys
import types

_httpx = types.ModuleType("httpx")
_httpx.AsyncClient = object
_httpx.Timeout = lambda **kw: None
_httpx.Limits = lambda **kw: None
_httpx.TimeoutException = type("TimeoutException", (Exception,), {})
_httpx.HTTPError = type("HTTPError", (Exception,), {})
sys.modules.setdefault("httpx", _httpx)

_root = pathlib.Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "front_proxy", _root / "consolidated" / "front_proxy.py")
fp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fp)
fp.FUNNEL_ENABLED = False

CALLS = []


class _FakeResp:
    status_code = 402
    headers = {"content-type": "application/json",
               "payment-required": "e30="}
    content = b'{"x402Version":2,"accepts":[{"amount":"10000"}]}'

    async def aiter_bytes(self):
        yield self.content


class _FakeStream:
    def __init__(self, method, url, headers, content):
        CALLS.append({"method": method, "url": url,
                      "headers": headers, "content": content})

    async def __aenter__(self):
        return _FakeResp()

    async def __aexit__(self, *exc):
        return False


class _FakeClient:
    def stream(self, method, url, headers=None, content=None):
        return _FakeStream(method, url, headers, content)

    async def get(self, url, headers=None, timeout=None):
        CALLS.append({"method": "GET-reask", "url": url})
        return _FakeResp()


fp._client = _FakeClient()


def call(method, path, body=b"", headers=None, host="manteclaw-x402.fly.dev",
         query=b""):
    sent = []
    hdrs = [(b"host", host.encode())]
    for k, v in (headers or {}).items():
        hdrs.append((k.lower().encode(), v.encode()))
    if body:
        hdrs.append((b"content-type", b"application/json"))
        hdrs.append((b"content-length", str(len(body)).encode()))
    scope = {"type": "http", "method": method, "path": path,
             "query_string": query, "headers": hdrs,
             "client": ("203.0.113.9", 1234)}
    delivered = {"done": False}

    async def receive():
        if delivered["done"]:
            return {"type": "http.disconnect"}
        delivered["done"] = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(msg):
        sent.append(msg)

    asyncio.run(fp.app(scope, receive, send))
    status = next(m["status"] for m in sent
                  if m["type"] == "http.response.start")
    resp_headers = {k.decode(): v.decode() for m in sent
                    if m["type"] == "http.response.start"
                    for k, v in m.get("headers", [])}
    resp_body = b"".join(m.get("body", b"") for m in sent
                         if m["type"] == "http.response.body")
    return status, resp_headers, resp_body


def test_helpers():
    assert fp._is_voidpay_gateway({"x-voidpay-signature": "ab"})
    assert fp._is_voidpay_gateway({"x-voidpay-health-nonce": "n"})
    assert not fp._is_voidpay_gateway({"payment-signature": "x"})
    assert not fp._is_voidpay_gateway({})
    q, err = fp._post_quote_query("", b"{}")
    assert (q, err) == ("", None)
    q, err = fp._post_quote_query("a=1", b'{"a":2,"b":"x y","c":true,"d":3}')
    assert err is None and q == "a=1&b=x+y&c=true&d=3", q
    for bad in (b"not json", b"[1]", b'{"a":{"n":1}}', b'{"a":null}',
                b'{"bad key":1}'):
        _q, err = fp._post_quote_query("", bad)
        assert err, bad


def test_direct_post_unpaid_quotes_402():
    for host, path in [
            ("manteclaw-x402.fly.dev", "/defi/gas-tracker"),
            ("manteclaw-x402-solana.fly.dev", "/chain/slot"),
            ("manteclaw-x402-xrpl.fly.dev", "/xrpl/ledger"),
            ("manteclaw-x402-cardano.fly.dev", "/cardano/tip"),
            ("manteclaw-x402-polygon.fly.dev", "/chain/tip")]:
        CALLS.clear()
        status, _h, body = call("POST", path, b"{}", host=host)
        assert status == 402, (host, status, body)
        assert b"accepts" in body
        assert CALLS and CALLS[0]["method"] == "GET", CALLS
        assert CALLS[0]["content"] is None
        assert "content-length" not in CALLS[0]["headers"]


def test_post_body_fields_merge_to_query():
    CALLS.clear()
    status, _h, _b = call("POST", "/defi/token-price/0xabc",
                          b'{"days":7}', query=b"src=test")
    assert status == 402
    assert CALLS[0]["url"].endswith(
        "/defi/token-price/0xabc?src=test&days=7"), CALLS[0]["url"]


def test_unpaid_invalid_body_still_quotes():
    CALLS.clear()
    status, _h, body = call("POST", "/defi/gas-tracker", b"not json")
    assert status == 402 and b"accepts" in body, (status, body)
    assert CALLS[0]["method"] == "GET"


def test_paid_invalid_body_rejected_before_settlement():
    CALLS.clear()
    status, hdrs, body = call(
        "POST", "/defi/gas-tracker", b'{"a":{"nested":1}}',
        headers={"payment-signature": "dummy"})
    assert status == 400, (status, body)
    assert hdrs.get("x-manteclaw-not-charged") == "true"
    assert b"invalid_input" in body
    assert CALLS == [], "payment header must not reach the rail"


def test_voidpay_gateway_post_still_hmac_gated():
    CALLS.clear()
    status, _h, body = call(
        "POST", "/defi/gas-tracker", b'{"query":"gas"}',
        headers={"x-voidpay-signature": "deadbeef"})
    assert status == 401, (status, body)
    assert b"voidpay_signature_required" in body
    assert CALLS == []


def test_native_free_post_untouched():
    CALLS.clear()
    status, _h, _b = call("POST", "/bug-report", b'{"x":1}')
    assert CALLS and CALLS[0]["method"] == "POST", CALLS
    assert CALLS[0]["content"] == b'{"x":1}'


def test_free_get_surface_post_not_translated():
    CALLS.clear()
    call("POST", "/catalog", b"{}")
    assert CALLS and CALLS[0]["method"] == "POST", CALLS


if __name__ == "__main__":
    for name, fn in sorted(dict(globals()).items()):
        if name.startswith("test_"):
            fn()
            print(f"ok {name}")
    print("all post-quote-first tests passed")
