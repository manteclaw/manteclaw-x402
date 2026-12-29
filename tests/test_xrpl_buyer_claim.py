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

class XrplMeasureEvents(unittest.TestCase):
    """Stage-2 prep: XRPL sample/paid measurement wiring."""

    def test_sample_to_paid_conversion_readout(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, cfg = _store(tmp, measure=True)
            self.assertTrue(store.record_event(
                "sample", WALLET, "xrpl", path="/x", now=NOW, cfg=cfg))
            self.assertTrue(store.record_event(
                "paid", WALLET, "xrpl", path="/y",
                now=NOW + 3600, cfg=cfg))
            out = store.readout(days=7, now=NOW + 7200, cfg=cfg)
            self.assertNotIn(WALLET, str(out))
            # readout pools rails (no per-rail split yet)
            self.assertEqual(
                out["variants"]["all"]["sample_to_paid_wallets"], 1)

    def test_excluded_wallet_records_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, cfg = _store(tmp, measure=True)
            cfg["exclude"] = {bf.wallet_key("xrpl", WALLET)}
            self.assertFalse(store.record_event(
                "paid", WALLET, "xrpl", now=NOW, cfg=cfg))

    def test_wiring_source_gates(self):
        src = (_root / "xrpl" / "server-xrpl.py").read_text()
        # helper: measure-gated, fail-open, rail pinned
        self.assertIn('not _BF_CFG.get("measure")', src)
        self.assertIn('record_event(kind, wallet, "xrpl"', src)
        # sample only on served (<400) free sample
        self.assertIn('_bf_record("sample", rec["wallet"]', src)
        # paid only after settlement-proof guard, payer from header
        paid = src.split('_bf_record("paid"', 1)[0]
        self.assertIn("settlement_unresolved_do_not_repay",
                      paid[-3000:])
        self.assertIn("payer_from_headers(request.headers)", src)


class XrplClaimCreditsHonored(unittest.TestCase):
    """Item 5: XRPL _sample_consume honors claim credits (flag-
    gated), mirroring Base; own pay-to wallet excluded.

    The real _sample_consume/_sample_refund are extracted from
    xrpl/server-xrpl.py by AST and exec'd against stub globals,
    so these tests exercise the shipped code, not a copy.
    """

    BUYER = "rBuyerDummyWalletForTests1111111"  # dummy string only

    def _harness(self, tmp, claim=True, extra_ok=True, credits=2,
                 registry_claim=True):
        import ast
        import threading
        src = (_root / "xrpl" / "server-xrpl.py").read_text()
        tree = ast.parse(src)
        wanted = {"_sample_consume", "_sample_refund"}
        nodes = [n for n in tree.body
                 if isinstance(n, ast.FunctionDef)
                 and n.name in wanted]
        self.assertEqual({n.name for n in nodes}, wanted)
        store, cfg = _store(
            tmp, claim_enabled=claim, measure=True,
            extra_local_ok=extra_ok)
        if claim and credits:
            status, _ = bf.record_session_claim(
                store, self.BUYER, "xrpl", label="tester",
                now=NOW, cfg=cfg)
            self.assertEqual(status, 200)
            # credits are rail-keyed: no Base credit leaks in
            self.assertEqual(
                store.credits_for(self.BUYER, "xrpl", now=NOW),
                credits)
            self.assertEqual(
                store.credits_for(self.BUYER, "base", now=NOW), 0)
        # credits_for() in the server uses wall-clock today; pin
        # the store lookup to the claim day for the test.
        real_credits = store.credits_for
        store.credits_for = lambda w, r="base", now=None: \
            real_credits(w, r, now=NOW)

        class _Receipts:
            def __init__(self):
                self.claims = []
                self.releases = []

            def claim_sample(self, key, day):
                self.claims.append((key, day))
                return registry_claim

            def release_sample(self, key, day):
                self.releases.append((key, day))
                return True

        receipts = _Receipts()
        g = {
            "sys": sys,
            "_sample_day": lambda: "2027-01-01",
            "_sample_lock": threading.Lock(),
            "_sample_usage": {},
            "_sample_refunds": {},
            "_sample_skip_claim": set(),
            "_SAMPLE_PER_WALLET_PER_DAY": 1,
            "_SAMPLE_PER_IP_PER_DAY": 10,
            "_SAMPLE_MAX_REFUNDS": 3,
            "_receipts": receipts,
            "_BF": bf,
            "_BF_CFG": cfg,
            "_bf_store": lambda: store,
        }
        code = compile(ast.Module(body=nodes, type_ignores=[]),
                       "server-xrpl.py", "exec")
        exec(code, g)  # noqa: S102 - our own source, extracted
        return g, receipts, store, cfg

    def test_claim_credits_allow_3_then_exhausted(self):
        with tempfile.TemporaryDirectory() as tmp:
            g, receipts, _, _ = self._harness(tmp)
            consume = g["_sample_consume"]
            results = [consume(self.BUYER, "1.2.3.4")
                       for _ in range(4)]
            self.assertEqual(
                results,
                [(True, None)] * 3 + [(False, "wallet")])
            # registry claim covers slot 1 only
            self.assertEqual(len(receipts.claims), 1)
            self.assertEqual(receipts.claims[0][0],
                             "xrpl:" + self.BUYER)

    def test_extra_local_gate_off_caps_at_1(self):
        # Soak safety: claim on but EXTRA_SAMPLES_LOCAL_OK off ->
        # credit unspendable past slot 1, exactly as Base.
        with tempfile.TemporaryDirectory() as tmp:
            g, receipts, _, _ = self._harness(tmp, extra_ok=False)
            consume = g["_sample_consume"]
            self.assertEqual(consume(self.BUYER, "1.2.3.4"),
                             (True, None))
            self.assertEqual(consume(self.BUYER, "1.2.3.4"),
                             (False, "wallet"))
            self.assertEqual(len(receipts.claims), 1)

    def test_claim_flag_off_unchanged_1_per_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            g, receipts, _, _ = self._harness(tmp, claim=False)
            consume = g["_sample_consume"]
            self.assertEqual(consume(self.BUYER, "1.2.3.4"),
                             (True, None))
            self.assertEqual(consume(self.BUYER, "1.2.3.4"),
                             (False, "wallet"))
            self.assertEqual(len(receipts.claims), 1)

    def test_registry_false_blocks_and_no_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            g, receipts, _, _ = self._harness(
                tmp, registry_claim=False)
            consume = g["_sample_consume"]
            self.assertEqual(consume(self.BUYER, "1.2.3.4"),
                             (False, "wallet"))
            # usage pinned at limit: retry cannot slip past
            self.assertEqual(consume(self.BUYER, "1.2.3.4"),
                             (False, "wallet"))
            self.assertEqual(len(receipts.claims), 1)

    def test_refund_slot2_does_not_release_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            g, receipts, _, _ = self._harness(tmp)
            consume, refund = (g["_sample_consume"],
                               g["_sample_refund"])
            self.assertTrue(consume(self.BUYER, "1.2.3.4")[0])
            self.assertTrue(consume(self.BUYER, "1.2.3.4")[0])
            refund(self.BUYER, "1.2.3.4")  # slot-2 sample errored
            self.assertEqual(receipts.releases, [])
            # refunded slot is spendable again, still no new
            # registry claim, cap still 3 total served slots
            self.assertTrue(consume(self.BUYER, "1.2.3.4")[0])
            self.assertTrue(consume(self.BUYER, "1.2.3.4")[0])
            self.assertEqual(consume(self.BUYER, "1.2.3.4"),
                             (False, "wallet"))
            self.assertEqual(len(receipts.claims), 1)

    def test_own_payto_wallet_excluded(self):
        # WALLET above is the public XRPL pay-to. It must be in
        # fly.toml's exclude list AND excluded in code (PAY_TO),
        # so env edits cannot re-pollute the funnel.
        fly = (_root / "fly.toml").read_text()
        self.assertIn(f"xrpl:{WALLET}", fly)
        src = (_root / "xrpl" / "server-xrpl.py").read_text()
        self.assertIn('_BF.wallet_key("xrpl", PAY_TO)', src)
        cfg = bf.config(
            {"BUYER_FUNNEL_EXCLUDE_WALLETS": f"xrpl:{WALLET}"})
        with tempfile.TemporaryDirectory() as tmp:
            store = bf.Store(
                path=str(pathlib.Path(tmp) / "bf.db"), cfg=cfg)
            self.assertFalse(store.record_event(
                "paid", WALLET, "xrpl", now=NOW,
                cfg={**cfg, "measure": True}))

    def test_terms_advertise_claim_only_when_enabled(self):
        src = (_root / "xrpl" / "server-xrpl.py").read_text()
        terms = src.split("def _free_sample_terms", 1)[1][:4000]
        self.assertIn('"buyerClaim"', terms)
        self.assertIn('get("claim_enabled")', terms)
        self.assertIn("/buyer-claim/session", terms)


if __name__ == "__main__":
    unittest.main()
