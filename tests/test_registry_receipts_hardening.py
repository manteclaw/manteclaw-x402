"""Medium/low audit hardening tests (Dec 27, 2026): registry +
receipts + receipt_verify. Run: python3 -m pytest tests/ -q
(or plain python3 tests/test_registry_receipts_hardening.py)."""
import base64
import hashlib
import importlib.util
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


receipts = _load("receipts_hardening", "receipts.py")
rv = _load("receipt_verify_hardening", "receipt_verify.py")
reg = _load("registry_hardening", "registry/registry_server.py")

SMALL_ORDER = [bytes(32), b"\x01" + bytes(31),
               bytes.fromhex("ec" + "ff" * 30 + "7f"),
               bytes.fromhex("ed" + "ff" * 30 + "7f")]


def test_small_order_rejected_everywhere():
    for pub in SMALL_ORDER:
        assert not reg.ed25519_public_key_strict(pub)
        assert not reg.ed25519_verify(pub, bytes(64), b"m")
        assert not receipts._ed25519_point_strict(pub)
        assert not receipts._ed25519_verify(pub, b"m", bytes(64))
        assert not rv._ed_point_strict(pub)


def _pure_sign(seed, msg):
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    pub = reg._ed_encode_point(
        reg._ed_mul(reg._ed_ext(reg._ED_B), a))
    r = int.from_bytes(hashlib.sha512(h[32:] + msg).digest(),
                       "little") % reg._ED_L
    R = reg._ed_encode_point(
        reg._ed_mul(reg._ed_ext(reg._ED_B), r))
    k = int.from_bytes(hashlib.sha512(R + pub + msg).digest(),
                       "little")
    S = (r + k * a) % reg._ED_L
    return pub, R + S.to_bytes(32, "little")


def test_caller_key_self_signed_not_valid():
    receipt = {"type": "manteclaw-x402-receipt", "version": 2,
               "call_id": "x", "amount": "1"}
    pub, sig = _pure_sign(b"\x01" * 32, json.dumps(
        receipt, separators=(",", ":"),
        ensure_ascii=False).encode())
    receipt["signature"] = base64.b64encode(sig).decode()
    out = rv.verify_presented(
        json.dumps(receipt),
        public_key=base64.b64encode(pub).decode())
    assert out["signature_valid"] is True
    assert out["valid"] is False
    assert out["verdict"] == "valid_under_caller_supplied_key"
    assert out["issuer_authenticated"] is False


def test_decimal_and_canon_exponent():
    assert receipts._decimal_string("1e1000000") is None
    assert receipts._decimal_string("1.5000") == "1.5"
    assert len(receipts._canon_decimal(
        receipts.Decimal("1e1000000"))) < 30
    assert receipts.canonical_payment_fingerprint(
        '{"a": 1e1000000}') == receipts.canonical_payment_fingerprint(
        '{"a": 10e999999}')


def test_digest_empty_pair_and_recursion():
    assert rv.request_digest("GET", "/x", "a=1&&b=2&", b"") == \
        receipts.request_digest("GET", "/x", "a=1&&b=2&", b"")
    deep = "[" * 5000 + "]" * 5000
    try:
        rv.strict_parse(deep)
        raise AssertionError("deep parse accepted")
    except rv.AmbiguousParse:
        pass
    # fingerprint of deeply nested payload must not crash
    assert receipts.canonical_payment_fingerprint(
        '{"a":' + deep + "}").startswith("sha256:")
    try:
        reg.ckpt_strict_loads(deep.encode())
        raise AssertionError("deep ckpt parse accepted")
    except ValueError:
        pass


def test_bech32_checksum():
    # BIP-173 valid vector payload check + corrupted variant
    assert receipts._bech32_decode("a12uel5l") == b""
    assert receipts._bech32_decode("a12uel5m") is None
    assert receipts._bech32_decode("A12UEL5L") == b""
    assert receipts._bech32_decode("a12UEL5L") is None  # mixed


def test_sig_parse_caps():
    assert receipts._sig_bytes("ab" * 5000) is None
    try:
        receipts._b58decode("1" * 5000)
        raise AssertionError("huge b58 accepted")
    except ValueError:
        pass
    assert reg._b64_any("A" * 20000) is None


def test_issue_receipt_server_terms_only(monkeypatch=None):
    # No signer in test env -> issue returns None; test the term
    # selection by stubbing the signer.
    orig = receipts._load_signer
    receipts._load_signer = lambda: (
        lambda data: bytes(64), bytes(32))
    try:
        r = receipts.issue_receipt(
            rail_default="base", network_hint="eip155:8453",
            resource="/x", method="GET", response_body=b"{}",
            settle={"network": "eip155:8453", "payer": "0xp",
                    "transaction": "0xt"},
            accepted={"asset": "0xevil", "payTo": "0xevil",
                      "amount": "999999", "network": "eip155:1"},
            fingerprint="sha256:x", pay_to_default="0xserver")
    finally:
        receipts._load_signer = orig
    assert r["pay_to"] == "0xserver"
    assert r["asset"] is None and r["amount"] is None
    assert r["network"] == "eip155:8453"


def _store():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(path)
    return reg.Store(path)


def test_session_after_disable_and_tenant_ambiguity():
    st = _store()
    key = st.create_tenant("acme-test")
    assert key
    token = st.create_session("acme-test", "0x" + "11" * 20)
    assert st.session_authed("acme-test", token)
    with st._lock:
        st._db.execute("UPDATE tenants SET disabled=1")
        st._db.commit()
    assert not st.session_authed("acme-test", token)
    st2 = _store()
    st2.create_tenant("acme-two")
    with st2._lock:
        st2._db.execute(
            "UPDATE tenants SET free_records=100")
        st2._db.commit()
    assert st2.tenant_record("acme-two", {
        "fingerprint": "fp1", "call_id": "shared"}) == "stored"
    assert st2.tenant_record("acme-two", {
        "fingerprint": "shared", "call_id": "c2"}) == "stored"
    assert st2.tenant_lookup("acme-two", "shared") == "ambiguous"


def test_dataset_nonce_binding():
    st = _store()
    nonce, _ = st.create_dataset_challenge(
        "/datasets/weekly/drop/2026-W01")
    assert not st.consume_dataset_challenge(
        "/datasets/weekly/drop/2026-W02", nonce)
    assert st.consume_dataset_challenge(
        "/datasets/weekly/drop/2026-W01", nonce)
    assert not st.consume_dataset_challenge(
        "/datasets/weekly/drop/2026-W01", nonce)


def test_finality_payment_fields_evm():
    pay_to = "0x" + "22" * 20
    payer = "0x" + "11" * 20
    asset = "0x" + "33" * 20
    topic = lambda a: "0x" + "00" * 12 + a[2:]
    receipt = {"logs": [{
        "address": asset,
        "topics": [reg._TRANSFER_TOPIC, topic(payer),
                   topic(pay_to)],
        "data": hex(4000000)}]}
    exp = {"payer": payer, "pay_to": pay_to, "asset": asset,
           "amount": "4000000"}
    assert reg._evm_payment_match(receipt, None, exp) is True
    exp2 = dict(exp, amount="1")
    assert reg._evm_payment_match(receipt, None, exp2) is False
    assert reg._evm_payment_match(receipt, None, {}) is None
    # mismatch through check_finality with fake transport
    def transport(url, payload):
        if payload["method"] == "eth_getTransactionReceipt":
            return {"result": {"blockNumber": "0x10",
                               "blockHash": "0xabc",
                               "status": "0x1",
                               "logs": receipt["logs"]}}
        return {"result": None}
    out = reg.check_finality(
        "base", "0x" + "ab" * 32, transport=transport,
        expected=exp2)
    assert out["status"] == "unknown"
    assert out["detail"] == "payment_fields_mismatch"


def test_rate_bucket_bounded_and_fly_ip():
    h = reg.Handler.__new__(reg.Handler)
    h.headers = {"Fly-Client-IP": "203.0.113.7"}
    h.client_address = ("10.0.0.1", 1234)
    os.environ["FLY_APP_NAME"] = "test"
    try:
        assert h._client_ip() == "203.0.113.7"
        h.headers = {"Fly-Client-IP": "not-an-ip"}
        assert h._client_ip() == "10.0.0.1"
    finally:
        del os.environ["FLY_APP_NAME"]
    bucket = {f"k{i}": [0.0] for i in range(9000)}
    ok, _ = h._rate_check(bucket, "new", 10, 60)
    assert ok and len(bucket) < 9000  # expired swept


def test_public_payer_redaction():
    snap = {"settlements": [{"label": "unknown",
                             "payer_truncated": "0x12345678…",
                             "tx": "0xabc"}],
            "totals": {}}
    out = reg.proof_snapshot(snap, {"count": 0, "rows": [],
                                    "truncated": False})
    assert "payer_truncated" not in out["settlements"][0]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("pass", name)
    print("all hardening tests passed")
