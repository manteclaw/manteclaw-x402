#!/usr/bin/env python3
"""Worker C items 4+5 (Dec 28, 2026): catalog tag filter /
most-exercised sort + public receipt verifier page.

Hard rules under test: no payer/payTo address (or payment
fingerprint) in any public output; exercised counts exclude unpaid
402 probes and never carry an address from a concrete path; catalog
injection is idempotent and preserves the ToolIndex backlink;
manifest counts/pricing untouched (injection is script-only).
"""
import asyncio
import importlib.util
import json
import pathlib
import sys
import types

_root = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_root))
sys.path.insert(0, str(_root / "consolidated"))

import catalog_receipt_ui as ui  # noqa: E402
import receipt_verify as rv  # noqa: E402

FIXTURE = json.loads(
    (_root / "tests" / "fixtures" / "sample_receipt.json").read_text())
DUMMY_PAYER = FIXTURE["receipt"]["payer"]
DUMMY_PAY_TO = FIXTURE["receipt"]["pay_to"]


# ------------------------------------------------------------- item 5

def test_mask_address_shows_presence_only():
    assert ui.mask_address(DUMMY_PAYER) == ui.MASKED
    assert DUMMY_PAYER not in ui.mask_address(DUMMY_PAYER)
    assert ui.mask_address(None) == "absent / null"
    assert ui.mask_address("") == "absent / null"


def test_public_summary_never_leaks_addresses_or_fingerprint():
    summary = ui.receipt_public_summary(FIXTURE["receipt"])
    blob = json.dumps(summary)
    assert DUMMY_PAYER not in blob
    assert DUMMY_PAY_TO not in blob
    assert FIXTURE["receipt"]["payment_fingerprint"] not in blob
    assert "signature" not in summary
    # Non-address bound fields ARE shown.
    for field in ("settlement_hash", "amount", "asset", "rail",
                  "network", "resource", "request_sha256",
                  "response_sha256", "call_id", "issued_at",
                  "not_bound", "key_id"):
        assert summary[field] == FIXTURE["receipt"][field], field
    assert summary["payer"] == ui.MASKED
    assert summary["pay_to"] == ui.MASKED


def test_sample_fixture_verifies_under_sample_key_only():
    ok = rv.verify_presented(FIXTURE["receipt_header_b64"],
                             public_key=FIXTURE["public_key_b64"])
    assert ok["signature_valid"] is True
    assert ok["verdict"] == "valid_under_caller_supplied_key"
    assert ok["issuer_authenticated"] is False
    # Not signed by the Manteclaw key: published-key verdict is bad.
    bad = rv.verify_presented(FIXTURE["receipt_header_b64"])
    assert bad["verdict"] == "bad_signature"
    assert bad["valid"] is False


def test_tampered_and_ambiguous_receipts_rejected():
    tampered = dict(FIXTURE["receipt"], amount="999999")
    out = rv.verify_presented(
        json.dumps(tampered), public_key=FIXTURE["public_key_b64"])
    assert out["verdict"] == "bad_signature"
    dup = '{"amount":"1","amount":"2","signature":"x"}'
    out = rv.verify_presented(dup,
                              public_key=FIXTURE["public_key_b64"])
    assert out["verdict"] == "ambiguous_parse"


def test_verifier_page_masked_and_sample_matches_fixture():
    page = ui.VERIFIER_PAGE_HTML
    assert DUMMY_PAYER not in page and DUMMY_PAY_TO not in page
    assert "masked (addresses are never shown publicly)" in page
    assert "not_bound" in page
    assert "Stateless document check" in page
    assert "issuer NOT authenticated" in page
    assert ui.SAMPLE_RECEIPT_B64 == FIXTURE["receipt_header_b64"]
    assert ui.SAMPLE_PUBLIC_KEY_B64 == FIXTURE["public_key_b64"]
    assert "synthetic sample" in page.lower()


# ------------------------------------------------------------- item 4

def test_normalize_strips_address_and_id_segments():
    addr = "0x" + "ab" * 20
    assert ui.normalize_endpoint_path(
        f"/tokens/{addr}/balance/{addr}") == "/tokens/{}/balance/{}"
    assert ui.normalize_endpoint_path(
        "/tokens/{address}/balance/{wallet}") == \
        "/tokens/{}/balance/{}"
    assert ui.normalize_endpoint_path("/dex/chains") == "/dex/chains"
    assert ui.normalize_endpoint_path(
        "/account/rHb9CJAWyB4rj91VRWn96DkukG4bwdtyTh/info") == \
        "/account/{}/info"
    assert ui.normalize_endpoint_path(
        "/block/12345678") == "/block/{}"
    assert ui.normalize_endpoint_path("not-a-path") is None
    assert ui.normalize_endpoint_path(None) is None


def test_aggregate_exercised_paid_only_and_address_safe():
    addr = "0x" + "cd" * 20
    counts = ui.aggregate_exercised([
        ("/dex/chains", "paid_success", 3),
        ("/dex/chains", "paid_attempt_failed", 2),
        ("/dex/chains", "unpaid_402", 999),      # prober: excluded
        ("/dex/chains", "discovery", 50),        # excluded
        (f"/tokens/{addr}/balance", "paid_success", 4),
        ("garbage", "paid_success", 7),          # dropped
        ("/dex/chains", "paid_success", 0),      # dropped
    ])
    assert counts == {"/dex/chains": 5, "/tokens/{}/balance": 4}
    assert addr not in json.dumps(counts)


def test_catalog_injection_idempotent_preserves_toolindex():
    html = (b"<html><body><div class=\"grid\"></div>"
            b"<footer><p><a href=\"https://toolindex.net/tools/"
            b"manteclaw-x402-api?ref=badge\" rel=\"nofollow\">"
            b"Listed on Tool Index</a></p></footer></body></html>")
    once = ui.inject_catalog_enhance(html)
    twice = ui.inject_catalog_enhance(once)
    assert once == twice
    assert once.count(b"data-mc-catalog-enhance") == 1
    assert b"toolindex.net/tools/manteclaw-x402-api" in once
    assert b"most exercised" in once
    assert b"/catalog-exercised.json" in once
    assert b"/verify-receipt" in once
    # Fail-soft: no </body> anchor -> unchanged.
    assert ui.inject_catalog_enhance(b"<p>x</p>") == b"<p>x</p>"
    assert ui.inject_catalog_enhance(b"") == b""


def test_catalog_js_is_lazy_and_manifest_free():
    js = ui.CATALOG_ENHANCE_JS
    # Counts fetched only via the aggregate endpoint; the ~1MiB
    # manifest is never fetched by the enhancement.
    assert "/.well-known/x402" not in js
    assert "loadCounts" in js and "setExercised" in js
    # Tag source: embedded ENDPOINTS tags where present.
    assert "ENDPOINTS" in js and "tagByPath" in js


# ------------------------------------------- front proxy + registry

def _load_front_proxy():
    httpx = types.ModuleType("httpx")
    httpx.AsyncClient = object
    httpx.Timeout = lambda *a, **kw: None
    httpx.Limits = lambda *a, **kw: None
    httpx.TimeoutException = type("TimeoutException", (Exception,), {})
    httpx.HTTPError = type("HTTPError", (Exception,), {})
    sys.modules.setdefault("httpx", httpx)
    spec = importlib.util.spec_from_file_location(
        "front_proxy", _root / "consolidated" / "front_proxy.py")
    fp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fp)
    return fp


def test_front_proxy_routes_and_failsoft_exercised(monkeypatch):
    fp = _load_front_proxy()
    assert fp._catalog_ui is not None
    assert "/verify-receipt" in fp.VERIFIER_PATHS
    assert "/verify-receipt" in fp.BROWSE_PATHS
    assert "/catalog-exercised.json" in fp.BROWSE_PATHS
    monkeypatch.delenv("REGISTRY_URL", raising=False)
    monkeypatch.delenv("REGISTRY_SECRET", raising=False)
    fp._EXERCISED_CACHE.clear()
    payload = asyncio.run(fp._catalog_exercised("base"))
    assert payload["counts"] == {} and payload["unavailable"] is True


def test_front_proxy_exercised_renormalises_upstream(monkeypatch):
    fp = _load_front_proxy()
    addr = "0x" + "ef" * 20

    class Resp:
        status_code = 200

        def json(self):
            return {"rows": [
                {"endpoint": f"/tokens/{addr}/balance",
                 "kind": "paid_success", "count": 2},
                {"endpoint": "/dex/chains",
                 "kind": "unpaid_402", "count": 500},
            ]}

    class Client:
        async def get(self, url, params=None, headers=None,
                      timeout=None):
            assert headers["X-Registry-Secret"] == "test-secret"
            return Resp()

    monkeypatch.setenv("REGISTRY_URL", "https://registry.example")
    monkeypatch.setenv("REGISTRY_SECRET", "test-secret")
    monkeypatch.setattr(fp, "_get_client", lambda: Client())
    fp._EXERCISED_CACHE.clear()
    payload = asyncio.run(fp._catalog_exercised("solana"))
    assert payload["unavailable"] is False
    assert payload["counts"] == {"/tokens/{}/balance": 2}
    assert addr not in json.dumps(payload)


def test_front_proxy_asgi_verifier_and_exercised(monkeypatch):
    fp = _load_front_proxy()
    monkeypatch.delenv("REGISTRY_URL", raising=False)
    monkeypatch.delenv("REGISTRY_SECRET", raising=False)
    fp._EXERCISED_CACHE.clear()

    async def call(path):
        sent = []
        scope = {"type": "http", "method": "GET", "path": path,
                 "query_string": b"",
                 "headers": [(b"host", b"manteclaw-x402.fly.dev")],
                 "client": ("127.0.0.1", 1)}

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(msg):
            sent.append(msg)

        await fp.app(scope, receive, send)
        status = sent[0]["status"]
        body = b"".join(m.get("body", b"") for m in sent[1:])
        return status, body

    status, body = asyncio.run(call("/verify-receipt"))
    assert status == 200
    assert b"Verify a signed receipt" in body
    assert DUMMY_PAYER.encode() not in body
    status, body = asyncio.run(call("/catalog-exercised.json"))
    assert status == 200
    data = json.loads(body)
    assert data["rail"] == "base" and data["counts"] == {}


def test_registry_endpoint_exercised(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "registry_server", _root / "registry" / "registry_server.py")
    reg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reg)
    store = reg.Store(str(tmp_path / "reg.db"))
    addr = "0x" + "ab" * 20
    for kind, endpoint in [
            ("paid_success", "/dex/chains"),
            ("paid_success", "/dex/chains"),
            ("paid_attempt_failed", "/dex/chains"),
            ("unpaid_402", "/dex/chains"),
            ("paid_success", f"/tokens/{addr}/balance")]:
        assert store.note_hit("direct", endpoint, addr, "base",
                              kind=kind)
    store.note_hit("direct", "/dex/chains", addr, "solana",
                   kind="paid_success")
    rows = store.endpoint_exercised("base")
    counts = ui.aggregate_exercised(
        [(r["endpoint"], r["kind"], r["count"]) for r in rows])
    assert counts == {"/dex/chains": 3, "/tokens/{}/balance": 1}
    assert addr not in json.dumps(counts)
    # Route is secret-authed (in _AUTHED_GET set in source).
    src = (_root / "registry" / "registry_server.py").read_text()
    assert '"/endpoint-exercised",' in src
    assert 'path == "/endpoint-exercised"' in src
    # Lookup page verifier masks payer/pay_to too.
    assert "addresses are never shown publicly" in src
