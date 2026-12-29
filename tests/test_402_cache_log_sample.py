#!/usr/bin/env python3
"""Static unpaid-402 cache + sampled funnel logging (Dec 28, 2026
prep, undeployed). Eligibility is the safety surface: paid/sample/
authed traffic must never be served from or stored in the cache."""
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
    "front_proxy_402", _root / "consolidated" / "front_proxy.py")
fp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fp)

BODY = json.dumps({"accepts": [{"amount": "10000"}]}).encode()
HDRS = [(b"content-type", b"application/json"),
        (b"payment-required", b"e30=")]


def test_request_eligibility():
    assert fp._402_cacheable_request("GET", "/defi/gas-tracker", "", {})
    assert fp._402_cacheable_request("HEAD", "/defi/gas-tracker", "", {})
    for method, path, query, headers in (
        ("POST", "/defi/gas-tracker", "", {}),
        ("GET", "/defi/gas-tracker", "src=x", {}),
        ("GET", "/catalog", "", {}),
        ("GET", "/health", "", {}),
        ("GET", "/defi/gas-tracker", "", {"payment-signature": "x"}),
        ("GET", "/defi/gas-tracker", "", {"x-payment": "x"}),
        ("GET", "/defi/gas-tracker", "", {"authorization": "x"}),
        ("GET", "/defi/gas-tracker", "", {"cookie": "x"}),
        ("GET", "/defi/gas-tracker", "", {"x-browse-session": "x"}),
        ("GET", "/defi/gas-tracker", "", {"x-voidpay-signature": "x"}),
    ):
        assert not fp._402_cacheable_request(
            method, path, query, headers), (method, path, query, headers)


def test_response_eligibility():
    assert fp._402_cacheable_response(402, HDRS, BODY)
    assert not fp._402_cacheable_response(200, HDRS, BODY)
    assert not fp._402_cacheable_response(
        402, [(b"content-type", b"application/json")], BODY)
    assert not fp._402_cacheable_response(
        402, HDRS + [(b"set-cookie", b"a=b")], BODY)
    assert not fp._402_cacheable_response(
        402, HDRS + [(b"payment-response", b"x")], BODY)
    assert not fp._402_cacheable_response(
        402, HDRS + [(b"cache-control", b"no-store")], BODY)
    assert not fp._402_cacheable_response(402, HDRS, b"{}")
    assert not fp._402_cacheable_response(402, HDRS, b"not json")


def test_cache_roundtrip_and_keying():
    fp._402_cache.clear(); fp._402_cache_bytes[0] = 0
    k1 = fp._402_cache_key("base", {"host": "h"}, "/a")
    k2 = fp._402_cache_key("solana", {"host": "h"}, "/a")
    fp._402_cache_put(k1, HDRS, BODY)
    assert fp._402_cache_get(k1)[2] == BODY
    assert fp._402_cache_get(k2) is None  # rails never share a 402
    assert fp._402_cache_bytes[0] == len(BODY)


def test_log_sampling():
    fp.FUNNEL_402_LOG_SAMPLE_N = 10
    fp._FUNNEL_402_LOG_COUNT[0] = 0
    printed = sum(fp._funnel_log_sampled({"kind": "unpaid_402"})
                  for _ in range(100))
    assert printed == 10
    # Paid/discovery lines are never sampled.
    assert all(fp._funnel_log_sampled({"kind": k}) for k in
               ("paid_success", "paid_attempt_failed", "discovery"))
    fp.FUNNEL_402_LOG_SAMPLE_N = 1
    assert all(fp._funnel_log_sampled({"kind": "unpaid_402"})
               for _ in range(5))
