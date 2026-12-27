"""Replay fail-closed + canonical fingerprint tests (Dec 27, 2026).

Plain-assert, no pytest/starlette needed:
    python3 tests/test_replay_canonical.py
"""
import asyncio
import base64
import json
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["RECEIPTS_DIR"] = tempfile.mkdtemp(prefix="receipts-test-")
for _k in ("REGISTRY_URL", "REGISTRY_SECRET", "RECEIPT_SIGNING_KEY"):
    os.environ.pop(_k, None)

# Minimal starlette stub for attach()'s JSONResponse paths.
_star = types.ModuleType("starlette")
_resp = types.ModuleType("starlette.responses")


class _JSONResponse:
    def __init__(self, content, status_code=200):
        self.body = json.dumps(content).encode()
        self.status_code = status_code
        self.headers = {}


class _Response:
    def __init__(self, content=None, status_code=200, headers=None,
                 media_type=None):
        self.body = content
        self.status_code = status_code
        self.headers = headers or {}


_resp.JSONResponse = _JSONResponse
_resp.Response = _Response
_star.responses = _resp
sys.modules.setdefault("starlette", _star)
sys.modules.setdefault("starlette.responses", _resp)

import receipts  # noqa: E402
import receipt_verify  # noqa: E402

PAYLOAD = {
    "x402Version": 2,
    "accepted": {"scheme": "exact", "network": "eip155:8453",
                 "amount": "10000"},
    "payload": {
        "signature": "0x" + "Ab" * 65,
        "authorization": {
            "from": "0x" + "aB" * 20,
            "value": 10000,
            "nonce": "0x" + "CD" * 32,
            "validBefore": 1893456000,
        },
    },
}


def b64(obj, **kw):
    return base64.b64encode(
        json.dumps(obj, **kw).encode()).decode()


def test_canonical_variants_collide():
    base = receipts.canonical_payment_fingerprint(b64(PAYLOAD))
    variants = []
    # key order + whitespace
    reordered = {"payload": PAYLOAD["payload"],
                 "accepted": PAYLOAD["accepted"],
                 "x402Version": 2}
    variants.append(base64.b64encode(
        json.dumps(reordered, indent=3).encode()).decode())
    # base64 padding dropped / urlsafe / embedded whitespace
    v = b64(PAYLOAD)
    variants.append(v.rstrip("="))
    variants.append(base64.urlsafe_b64encode(
        json.dumps(PAYLOAD).encode()).decode())
    variants.append(v[:20] + " \n " + v[20:])
    # raw JSON presentation, unicode escape, number formats
    variants.append(json.dumps(PAYLOAD))
    variants.append(json.dumps(PAYLOAD).replace(
        '"exact"', '"ex\\u0061ct"'))
    variants.append(json.dumps(PAYLOAD).replace(
        '"value": 10000', '"value": 10000.0'))
    variants.append(json.dumps(PAYLOAD).replace(
        '"value": 10000', '"value": 1e4'))
    # hex case flips (signature / nonce / address)
    flipped = json.loads(json.dumps(PAYLOAD))
    flipped["payload"]["signature"] = \
        flipped["payload"]["signature"].upper().replace("0X", "0x")
    flipped["payload"]["authorization"]["nonce"] = \
        flipped["payload"]["authorization"]["nonce"].lower()
    flipped["payload"]["authorization"]["from"] = \
        flipped["payload"]["authorization"]["from"].lower()
    variants.append(b64(flipped))
    # duplicate keys, last wins (facilitator JSON.parse semantics)
    variants.append(
        '{"x402Version": 999, ' + json.dumps(PAYLOAD)[1:])
    for var in variants:
        assert receipts.canonical_payment_fingerprint(var) == base, var
    # a genuinely different payment must differ; "10000" != 10000
    other = json.loads(json.dumps(PAYLOAD))
    other["payload"]["authorization"]["nonce"] = "0x" + "ef" * 32
    assert receipts.canonical_payment_fingerprint(b64(other)) != base
    typed = json.loads(json.dumps(PAYLOAD))
    typed["payload"]["authorization"]["value"] = "10000"
    assert receipts.canonical_payment_fingerprint(b64(typed)) != base
    # binary-field encoding variants (Solana/Cardano tx, XRPL blob)
    tx = base64.b64encode(bytes(range(64))).decode()
    a = receipts.canonical_payment_fingerprint(
        b64({"payload": {"transaction": tx}}))
    b = receipts.canonical_payment_fingerprint(
        b64({"payload": {"transaction": tx.rstrip("=")}}))
    assert a == b
    blob = "AB" * 40
    assert receipts.canonical_payment_fingerprint(
        b64({"payload": {"transaction": blob}})) == \
        receipts.canonical_payment_fingerprint(
            b64({"payload": {"transaction": blob.lower()}}))
    print("canonical variants ok")


def test_legacy_still_checked():
    header = b64(PAYLOAD)
    fps = receipts.fingerprints_from_headers(
        {"payment-signature": header})
    assert fps[0] == receipts.canonical_payment_fingerprint(header)
    assert fps[1] == receipts.legacy_payment_fingerprint(header)
    # Pre-v2 record (legacy fingerprint only) still refuses an
    # exact re-presentation. (A re-encoded pre-v2 payment has no
    # canonical fingerprint on record; it is stopped by the
    # on-chain single-use scheme + attach()'s tx_known guard.)
    reg = receipts._registry()
    reg._by_fp[fps[1]] = {"fingerprint": fps[1]}
    try:
        assert receipts.is_any_used(
            receipts.fingerprints_from_headers(
                {"x-payment": header}))
    finally:
        reg._by_fp.pop(fps[1], None)
    assert receipts.payment_header_ambiguous({
        "payment-signature": header,
        "x-payment": b64({"payload": {"nonce": "0x" + "00" * 32}})})
    assert not receipts.payment_header_ambiguous({
        "payment-signature": header, "x-payment": header})
    print("legacy + ambiguous ok")


def test_shared_fail_closed():
    fp = "sha256:" + "0" * 64
    receipts._SHARED_CFG = ("https://registry.invalid", "s", "base")
    orig = receipts._shared_call_status
    try:
        for code, out in [(None, None), (500, {"error": "x"}),
                          (200, {"used": "yes"}), (200, None),
                          (404, {"used": False})]:
            receipts._shared_call_status = \
                lambda *a, _c=code, _o=out, **k: (_c, _o)
            try:
                receipts.is_used(fp)
                raise AssertionError(f"fail-open on {code} {out}")
            except receipts.ReplayStoreUnavailable:
                pass
        receipts._shared_call_status = \
            lambda *a, **k: (200, {"used": False})
        assert receipts.is_used(fp) is False
        receipts._shared_call_status = \
            lambda *a, **k: (200, {"used": True})
        assert receipts.is_used(fp) is True
    finally:
        receipts._shared_call_status = orig
        receipts._SHARED_CFG = False
        receipts._SHARED_USED.discard(fp)
    # Half-configured shared registry fails closed too.
    os.environ["REGISTRY_URL"] = "https://registry.invalid"
    try:
        receipts.is_used(fp)
        raise AssertionError("half-configured registry fail-open")
    except receipts.ReplayStoreUnavailable:
        pass
    finally:
        os.environ.pop("REGISTRY_URL", None)
    print("shared fail-closed ok")


def test_local_corrupt_fail_closed():
    d = tempfile.mkdtemp(prefix="receipts-corrupt-")
    with open(os.path.join(d, "used_settlements.jsonl"), "w") as f:
        f.write(json.dumps({"fingerprint": "sha256:aa"}) + "\n")
        f.write("{corrupt line\n")
    old = os.environ["RECEIPTS_DIR"]
    os.environ["RECEIPTS_DIR"] = d
    saved = receipts._REGISTRY
    receipts._REGISTRY = None
    try:
        assert receipts._registry().degraded
        try:
            receipts.is_used("sha256:bb")
            raise AssertionError("corrupt local store fail-open")
        except receipts.ReplayStoreUnavailable:
            pass
    finally:
        receipts._REGISTRY = saved
        os.environ["RECEIPTS_DIR"] = old
    print("local corrupt fail-closed ok")


def test_record_persist_failure():
    reg = receipts._registry()
    rec = {"fingerprint": "sha256:" + "1" * 64,
           "settlement_hash": "0xabc", "call_id": "c1"}
    saved_path = reg.path
    reg.path = saved_path + "/used.jsonl"  # parent is a file
    try:
        reg.record(rec)
        raise AssertionError("record persist failure swallowed")
    except receipts.ReplayStoreUnavailable:
        pass
    finally:
        reg.path = saved_path
        reg.degraded = None
        reg._by_fp.pop(rec["fingerprint"], None)
        reg._by_tx.pop("0xabc", None)
        reg._by_call.pop("c1", None)
    print("record persist failure ok")


class _Req:
    def __init__(self, headers):
        self.headers = headers
        self.method = "GET"
        self.url = types.SimpleNamespace(path="/paid", query="")
        self._body = b""


class _Resp200:
    status_code = 200
    media_type = "application/json"
    body = b'{"data": 1}'

    def __init__(self, headers):
        self.headers = headers


def test_attach_records_without_signer_and_withholds_on_failure():
    header = b64({"payload": {"nonce": "0x" + "12" * 32}})
    settle = base64.b64encode(json.dumps(
        {"success": True, "transaction": "0xtx1",
         "network": "eip155:8453", "payer": "0xabc"}).encode()
    ).decode()
    req = _Req({"payment-signature": header})
    resp = _Resp200({"payment-response": settle})
    out = asyncio.run(receipts.attach(
        req, resp, rail_default="base"))
    assert out.status_code == 200  # recorded despite no signer
    fps = receipts.fingerprints_from_headers(req.headers)
    assert receipts.is_any_used(fps)
    # Second serving of the same settlement is refused as replay.
    out2 = asyncio.run(receipts.attach(
        req, _Resp200({"payment-response": settle}),
        rail_default="base"))
    assert out2.status_code == 402, out2.status_code
    # Store failure withholds the paid response (503).
    header2 = b64({"payload": {"nonce": "0x" + "34" * 32}})
    settle2 = base64.b64encode(json.dumps(
        {"success": True, "transaction": "0xtx2"}).encode()).decode()
    reg = receipts._registry()
    saved_path = reg.path
    reg.path = saved_path + "/used.jsonl"  # parent is a file
    try:
        out3 = asyncio.run(receipts.attach(
            _Req({"payment-signature": header2}),
            _Resp200({"payment-response": settle2}),
            rail_default="base"))
        assert out3.status_code == 503, out3.status_code
    finally:
        reg.path = saved_path
        reg.degraded = None
    print("attach ok")


def test_claim_transaction_proof_canonical():
    claimed, fp = receipts.claim_transaction_proof(
        "eip155:8453", "0x" + "AB" * 32)
    assert claimed
    claimed2, _ = receipts.claim_transaction_proof(
        " EIP155:8453 ", "0x" + "ab" * 32)
    assert not claimed2
    print("transaction-proof claim ok")


def test_receipt_verify_fingerprint_variants():
    header = b64(PAYLOAD)
    variant = base64.b64encode(
        json.dumps(PAYLOAD, indent=2).encode()).decode()
    assert receipt_verify.canonical_payment_fingerprint(header) == \
        receipts.canonical_payment_fingerprint(header)
    assert receipt_verify.canonical_payment_fingerprint(variant) == \
        receipts.canonical_payment_fingerprint(header)
    print("receipt_verify fingerprint ok")


if __name__ == "__main__":
    test_canonical_variants_collide()
    test_legacy_still_checked()
    test_shared_fail_closed()
    test_local_corrupt_fail_closed()
    test_record_persist_failure()
    test_attach_records_without_signer_and_withholds_on_failure()
    test_claim_transaction_proof_canonical()
    test_receipt_verify_fingerprint_variants()
    print("ALL PASS")
