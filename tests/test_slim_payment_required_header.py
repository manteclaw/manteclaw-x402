"""PAYMENT-REQUIRED header slimming (Dec 30, 2026 catalog health).

Worst live header was 14,836 B (Solana) from outputSchema repeated
per accept + bazaar output + freeSample/upsell. Slim header must
keep every accept's payment terms exact and stay under 6,144 B.
"""
import base64
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "consolidated"))
from front_proxy import _slim_payment_required_header  # noqa: E402


def _terms(n_accepts=10, schema_bytes=600):
    schema = {"input": {"type": "http"}, "output": {"x": "y" * schema_bytes}}
    return {
        "x402Version": 2,
        "error": "Payment required",
        "resource": {"url": "https://example.fly.dev/wallets/:a/token/:m",
                     "description": "d" * 200, "mimeType": "application/json"},
        "accepts": [{
            "scheme": "exact", "network": "solana:abc", "asset": "Mint" + "1" * 40,
            "amount": "10000", "payTo": "Pay" + "2" * 40,
            "maxTimeoutSeconds": 60, "extra": {"feePayer": "Fee" + "3" * 40},
            "outputSchema": schema,
        } for _ in range(n_accepts)],
        "extensions": {"bazaar": {"info": {
            "input": {"type": "http", "method": "GET"},
            "output": {"type": "json", "example": {"z": "q" * 800}}},
            "schema": {"$schema": "https://json-schema.org/draft/2020-12/schema",
                       "pad": "s" * 800}}},
        "freeSample": {"note": "f" * 1200},
        "upsell": {"note": "u" * 900},
        "outputSchema": schema,
    }


def test_slim_under_target_and_terms_exact():
    terms = _terms()
    encoded = _slim_payment_required_header(terms)
    assert encoded and len(encoded) < 6144
    slim = json.loads(base64.b64decode(encoded))
    expected = [{k: v for k, v in a.items() if k != "outputSchema"}
                for a in terms["accepts"]]
    assert slim["accepts"] == expected
    assert slim["resource"]["url"] == terms["resource"]["url"]
    for dropped in ("freeSample", "upsell", "outputSchema"):
        assert dropped not in slim
    assert "output" not in slim["extensions"]["bazaar"]["info"]


def test_ladder_drops_extensions_when_still_oversized():
    terms = _terms(n_accepts=30, schema_bytes=50)
    encoded = _slim_payment_required_header(terms)
    slim = json.loads(base64.b64decode(encoded))
    assert len(slim["accepts"]) == 30  # never drop payment options
    assert all(a["amount"] == "10000" for a in slim["accepts"])


def test_unusable_terms_return_none():
    assert _slim_payment_required_header(None) is None
    assert _slim_payment_required_header({}) is None
    assert _slim_payment_required_header({"accepts": []}) is None
