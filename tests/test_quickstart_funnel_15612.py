#!/usr/bin/env python3
"""Items 1/5 (Dec 27, 2026): quickstart redirect, dummy-error
normalization trigger, sample-wallet funnel capture."""
import importlib.util
import json
import pathlib
import sys
import types

# front_proxy imports httpx (present in the Base rail venv, not in a
# bare test interpreter); stub the names it touches at import time.
_httpx = types.ModuleType("httpx")
_httpx.AsyncClient = object
_httpx.Timeout = lambda **kw: None
_httpx.Limits = lambda **kw: None
_httpx.TimeoutException = type("TimeoutException", (Exception,), {})
_httpx.HTTPError = type("HTTPError", (Exception,), {})
sys.modules.setdefault("httpx", _httpx)

_path = (pathlib.Path(__file__).resolve().parent.parent
         / "consolidated" / "front_proxy.py")
_spec = importlib.util.spec_from_file_location("front_proxy", _path)
fp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fp)


def test_quickstart_location():
    assert fp._quickstart_location("") == "/skill.md"
    assert fp._quickstart_location("src=idx402") == \
        "/skill.md?src=idx402"
    # unknown tags never echo into the redirect
    assert fp._quickstart_location("src=evil") == "/skill.md"
    # social conversion tags (gap item 12) survive the redirect and
    # are recorded verbatim in funnel events
    for tag in ("agent-social", "threads", "instagram", "circuitai",
                "forum"):
        assert fp._quickstart_location(f"src={tag}") == \
            f"/skill.md?src={tag}"
        assert fp._funnel_src(f"src={tag}") == tag
    assert fp._funnel_src("src=evil") == "unknown"


def test_dummy_normalization_trigger():
    hdr = {"payment-required": "e30="}
    stub = b'{"error": "Payment required"}'
    # XRPL dummy PAYMENT-SIGNATURE: 400, no header
    assert fp._challenge_needs_normalization(400, b"{}", {}, True)
    # Cardano dummy: 402 stub body, header present, no accepts
    assert fp._challenge_needs_normalization(402, stub, hdr, True)
    # unpaid 402 missing the header entirely
    assert fp._challenge_needs_normalization(402, stub, {}, False)
    # proper unpaid challenge: untouched
    good = json.dumps({"accepts": [{"scheme": "exact"}]}).encode()
    assert not fp._challenge_needs_normalization(402, good, hdr, False)
    assert not fp._challenge_needs_normalization(402, good, hdr, True)
    # real verify failure keeps its reason
    fail = json.dumps({"error": "x", "invalidReason": "bad_sig"}).encode()
    assert not fp._challenge_needs_normalization(402, fail, hdr, True)
    # non-payment 400s are not payment errors
    assert not fp._challenge_needs_normalization(400, b"{}", {}, False)


def test_sample_wallet_funnel_capture():
    ev = fp._funnel_event(
        "base", "GET", "/dex/chains", "src=idx402", {}, 200,
        {"x-manteclaw-sample": "free-sample",
         "x-manteclaw-sample-wallet": "0xabc"})
    assert ev["kind"] == "free_sample"
    assert ev["payer"] == "0xabc"
    assert ev["src"] == "idx402"


if __name__ == "__main__":
    test_quickstart_location()
    test_dummy_normalization_trigger()
    test_sample_wallet_funnel_capture()
    print("ok")
