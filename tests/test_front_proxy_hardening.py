#!/usr/bin/env python3
"""Dec 28, 2026 hardening: manifest/openapi per-IP rate-limit bucket +
edge cache, ToolIndex catalog backlink, manifest size-budget guard."""
import importlib.util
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
    "front_proxy", _root / "consolidated" / "front_proxy.py")
fp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fp)


def test_manifest_paths_cached_and_rate_limited():
    for path in ("/.well-known/x402", "/.well-known/x402.json",
                 "/openapi.json"):
        assert path in fp.MANIFEST_PATHS
        assert path in fp.CACHEABLE_PATHS
        assert fp._cacheable_request("GET", path, "", {})
        # payment-bearing / authed requests never serve from cache
        assert not fp._cacheable_request(
            "GET", path, "", {"payment-signature": "x"})
    assert fp._limiter_manifest.per_minute == 300
    # paid bucket untouched (no paid-traffic impact)
    assert fp._limiter_paid.per_minute == 6000


def test_manifest_limiter_is_per_ip():
    lim = fp.TokenBucketLimiter(2)
    assert lim.allow("1.2.3.4")[0]
    assert lim.allow("1.2.3.4")[0]
    allowed, retry = lim.allow("1.2.3.4")
    assert not allowed and retry >= 1
    assert lim.allow("5.6.7.8")[0]  # other IP unaffected


def test_toolindex_backlink_exact():
    assert fp.TOOLINDEX_BACKLINK == (
        '<p><a href="https://toolindex.net/tools/manteclaw-x402-api'
        '?ref=badge" rel="nofollow">Listed on Tool Index</a></p>')


def test_verify_deploy_budget_guard():
    src = (_root / "scripts" / "verify_deploy.py").read_text()
    assert "900_000" in src and "ALERT" in src
    assert "expected_total" in src
