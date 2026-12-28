"""Tests for buyer_funnel. Run: python3 -m unittest test_buyer_funnel
EVM/Solana signature tests use the server venv's eth_account /
cryptography and skip cleanly if absent."""
import json
import os
import tempfile
import time
import unittest

import buyer_funnel as bf

NOW = 1798761600.0  # 2027-01-01T00:00:00Z-ish, fixed


def cfg(**over):
    env = {}
    base = bf.config(env)
    base.update(over)
    return base


def store(tmp, **over):
    c = cfg(**over)
    return bf.Store(os.path.join(tmp, "bf.db"), cfg=c), c


class ConfigAndVariant(unittest.TestCase):
    def test_defaults_unchanged(self):
        c = bf.config({})
        self.assertFalse(c["claim_enabled"])
        self.assertFalse(c["ab_enabled"])
        self.assertEqual(c["base_calls"], 1)
        for i in range(50):
            w = f"0x{i:040x}"
            self.assertEqual(bf.effective_limit(w, "base", c), 1)

    def test_env_clamps(self):
        c = bf.config({"SAMPLE_CALLS_PER_DAY": "99",
                       "SAMPLE_AB_TREATMENT_CALLS_PER_DAY": "x",
                       "BUYER_CLAIM_SAMPLE_CREDITS": "-3"})
        self.assertEqual(c["base_calls"], 10)
        self.assertEqual(c["treatment_calls"], 3)
        self.assertEqual(c["claim_credits"], 0)

    def test_variant_stable_and_split(self):
        c = cfg(ab_enabled=True)
        seen = {"control": 0, "treatment": 0}
        for i in range(400):
            w = f"0x{i:040x}"
            v = bf.variant_for(w, "base", c)
            self.assertEqual(v, bf.variant_for(w.upper().replace(
                "0X", "0x"), "base", c))
            seen[v] += 1
        self.assertTrue(140 < seen["treatment"] < 260, seen)

    def test_ab_limits_and_local_gate(self):
        c = cfg(ab_enabled=True)
        tw = next(f"0x{i:040x}" for i in range(100)
                  if bf.variant_for(f"0x{i:040x}", "base", c)
                  == "treatment")
        cw = next(f"0x{i:040x}" for i in range(100)
                  if bf.variant_for(f"0x{i:040x}", "base", c)
                  == "control")
        self.assertEqual(bf.sample_limit(tw, "base", c), 3)
        self.assertEqual(bf.sample_limit(cw, "base", c), 1)
        # Without the single-machine acknowledgement, cap stays 1.
        self.assertEqual(bf.effective_limit(tw, "base", c), 1)
        c2 = cfg(ab_enabled=True, extra_local_ok=True)
        self.assertEqual(bf.effective_limit(tw, "base", c2), 3)
        self.assertEqual(
            bf.effective_limit(cw, "base", c2, credits=2), 3)


class ClaimStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_once_per_day_credit_next_day(self):
        s, c = store(self.tmp, claim_enabled=True)
        w = "0x" + "ab" * 20
        r = s.claim(w, "base", "acme-agent", "a@b.example",
                    now=NOW, cfg=c)
        self.assertEqual(r["status"], "claimed")
        self.assertEqual(r["credits_granted"], 2)
        self.assertEqual(s.credits_for(w, "base", now=NOW), 2)
        r2 = s.claim(w, "base", "other", "", now=NOW + 60, cfg=c)
        self.assertEqual(r2["status"], "already_claimed_today")
        self.assertEqual(r2["credits_granted"], 0)
        r3 = s.claim(w, "base", "acme-agent", "", now=NOW + 86400,
                     cfg=c)
        self.assertEqual(r3["status"], "claimed")
        self.assertTrue(s.is_identified(w, "base"))

    def test_label_sanitization(self):
        s, c = store(self.tmp, claim_enabled=True)
        with self.assertRaises(ValueError):
            s.claim("0x" + "cd" * 20, "base", "bad\nlabel", "",
                    now=NOW, cfg=c)
        with self.assertRaises(ValueError):
            bf.sanitize_contact("x" * 200)


class SignatureClaim(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_disabled_is_404(self):
        s, c = store(self.tmp)  # claim_enabled False
        status, _ = bf.verify_and_claim(
            s, "0x" + "ab" * 20, "base", "msg", "0x00", cfg=c)
        self.assertEqual(status, 404)

    def test_evm_eip191_roundtrip_and_replay(self):
        try:
            from eth_account import Account
            from eth_account.messages import encode_defunct
        except ImportError:
            self.skipTest("eth_account not installed")
        s, c = store(self.tmp, claim_enabled=True,
                     extra_local_ok=True)
        acct = Account.create()
        ch = bf.make_challenge(acct.address, "base", "acme",
                               "a@b.example", now=NOW)
        sig = acct.sign_message(
            encode_defunct(text=ch["message"])).signature.hex()
        status, payload = bf.verify_and_claim(
            s, acct.address, "base", ch["message"], sig,
            label="acme", contact="a@b.example", now=NOW + 5, cfg=c)
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["credits_granted"], 2)
        self.assertEqual(payload["sample_calls_today"], 3)
        self.assertNotIn("a@b.example", json.dumps(payload))
        # Replay of the same signed message: nonce consumed.
        status, payload = bf.verify_and_claim(
            s, acct.address, "base", ch["message"], sig,
            label="acme", contact="a@b.example", now=NOW + 6, cfg=c)
        self.assertEqual(status, 400)
        self.assertIn("replay", payload["error"])

    def test_tampered_label_and_expiry_rejected(self):
        try:
            from eth_account import Account
            from eth_account.messages import encode_defunct
        except ImportError:
            self.skipTest("eth_account not installed")
        s, c = store(self.tmp, claim_enabled=True)
        acct = Account.create()
        ch = bf.make_challenge(acct.address, "base", "acme", "",
                               now=NOW)
        sig = acct.sign_message(
            encode_defunct(text=ch["message"])).signature.hex()
        # Label swapped after signing.
        status, _ = bf.verify_and_claim(
            s, acct.address, "base", ch["message"], sig,
            label="evil", now=NOW + 5, cfg=c)
        self.assertEqual(status, 400)
        # Expired challenge.
        status, _ = bf.verify_and_claim(
            s, acct.address, "base", ch["message"], sig,
            label="acme", now=NOW + bf.NONCE_TTL_SECONDS + 1, cfg=c)
        self.assertEqual(status, 400)
        # Wrong signer.
        other = Account.create()
        ch2 = bf.make_challenge(acct.address, "base", "acme", "",
                                now=NOW)
        bad = other.sign_message(
            encode_defunct(text=ch2["message"])).signature.hex()
        status, _ = bf.verify_and_claim(
            s, acct.address, "base", ch2["message"], bad,
            label="acme", now=NOW + 5, cfg=c)
        self.assertEqual(status, 401)

    def test_solana_ed25519_roundtrip(self):
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 \
                import Ed25519PrivateKey
            from cryptography.hazmat.primitives import serialization
        except ImportError:
            self.skipTest("cryptography not installed")
        s, c = store(self.tmp, claim_enabled=True)
        key = Ed25519PrivateKey.generate()
        pub = key.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw)
        # base58-encode pubkey
        n = int.from_bytes(pub, "big")
        enc = ""
        while n:
            n, r = divmod(n, 58)
            enc = bf._B58[r] + enc
        address = "1" * (len(pub) - len(pub.lstrip(b"\0"))) + enc
        ch = bf.make_challenge(address, "solana", "sol-agent", "",
                               now=NOW)
        sig = key.sign(ch["message"].encode()).hex()
        status, payload = bf.verify_and_claim(
            s, address, "solana", ch["message"], sig,
            label="sol-agent", now=NOW + 5, cfg=c)
        self.assertEqual(status, 200, payload)

    def test_xrpl_cardano_honestly_unsupported(self):
        s, c = store(self.tmp, claim_enabled=True)
        for rail, wallet in (("xrpl", "rExampleClassicAddress"),
                             ("cardano", "addr1example")):
            ch = bf.make_challenge(wallet, rail, "x", "", now=NOW)
            status, payload = bf.verify_and_claim(
                s, wallet, rail, ch["message"], "00",
                label="x", now=NOW + 5, cfg=c)
            self.assertEqual(status, 501)
            self.assertIn("/buyer-claim/session", payload["error"])
        # Session path (wallet already verified by rail connect):
        status, payload = bf.record_session_claim(
            s, "rExampleClassicAddress", "xrpl", "xrpl-payer", "",
            now=NOW, cfg=c)
        self.assertEqual(status, 200, payload)
        self.assertTrue(s.is_identified(
            "rExampleClassicAddress", "xrpl"))


class Readout(unittest.TestCase):
    def test_conversion_aggregate_only(self):
        tmp = tempfile.mkdtemp()
        s, c = store(tmp, claim_enabled=True, ab_enabled=True)
        wallets = [f"0x{i:040x}" for i in range(20)]
        for w in wallets:
            s.record_event("sample", w, "base", path="/dex/chains",
                           now=NOW, cfg=c)
        for w in wallets[:5]:  # 5 convert after sampling
            s.record_event("paid", w, "base", now=NOW + 3600, cfg=c)
        s.record_event("paid", wallets[10], "base",
                       now=NOW - 3600, cfg=c)  # paid BEFORE sample
        s.claim(wallets[0], "base", "acme", "secret@x.example",
                now=NOW, cfg=c)
        out = s.readout(days=7, now=NOW + 86400, cfg=c)
        blob = json.dumps(out)
        for w in wallets:
            self.assertNotIn(w, blob)
        self.assertNotIn("secret@x.example", blob)
        self.assertNotIn("acme", blob)
        allv = out["variants"]["all"]
        self.assertEqual(allv["sample_wallets"], 20)
        self.assertEqual(allv["sample_to_paid_wallets"], 5)
        self.assertEqual(allv["sample_to_paid_rate"], 0.25)
        self.assertEqual(allv["identified_paid_wallets"], 1)
        total = sum(out["variants"][v]["sample_wallets"]
                    for v in ("control", "treatment"))
        self.assertEqual(total, 20)

    def test_excluded_wallets_not_recorded(self):
        tmp = tempfile.mkdtemp()
        w = "0x" + "ef" * 20
        c = bf.config({"BUYER_FUNNEL_EXCLUDE_WALLETS": w})
        s = bf.Store(os.path.join(tmp, "bf.db"), cfg=c)
        self.assertFalse(s.record_event("paid", w, "base", now=NOW,
                                        cfg=c))
        out = s.readout(days=7, now=NOW + 60, cfg=c)
        self.assertEqual(out["variants"]["all"]["paid_wallets"], 0)


if __name__ == "__main__":
    unittest.main()
