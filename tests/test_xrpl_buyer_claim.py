#!/usr/bin/env python3
"""XRPL buyer-claim session wiring (Dec 28, 2026, item 8).

The XRPL rail binds identity via its /x402/connect session
(publicKey derives address + signature verified there); the claim
route passes only the session wallet to record_session_claim.
Tests cover that path at module level plus the route's flag gate
in source (importing server-xrpl.py needs the rail venv).
Run: python3 -m unittest tests.test_xrpl_buyer_claim
"""
import pathlib
import sys
import tempfile
import unittest

_root = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_root / "xrpl"))

import buyer_funnel as bf  # noqa: E402

WALLET = "rPHoEiC7muKnc6AcyLw2xCLysethtVfdcM"  # public pay-to, dummy here
NOW = 1798761600.0


def _store(tmp, **over):
    cfg = bf.config({})
    cfg.update(over)
    return bf.Store(path=str(pathlib.Path(tmp) / "bf.db"), cfg=cfg), cfg


class XrplSessionClaim(unittest.TestCase):
    def test_flag_off_404(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, cfg = _store(tmp)  # claim_enabled defaults False
            status, _ = bf.record_session_claim(
                store, WALLET, "xrpl", label="tester", now=NOW, cfg=cfg)
            self.assertEqual(status, 404)

    def test_claim_then_repeat_409(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, cfg = _store(tmp, claim_enabled=True)
            status, result = bf.record_session_claim(
                store, WALLET, "xrpl", label="tester", now=NOW, cfg=cfg)
            self.assertEqual(status, 200)
            self.assertEqual(result["status"], "claimed")
            self.assertTrue(store.is_identified(WALLET, "xrpl"))
            status2, result2 = bf.record_session_claim(
                store, WALLET, "xrpl", label="other", now=NOW + 60,
                cfg=cfg)
            self.assertEqual(status2, 409)
            self.assertEqual(result2["credits_granted"], 0)

    def test_readout_aggregate_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, cfg = _store(tmp, claim_enabled=True, measure=True)
            bf.record_session_claim(store, WALLET, "xrpl",
                                    label="tester", now=NOW, cfg=cfg)
            out = store.readout(days=7, now=NOW + 3600, cfg=cfg)
            self.assertNotIn(WALLET, str(out))
            self.assertNotIn("tester", str(out))

    def test_route_source_gates(self):
        src = (_root / "xrpl" / "server-xrpl.py").read_text()
        self.assertIn('@app.post("/buyer-claim/session"', src)
        self.assertIn('rec["wallet"], "xrpl"', src)
        self.assertIn('not _BF_CFG.get("claim_enabled")', src)
        # wallet must never come from the request body
        route = src.split("/buyer-claim/session", 1)[1][:3000]
        self.assertNotIn('body.get("wallet")', route)
        self.assertNotIn('body.get("address")', route)


if __name__ == "__main__":
    unittest.main()
