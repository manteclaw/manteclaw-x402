#!/usr/bin/env python3
"""Native-vs-backfilled verdict label (Dec 29, 2026, kerrigan ask).

- Newly issued receipts carry verdict_label="native" inside the
  signed object.
- A receipt without the field (everything issued before the label
  existed) verifies as valid but reads verdict_label="backfilled":
  provenance not attested at issuance, not a validity failure.
- Tampering with the label breaks the signature, and the label is
  only reported authenticated once the signature verifies.
"""
import base64
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from Crypto.PublicKey import ECC
from Crypto.Signature import eddsa

_KEY = ECC.generate(curve="ed25519")
_SIGNER = eddsa.new(_KEY, "rfc8032")
_PUB_B64 = base64.b64encode(
    _KEY.public_key().export_key(format="raw")).decode()


def _sign(data):
    return _SIGNER.sign(data)


import receipts  # noqa: E402

receipts._SIGNER = (_sign, base64.b64decode(_PUB_B64))
receipts._SIGNER_TRIED = True
import receipt_verify  # noqa: E402


def _issue():
    return receipts.issue_receipt(
        rail_default="base", network_hint="eip155:8453",
        resource="/defi/gas-tracker", method="GET",
        response_body=b'{"ok":true}',
        settle={"network": "eip155:8453", "amount": "10000",
                "asset": "USDC", "payer": "0x" + "b" * 40,
                "transaction": "0x" + "1" * 64},
        accepted={}, fingerprint="f" * 64,
        pay_to_default="0x" + "a" * 40,
        req_digest="2" * 64)


def _verify(receipt):
    return receipt_verify.verify_presented(
        receipts.header_value(receipt),
        default_public_key_b64=_PUB_B64)


def test_native_label_issued_and_authenticated():
    r = _issue()
    assert r["verdict_label"] == "native"
    out = _verify(r)
    assert out["valid"] is True, out
    assert out["verdict_label"] == "native"
    assert out["verdict_label_authenticated"] is True
    assert out["receipt"]["verdict_label"] == "native"


def test_legacy_unlabeled_receipt_reads_backfilled_but_valid():
    r = _issue()
    legacy = {k: v for k, v in r.items()
              if k not in ("verdict_label", "signature")}
    signed = json.dumps(legacy, separators=(",", ":"),
                        ensure_ascii=False).encode()
    legacy["signature"] = base64.b64encode(
        _sign(signed)).decode()
    out = _verify(legacy)
    assert out["valid"] is True, out
    assert out["verdict_label"] == "backfilled"
    assert out["verdict_label_authenticated"] is True


def test_tampered_label_breaks_signature():
    r = _issue()
    r["verdict_label"] = "backfilled"
    out = _verify(r)
    assert out["valid"] is False
    assert out["verdict"] == "bad_signature"
    assert out["verdict_label_authenticated"] is False


def test_public_material_states_reading_rule():
    pm = receipts.public_material()
    assert "backfilled" in pm["verdict_label"]["backfilled"]
    assert "bound in the signature" in pm["verdict_label"]["native"]


if __name__ == "__main__":
    test_native_label_issued_and_authenticated()
    test_legacy_unlabeled_receipt_reads_backfilled_but_valid()
    test_tampered_label_breaks_signature()
    test_public_material_states_reading_rule()
    print("verdict label tests: 4/4 PASS")
