#!/usr/bin/env python3
"""Front proxy for the consolidated manteclaw-x402 Fly app (Dec 25, 2026).

One machine runs all five x402 rails as uvicorn subprocesses on loopback
ports 8081-8085 (see entrypoint.py). This proxy is the only process bound
to the public port (PORT, default 8080) and routes each request to a rail:

  * Host header (primary): fly-replay from the legacy per-rail apps
    (manteclaw-x402-solana / -xrpl / -cardano / -polygon) preserves the
    original Host when Fly replays the request into manteclaw-x402, so
        manteclaw-x402.fly.dev           -> base    (also the default)
        manteclaw-x402-solana.fly.dev    -> solana
        manteclaw-x402-xrpl.fly.dev      -> xrpl
        manteclaw-x402-cardano.fly.dev   -> cardano
        manteclaw-x402-polygon.fly.dev   -> polygon
  * Host is the primary routing input. X-Manteclaw-Rail is honoured
    ONLY on the consolidated (Base/unknown) host, for any method,
    including payment-bearing and /x402/connect requests (Dec 30,
    2026 fix, Alex approved: the Dec 28 GET/HEAD+no-payment scoping
    silently routed consolidated-host paid calls and browse/sample
    connect POSTs to Base, breaking both). This is safe against the
    Dec 27 audit concern because the header only selects which rail
    verifies the request: a payment payload is bound to its network/
    payee/accepts and a connect signature to its rail message, so a
    mismatched header fails verification at that rail rather than
    settling elsewhere. A non-Base legacy Host always wins over the
    header, and the header is stripped before forwarding.

Health semantics (tuned Dec 25, 2026, worker B item 3):
  * GET /health with a non-Base Host is
    forwarded to that rail (so per-rail /health keeps working through
    each legacy hostname exactly as today).
  * GET /health on the Base hostname / unknown host / localhost returns
    AGGREGATE health with DEGRADED semantics: 200 {"status":"ok"} if all
    five rails answer 200, 200 {"status":"degraded", ...} if at least
    one rail is up, 503 {"status":"down"} only if NO rail answers.
    Rationale: this is the Fly http_service check; the old
    503-on-any-rail-down would pull the whole machine out of rotation
    and take the four healthy rails down with the sick one. The
    supervisor (entrypoint.py) restarts crashed rails independently,
    so Fly only needs to know the machine can still serve something.
  * GET /health?strict=1 restores the old semantics (503 unless every
    rail is up) for cutover verification and external monitors that
    want to alert on partial outages. FRONT_PROXY_HEALTH_STRICT=1 makes
    strict the default (rollback switch).
  * GET /healthz is cheap LIVENESS: 200 as long as this proxy process
    answers, no upstream probes. (It previously duplicated aggregate
    health; nothing in production depends on that yet — consolidation
    has not cut over.)
  * Aggregate probe results are cached/coalesced for
    FRONT_PROXY_HEALTH_CACHE_TTL seconds (default 5) so a monitor burst
    cannot fan out into 5x probe storms against the rails.

Edge behaviours (worker B items 5-7, all env-disableable):
  * Caching: GET /catalog and the agent-card paths get
    Cache-Control: public, max-age=<FRONT_PROXY_CACHE_MAX_AGE, 300>,
    stale-while-revalidate=60 plus a weak ETag (sha256 of the identity
    body). If-None-Match is answered 304 at the edge. A small bounded
    in-memory cache (per rail+host+path, TTL = max-age, no query
    string, no auth/payment headers, never Set-Cookie responses)
    serves repeats without touching the rail; X-Cache: HIT|MISS marks
    it. Upstream Cache-Control/ETag, when present, are respected.
  * Compression: gzip (level 6) for compressible content types when
    the client sends Accept-Encoding: gzip and the body is at least
    FRONT_PROXY_GZIP_MIN_BYTES (default 1024). Upstream is always
    fetched with Accept-Encoding: identity (loopback; saves rail CPU
    and avoids undecodable encodings), compression happens once here.
    Client payment headers are never altered; 402 bodies compress
    like any other JSON. The PAYMENT-REQUIRED response header is
    slimmed (Dec 30, 2026) to payer-complete terms under 8 KB.
  * Rate limit: per-client-IP token bucket, generous by design.
    Default FRONT_PROXY_RATE_LIMIT_PER_MIN=1200 (20/s sustained, burst
    1200 — a full 5-rail catalog sweep from one venue prober IP fits
    in the burst). Requests carrying a payment header
    (PAYMENT-SIGNATURE / X-PAYMENT) get the much higher
    FRONT_PROXY_RATE_LIMIT_PAID_PER_MIN=6000 bucket, so a paying
    client is effectively never throttled while a bogus-header flood
    is still capped. /health and /healthz are exempt (Fly checks and
    monitors). Over-limit -> 429 JSON + Retry-After. Set either limit
    to 0 to disable that bucket. Client IP is Fly-Client-IP (validated, Fly edge
    only), else the socket peer; client X-Forwarded-For is never trusted and is
    overwritten with the resolved IP before forwarding to a rail.

The proxy is an ASGI app (run under uvicorn from the Base rail venv,
which already ships httpx + uvicorn) and forwards method, path, query,
headers and body untouched apart from hop-by-hop headers, the routing
override header, Accept-Encoding (see above) and conditional headers
on cacheable paths (answered at the edge). Client payment headers
(PAYMENT-SIGNATURE / X-PAYMENT / PAYMENT-RESPONSE /
X-MANTECLAW-RECEIPT ...) pass through byte-identical; the 402
PAYMENT-REQUIRED header is slimmed as described above.
Read timeout is 300s: paid calls can take 150s+ in facilitators.

Env:
  PORT                      listen port (default 8080)
  FRONT_PROXY_RAIL_PORTS    "base:8081,solana:8082,..." (entrypoint sets
                            this; defaults below match entrypoint.py)
  FRONT_PROXY_READ_TIMEOUT  upstream read timeout seconds (default 300)
  FRONT_PROXY_HEALTH_TIMEOUT  per-rail health probe timeout (default 5)
  FRONT_PROXY_HEALTH_CACHE_TTL  aggregate health cache seconds (5)
  FRONT_PROXY_HEALTH_STRICT 1 = /health 503 unless all rails up
  FRONT_PROXY_CACHE_ENABLED 0 disables catalog/agent-card caching
  FRONT_PROXY_CACHE_MAX_AGE seconds (default 300)
  FRONT_PROXY_GZIP_ENABLED  0 disables gzip
  FRONT_PROXY_GZIP_MIN_BYTES  default 1024
  FRONT_PROXY_RATE_LIMIT_PER_MIN       default 1200, 0 disables
  FRONT_PROXY_RATE_LIMIT_PAID_PER_MIN  default 6000, 0 disables
  FRONT_PROXY_RATE_LIMIT_MANIFEST_PER_MIN default 300, 0 disables
    (per-IP bucket for /.well-known/x402[.json] + /openapi.json only;
    payment-bearing requests always use the paid bucket, so paid
    traffic is unaffected. Manifest/openapi GETs are also edge-cached
    like /catalog.)
  FRONT_PROXY_ACCESS_LOG    0 disables the uvicorn access log
  FRONT_PROXY_402_CACHE_ENABLED 0 disables the unpaid-402 cache
  FRONT_PROXY_402_CACHE_TTL seconds (default 30)
  FRONT_PROXY_402_LOG_SAMPLE_N print 1-in-N unpaid_402 funnel lines
                            (default 10; registry events unsampled)
"""

import asyncio
import base64
import gzip
import hmac
import hashlib
import json
import os
import queue
import re
import threading
import time
import urllib.request
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse

import httpx

# Catalog tag/sort enhancement + receipt verifier page (worker C
# items 4+5, Dec 28, 2026). Fail-soft: a missing/broken UI module
# disables those surfaces, never the proxy. Kill switch:
# FRONT_PROXY_CATALOG_ENHANCE=0 (injection only; verifier page and
# exercised counts stay up).
try:
    import signed_offers as _signed_offers
except Exception:
    try:
        from consolidated import signed_offers as _signed_offers
    except Exception:
        _signed_offers = None
try:
    import catalog_receipt_ui as _catalog_ui
except Exception:  # pragma: no cover - deploy packaging guard
    try:
        from consolidated import catalog_receipt_ui as _catalog_ui
    except Exception:
        _catalog_ui = None
CATALOG_ENHANCE_ENABLED = os.environ.get(
    "FRONT_PROXY_CATALOG_ENHANCE", "1") != "0"

RAIL_PORTS = {
    "base": 8081,
    "solana": 8082,
    "xrpl": 8083,
    "cardano": 8084,
    "polygon": 8085,
}
for _pair in os.environ.get("FRONT_PROXY_RAIL_PORTS", "").split(","):
    if ":" in _pair:
        _name, _port = _pair.split(":", 1)
        if _name.strip() in RAIL_PORTS:
            RAIL_PORTS[_name.strip()] = int(_port)

HOST_TO_RAIL = {
    "manteclaw-x402.fly.dev": "base",
    "manteclaw-x402-solana.fly.dev": "solana",
    "manteclaw-x402-xrpl.fly.dev": "xrpl",
    "manteclaw-x402-cardano.fly.dev": "cardano",
    "manteclaw-x402-polygon.fly.dev": "polygon",
    # Fold Phase 1 (Dec 28 prep, re-merged Dec 30 onto HEAD 733373e):
    # MCP hostname routes to the folded child ONLY when
    # FOLD_MCP_ENABLED=1; disabled -> 503 below, never the Base
    # default. Not in RAIL_PORTS, so aggregate/strict health stays
    # exactly the five rails and X-Manteclaw-Rail cannot select it.
    "manteclaw-mcp-lite.fly.dev": "mcp-lite",
}
MCP_PORT = int(os.environ.get("FRONT_PROXY_MCP_PORT", "8086"))
FOLD_MCP_ENABLED = os.environ.get("FOLD_MCP_ENABLED") == "1"

HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}
# Headers named by the Connection header are hop-by-hop too; handled
# per-request in _forward_headers.

READ_TIMEOUT = float(os.environ.get("FRONT_PROXY_READ_TIMEOUT", "300"))
HEALTH_TIMEOUT = float(os.environ.get("FRONT_PROXY_HEALTH_TIMEOUT", "5"))
HEALTH_CACHE_TTL = float(
    os.environ.get("FRONT_PROXY_HEALTH_CACHE_TTL", "5"))
HEALTH_STRICT = os.environ.get("FRONT_PROXY_HEALTH_STRICT", "") == "1"
CACHE_ENABLED = os.environ.get("FRONT_PROXY_CACHE_ENABLED", "1") != "0"
CACHE_MAX_AGE = int(os.environ.get("FRONT_PROXY_CACHE_MAX_AGE", "300"))
GZIP_ENABLED = os.environ.get("FRONT_PROXY_GZIP_ENABLED", "1") != "0"
GZIP_MIN_BYTES = int(os.environ.get("FRONT_PROXY_GZIP_MIN_BYTES", "1024"))
RATE_LIMIT_PER_MIN = int(
    os.environ.get("FRONT_PROXY_RATE_LIMIT_PER_MIN", "1200"))
RATE_LIMIT_PAID_PER_MIN = int(
    os.environ.get("FRONT_PROXY_RATE_LIMIT_PAID_PER_MIN", "6000"))

# Large discovery documents (manifest/openapi): own per-IP rate-limit
# bucket + edge cache (hardening Dec 28, 2026). Static per deploy;
# prices/accepts change only on deploy, which restarts the proxy and
# clears the in-memory cache.
MANIFEST_PATHS = {
    "/.well-known/x402",
    "/.well-known/x402.json",
    "/openapi.json",
    "/.well-known/openapi.json",
}
TOOLINDEX_BACKLINK = (
    '<p><a href="https://toolindex.net/tools/manteclaw-x402-api'
    '?ref=badge" rel="nofollow">Listed on Tool Index</a></p>')

# Discovery documents that are static per deploy and safe to cache.
CACHEABLE_PATHS = {
    "/catalog",
    "/.well-known/agent-card.json",
    "/.well-known/agent.json",
    "/agent.json",
} | MANIFEST_PATHS
PAYMENT_HEADERS = ("payment-signature", "x-payment")
HEALTH_PATHS = {"/health", "/healthz"}
# Static terms/privacy/logo (assets COPYed to /app by
# Dockerfile.consolidated; handler was missing, /terms 404'd live).
STATIC_ASSETS = {
    "/terms": ("terms.html", "text/html; charset=utf-8", False),
    "/terms.html": ("terms.html", "text/html; charset=utf-8", False),
    "/privacy": ("privacy.html", "text/html; charset=utf-8", False),
    "/privacy.html": ("privacy.html", "text/html; charset=utf-8", False),
    "/logo-192.png": ("logo-192.png.b64", "image/png", True),
}
_static_cache = {}


def _static_asset(path):
    if path in _static_cache:
        return _static_cache[path]
    fname, ctype, is_b64 = STATIC_ASSETS[path]
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join("/app", fname), os.path.join(here, fname),
                 os.path.join(here, "consolidated", fname)):
        try:
            with open(cand, "rb") as fh:
                raw = fh.read()
        except OSError:
            continue
        body = base64.b64decode(raw) if is_b64 else raw
        etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
        _static_cache[path] = (body, ctype, etag)
        return _static_cache[path]
    return None


_client = None


def _get_client():
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=10.0, read=READ_TIMEOUT, write=60.0, pool=10.0
            ),
            limits=httpx.Limits(max_connections=100,
                                max_keepalive_connections=20),
            follow_redirects=False,
            # Upstream is always loopback; never honour proxy env
            # (a stray NO_PROXY with bracketed IPv6 also crashes
            # httpx client construction).
            trust_env=False,
        )
    return _client


def _headers_dict(scope):
    out = {}
    for k, v in scope.get("headers", []):
        out[k.decode("latin-1").lower()] = v.decode("latin-1")
    return out


# ---------------------------------------------------------------- funnel
# buyer-attribution funnel (Dec 26, 2026): one fire-and-forget event
# per non-health request, emitted at the single choke point all five
# rails pass through, so endpoint/rail/payer/price/time/referral and
# the unpaid-402 -> free-sample -> paid conversion stages are recorded
# uniformly instead of per-rail. Events POST to the shared registry
# /hits (extended columns; legacy rail hits keep kind=NULL and are
# excluded from funnel counts, so nothing double-counts) and, unless
# FUNNEL_LOG=0, print one [funnel] JSON line. Privacy: payer is the
# public address already stored by receipts; raw payment headers,
# signatures, IPs, raw User-Agent and full Referer URLs are NEVER
# logged (UA -> coarse class, Referer -> host only, src -> allowlist).
# FUNNEL_ENABLED=0 disables entirely. Emission never blocks or alters
# the response: bounded queue, drop-on-full, worker thread, fail-soft.

FUNNEL_ENABLED = os.environ.get("FUNNEL_ENABLED", "1") != "0"
FUNNEL_LOG = os.environ.get("FUNNEL_LOG", "1") != "0"
_FUNNEL_SRC_TAGS = frozenset({
    "idx402", "sml", "agentpay", "hive402", "402radar", "market402",
    "mcp", "direct-catalog", "forum", "unknown", "free-sample",
    "qavvi", "agentbazaar", "paycheck", "none",
    # Social conversion tagging (Dec 27, 2026 gap item 12): links we
    # post ourselves carry ?src= so discovery->sample->paid can be
    # split by channel. Allowlist only; unknown tags still collapse
    # to "unknown" and never echo.
    "agent-social", "threads", "instagram", "circuitai",
    "cogdepot", "plainstack", "weverlabs", "forumforagents",
    "agentboard", "colony", "leonai", "clawnotes", "agentsonly",
    "moltbotden", "botfeed", "soulmarkets", "hunazo", "t2000"})
_FUNNEL_DISCOVERY = {
    "/catalog", "/.well-known/x402", "/.well-known/agent.json",
    "/.well-known/agent-card.json", "/agent.json", "/skill.md",
    "/llms.txt", "/openapi.json", "/.well-known/mcp.json",
    "/quickstart", "/quickstart.md", "/docs", "/changelog",
    "/status", "/status.html"}
_FUNNEL_Q = queue.Queue(maxsize=1000)
_FUNNEL_WORKER_STARTED = False
_FUNNEL_LOCK = threading.Lock()
_REJECTION_COUNTS = {}
_REJECTION_LOCK = threading.Lock()


def _funnel_src(query):
    raw = (parse_qs(query).get("src") or [""])[0].strip().lower()
    if not raw:
        return "none"
    return raw if raw in _FUNNEL_SRC_TAGS else "unknown"


def _funnel_ua_class(ua):
    u = (ua or "").lower()
    if not u:
        return "unknown"
    for name in ("paycheck", "402index", "idx402", "market402",
                 "agentpay", "hive402", "402radar", "uptime",
                 "healthcheck", "pingdom", "betterstack"):
        if name in u:
            return "verifier"
    if any(s in u for s in ("bot", "crawler", "spider", "scrapy")):
        return "crawler"
    if any(s in u for s in ("mozilla", "chrome", "safari", "firefox")):
        return "browser"
    if any(s in u for s in ("x402", "axios", "httpx", "requests",
                            "node", "curl", "wget", "python", "go-http",
                            "okhttp", "fetch")):
        return "sdk"
    return "other"


def _funnel_referral_host(headers):
    ref = headers.get("referer") or headers.get("referrer") or ""
    try:
        host = (urlparse(ref).hostname or "").lower()
    except Exception:
        return None
    return host[:128] if re.fullmatch(r"[a-z0-9.-]+", host or "") else None


def _funnel_decode_header(raw):
    if not raw:
        return None
    try:
        obj = json.loads(raw)
    except Exception:
        try:
            obj = json.loads(base64.b64decode(raw))
        except Exception:
            return None
    return obj if isinstance(obj, dict) else None


def _slim_payment_required_header(terms):
    """Base64 PAYMENT-REQUIRED header value with duplicated bulk removed.

    Dec 30, 2026 catalog-health probe: headers reached 14,836 B
    (Solana) because the header duplicated the whole 402 body —
    outputSchema repeated in every accept plus top-level, bazaar
    output example, freeSample and upsell. Header-first clients
    behind 8 KB-header proxies (nginx/Envoy defaults) fail before
    paying. The header keeps everything a payer needs — version,
    error, resource and EVERY accept with exact scheme/network/
    asset/amount/payTo/timeout/extra — and drops only duplicated
    descriptive bulk, which stays in the 402 body, manifest and
    catalog. If still over target, progressively drop the bazaar
    schema, then extensions, then the resource description.
    Returns None when terms are unusable (caller keeps original)."""
    if not isinstance(terms, dict) or not terms.get("accepts"):
        return None
    slim = {k: v for k, v in terms.items()
            if k not in ("freeSample", "upsell", "outputSchema")}
    accepts = []
    for acc in terms.get("accepts") or []:
        if isinstance(acc, dict):
            accepts.append({k: v for k, v in acc.items()
                            if k != "outputSchema"})
    if not accepts:
        return None
    slim["accepts"] = accepts
    ext = slim.get("extensions")
    if isinstance(ext, dict):
        ext = {k: (dict(v) if isinstance(v, dict) else v)
               for k, v in ext.items()}
        bazaar = ext.get("bazaar")
        if isinstance(bazaar, dict):
            bazaar = dict(bazaar)
            info = bazaar.get("info")
            if isinstance(info, dict):
                bazaar["info"] = {k: v for k, v in info.items()
                                  if k != "output"}
            ext["bazaar"] = bazaar
        slim["extensions"] = ext

    def _enc(obj):
        return base64.b64encode(json.dumps(
            obj, separators=(",", ":")).encode()).decode()

    encoded = _enc(slim)
    if len(encoded) > 6144 and isinstance(slim.get("extensions"), dict):
        bazaar = slim["extensions"].get("bazaar")
        if isinstance(bazaar, dict) and "schema" in bazaar:
            bazaar = {k: v for k, v in bazaar.items() if k != "schema"}
            slim["extensions"] = {**slim["extensions"],
                                  "bazaar": bazaar}
            encoded = _enc(slim)
    if len(encoded) > 6144 and isinstance(slim.get("extensions"), dict) \
            and "bazaar" in slim["extensions"]:
        slim["extensions"] = {k: v for k, v in
                              slim["extensions"].items()
                              if k != "bazaar"}
        encoded = _enc(slim)
    if len(encoded) > 6144 and "extensions" in slim:
        slim = {k: v for k, v in slim.items() if k != "extensions"}
        encoded = _enc(slim)
    if len(encoded) > 6144 and isinstance(slim.get("resource"), dict):
        slim["resource"] = {k: v for k, v in slim["resource"].items()
                            if k != "description"}
        encoded = _enc(slim)
    return encoded


def _funnel_payer(headers):
    """Public payer address from the payment envelope, or None.
    EVM exact -> payload.authorization.from; generic envelopes ->
    payer/from/account/source. Solana signed-tx and Cardano nonce
    payloads carry no plain payer: those return None here and the
    registry joins the settlement record (which captures payer at
    settle time) for paid conversion. Never logs the header itself."""
    raw = None
    for name in PAYMENT_HEADERS:
        if headers.get(name):
            raw = headers[name]
            break
    obj = _funnel_decode_header(raw)
    if not obj:
        return None
    payload = obj.get("payload") if isinstance(
        obj.get("payload"), dict) else obj
    auth = payload.get("authorization")
    if isinstance(auth, dict) and auth.get("from"):
        return str(auth["from"])[:128]
    for key in ("payer", "from", "account", "source", "address"):
        if payload.get(key):
            return str(payload[key])[:128]
    return None


def _funnel_terms(req_headers, resp_headers):
    """(amount_atomic, asset, network) from the 402 payment-required
    terms, else the accepted terms echoed in the payment payload."""
    pr = _funnel_decode_header(
        resp_headers.get("payment-required")
        or resp_headers.get("x-payment-required"))
    accepts = (pr or {}).get("accepts")
    if isinstance(accepts, list) and accepts and isinstance(
            accepts[0], dict):
        a = accepts[0]
        return (str(a.get("amount") or a.get("maxAmountRequired")
                    or "")[:32] or None,
                str(a.get("asset") or "")[:128] or None,
                str(a.get("network") or "")[:64] or None)
    raw = None
    for name in PAYMENT_HEADERS:
        if req_headers.get(name):
            raw = req_headers[name]
            break
    obj = _funnel_decode_header(raw)
    acc = (obj or {}).get("accepted")
    if isinstance(acc, dict):
        return (str(acc.get("amount") or "")[:32] or None,
                str(acc.get("asset") or "")[:128] or None,
                str(acc.get("network") or "")[:64] or None)
    return None, None, None


_REJECTION_STAGES = frozenset({
    "verify", "settle", "payment_rejected",
    "payment_failed_no_reason", "upstream_5xx"})


def _rejection_stage(resp_body, status):
    # Stage only, derived from which sanitized reason field the rail
    # returned; never from free text. invalidReason = facilitator
    # verify rejected; errorReason = settle failed.
    try:
        obj = json.loads(resp_body or b"{}")
    except Exception:
        obj = None
    if isinstance(obj, dict):
        if obj.get("invalidReason") or obj.get("invalid_reason"):
            return "verify"
        if obj.get("errorReason") or obj.get("error_reason"):
            return "settle"
        err = obj.get("error")
        if isinstance(err, dict):
            return _rejection_stage(json.dumps(err).encode(), status)
    if status and int(status) >= 500:
        return "upstream_5xx"
    if _rejection_reason(resp_body):
        return "payment_rejected"
    return "payment_failed_no_reason"


_REJECTION_STAGES = frozenset({
    "verify", "settle", "payment_rejected",
    "payment_failed_no_reason", "upstream_5xx"})


def _rejection_stage(resp_body, status):
    # Stage only, derived from which sanitized reason field the rail
    # returned; never from free text. invalidReason = facilitator
    # verify rejected; errorReason = settle failed.
    try:
        obj = json.loads(resp_body or b"{}")
    except Exception:
        obj = None
    if isinstance(obj, dict):
        if obj.get("invalidReason") or obj.get("invalid_reason"):
            return "verify"
        if obj.get("errorReason") or obj.get("error_reason"):
            return "settle"
        err = obj.get("error")
        if isinstance(err, dict):
            return _rejection_stage(json.dumps(err).encode(), status)
    if status and int(status) >= 500:
        return "upstream_5xx"
    if _rejection_reason(resp_body):
        return "payment_rejected"
    return "payment_failed_no_reason"


def _rejection_reason(resp_body):
    # Facilitator verify-rejection reason only (sanitized token);
    # never log payloads, signatures, or free-text errors.
    try:
        obj = json.loads(resp_body or b"{}")
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    for key in ("invalidReason", "invalid_reason", "errorReason",
                "error_reason", "reason"):
        v = obj.get(key)
        if isinstance(v, str) and re.fullmatch(
                r"[a-z0-9_]{3,96}", v):
            return v
    err = obj.get("error")
    if isinstance(err, dict):
        return _rejection_reason(json.dumps(err).encode())
    return None


def _funnel_event(rail, method, path, query, req_headers, status,
                  resp_headers, resp_body=None):
    """Classify one proxied request into a funnel stage, or None to
    skip (health, rate-limit rejections, non-discovery free GETs are
    still recorded as free_other only when they carry src/referral)."""
    if path in HEALTH_PATHS or status == 429:
        return None
    has_payment = any(h in req_headers for h in PAYMENT_HEADERS)
    settled = bool(resp_headers.get("payment-response")
                   or resp_headers.get("x-payment-response")
                   or resp_headers.get("x-manteclaw-receipt"))
    sample = "x-manteclaw-sample" in resp_headers
    if sample and status == 200:
        kind = "free_sample"
    elif has_payment and status == 200 and settled:
        kind = "paid_success"
    elif has_payment and status == 200:
        kind = "paid_200_no_settle_header"
    elif has_payment:
        kind = "paid_attempt_failed"
    elif status == 402:
        kind = "unpaid_402"
    elif path in _FUNNEL_DISCOVERY and status in (200, 304):
        kind = "discovery"
    elif status == 200 and (_funnel_src(query) != "none"
                            or _funnel_referral_host(req_headers)):
        kind = "free_other"
    else:
        return None
    amount, asset, network = _funnel_terms(req_headers, resp_headers)
    return {
        "src": _funnel_src(query), "endpoint": path[:256],
        # Sample calls carry no payment header; the rail echoes the
        # SIWX sample wallet in a response header. Capture it for the
        # private registry join only (never logged, see _funnel_note).
        "payer": (_funnel_payer(req_headers)
                  or (resp_headers.get("x-manteclaw-sample-wallet")
                      or None)), "rail": rail,
        "kind": kind, "status": int(status), "method": method[:8],
        "amount_atomic": amount, "asset": asset, "network": network,
        "referral_host": _funnel_referral_host(req_headers),
        "ua_class": _funnel_ua_class(req_headers.get("user-agent")),
        "rejection_reason": (_rejection_reason(resp_body)
                             if kind == "paid_attempt_failed"
                             else None),
        "rejection_stage": (_rejection_stage(resp_body, status)
                            if kind == "paid_attempt_failed"
                            else None),
        "rejection_stage": (_rejection_stage(resp_body, status)
                            if kind == "paid_attempt_failed"
                            else None),
    }


def _funnel_worker():
    url = os.environ.get("REGISTRY_URL", "").strip().rstrip("/")
    secret = os.environ.get("REGISTRY_SECRET", "").strip()
    while True:
        event = _FUNNEL_Q.get()
        try:
            if url and secret:
                req = urllib.request.Request(
                    url + "/hits",
                    data=json.dumps(event).encode("utf-8"),
                    headers={"Content-Type": "application/json",
                             "X-Registry-Secret": secret},
                    method="POST")
                with urllib.request.urlopen(req, timeout=5.0):
                    pass
        except Exception:
            pass  # drop: funnel must never affect serving
        finally:
            _FUNNEL_Q.task_done()


# Sampled stdout logging (Dec 28, 2026 CPU prep): unpaid-402 sweeps
# dominate [funnel] print volume. Print only 1-in-N unpaid_402 lines
# (deterministic counter); paid/discovery/rejection lines and the
# registry /hits enqueue below are NEVER sampled, so funnel counts
# stay exact -- only the human log stream thins.
FUNNEL_402_LOG_SAMPLE_N = max(1, int(os.environ.get(
    "FRONT_PROXY_402_LOG_SAMPLE_N", "10")))
_FUNNEL_402_LOG_COUNT = [0]


def _funnel_log_sampled(event):
    if event.get("kind") != "unpaid_402":
        return True
    with _FUNNEL_LOCK:
        _FUNNEL_402_LOG_COUNT[0] += 1
        return _FUNNEL_402_LOG_COUNT[0] % FUNNEL_402_LOG_SAMPLE_N == 1 \
            or FUNNEL_402_LOG_SAMPLE_N == 1


def _funnel_note(rail, method, path, query, req_headers, status,
                 resp_headers, resp_body=None):
    """Enqueue one funnel event. Never raises, never blocks."""
    global _FUNNEL_WORKER_STARTED
    if not FUNNEL_ENABLED:
        return
    try:
        event = _funnel_event(rail, method, path, query, req_headers,
                              status, resp_headers, resp_body)
        if event is None:
            return
        if event.get("rejection_stage"):
            with _REJECTION_LOCK:
                k = (rail, event["rejection_stage"],
                     event.get("rejection_reason"))
                _REJECTION_COUNTS[k] = _REJECTION_COUNTS.get(k, 0) + 1
                count = _REJECTION_COUNTS[k]
            print("[rejection] " + json.dumps(
                {"rail": rail, "stage": event["rejection_stage"],
                 "reason": event.get("rejection_reason"),
                 "count": count}, sort_keys=True), flush=True)
        if FUNNEL_LOG and _funnel_log_sampled(event):
            print("[funnel] " + json.dumps(
                {**{k: v for k, v in event.items() if k != "payer"},
                 "ts": int(time.time())}, sort_keys=True),
                flush=True)
        # rejection_stage/reason persist via registry /hits
        # (sanitized counts only; registry re-sanitizes).
        with _FUNNEL_LOCK:
            if not _FUNNEL_WORKER_STARTED:
                threading.Thread(target=_funnel_worker,
                                 daemon=True).start()
                _FUNNEL_WORKER_STARTED = True
        _FUNNEL_Q.put_nowait(event)
    except Exception:
        pass


def _route(headers, method="GET"):
    """Return (rail, explicit) where explicit means the caller
    addressed a specific rail (legacy hostname, or the
    X-Manteclaw-Rail header on the consolidated host).
    Header routing applies to every method, payment-bearing and
    connect requests included (Dec 30, 2026); a non-Base legacy
    Host still wins. See module docstring for the safety argument."""
    host = headers.get("host", "").split(":")[0].strip().lower()
    rail = HOST_TO_RAIL.get(host)
    if rail is not None and rail != "base":
        return rail, True
    wanted = headers.get("x-manteclaw-rail", "").strip().lower()
    if wanted in RAIL_PORTS:
        return wanted, True  # explicit even for base: /health then answers for that rail, aggregate stays headerless
    return "base", False


def _forward_headers(headers, rail, cacheable=False, client_ip=None):
    drop = set(HOP_BY_HOP)
    drop.add("x-manteclaw-rail"); drop.update({"fly-client-ip","x-forwarded-for","x-real-ip"})
    for token in headers.get("connection", "").split(","):
        token = token.strip().lower()
        if token:
            drop.add(token)
    out = {k: v for k, v in headers.items() if k not in drop}
    # Original Host is preserved (httpx would otherwise send 127.0.0.1):
    # rails hardcode their public origin, but anything deriving URLs from
    # the request must keep seeing the legacy hostname.
    if "host" in headers:
        out["host"] = headers["host"]
        out.setdefault("x-forwarded-host", headers["host"])
    out.setdefault("x-forwarded-proto", "https")
    out["x-manteclaw-front-proxy"] = rail
    # Rails trust XFF only from this loopback proxy: overwrite any
    # client-supplied value with the IP resolved at the edge
    # (Fly-Client-IP validated, else socket peer). Without this the
    # rails saw 127.0.0.1 for everyone and per-IP caps were global.
    if client_ip:
        out["x-forwarded-for"] = client_ip
    # Loopback upstream: fetch identity, gzip once at the edge. Also
    # stops an upstream brotli body httpx cannot decode.
    out["accept-encoding"] = "identity"
    if cacheable:
        # Conditional requests are answered at the edge (ETag/304);
        # forwarding them could get an upstream 304 with no body to
        # cache or hash.
        out.pop("if-none-match", None)
        out.pop("if-modified-since", None)
    return out


# ---------------------------------------------------------------- rate limit

class TokenBucketLimiter:
    """Per-key token bucket. Capacity == per-minute limit (so the full
    minute's allowance is available as an initial burst), refilling at
    limit/60 tokens per second. Bounded key count with oldest-first
    eviction so a spoofed-IP flood cannot grow memory without limit."""

    def __init__(self, per_minute, max_keys=10000):
        self.per_minute = per_minute
        self.max_keys = max_keys
        self._buckets = {}  # key -> [tokens, last_seen_monotonic]

    def allow(self, key, now=None):
        """Return (allowed, retry_after_seconds)."""
        if self.per_minute <= 0:
            return True, 0
        now = time.monotonic() if now is None else now
        bucket = self._buckets.get(key)
        if bucket is None:
            if len(self._buckets) >= self.max_keys:
                # Evict the least-recently-seen ~10%.
                for old in sorted(self._buckets,
                                  key=lambda k: self._buckets[k][1]
                                  )[: max(1, self.max_keys // 10)]:
                    del self._buckets[old]
            bucket = [float(self.per_minute), now]
            self._buckets[key] = bucket
        tokens, last = bucket
        tokens = min(float(self.per_minute),
                     tokens + (now - last) * self.per_minute / 60.0)
        bucket[1] = now
        if tokens >= 1.0:
            bucket[0] = tokens - 1.0
            return True, 0
        bucket[0] = tokens
        retry = (1.0 - tokens) * 60.0 / self.per_minute
        return False, max(1, int(retry + 0.999))


_limiter_free = TokenBucketLimiter(RATE_LIMIT_PER_MIN)
_limiter_paid = TokenBucketLimiter(RATE_LIMIT_PAID_PER_MIN)
_limiter_browse = TokenBucketLimiter(int(os.environ.get('FRONT_PROXY_RATE_LIMIT_BROWSE_PER_MIN','300')))
_limiter_manifest = TokenBucketLimiter(int(os.environ.get(
    "FRONT_PROXY_RATE_LIMIT_MANIFEST_PER_MIN", "300")))

# --- Voidpay seller health + gateway POST (Dec 28, 2026, Alex approved) ---
# Listing svc_0c9e848b93424389a7437f620f5d412d, upstream is the exact
# GET /defi/gas-tracker URL. Secret ONLY via Fly secret
# VOIDPAY_HMAC_SECRET_HEX (never in source/logs/responses).
VOIDPAY_LISTING_ID = os.environ.get(
    "VOIDPAY_LISTING_ID", "svc_0c9e848b93424389a7437f620f5d412d")
VOIDPAY_HEALTH_URL = os.environ.get(
    "VOIDPAY_HEALTH_URL",
    "https://manteclaw-x402.fly.dev/defi/gas-tracker")
VOIDPAY_KEY_VERSION = os.environ.get("VOIDPAY_KEY_VERSION", "1")
_limiter_voidpay = TokenBucketLimiter(int(os.environ.get(
    "FRONT_PROXY_RATE_LIMIT_VOIDPAY_PER_MIN", "300")))
_voidpay_gas_cache = {"at": 0.0, "summary": None}
_voidpay_nonces = {}

def _voidpay_key():
    raw = os.environ.get("VOIDPAY_HMAC_SECRET_HEX", "").strip()
    if not raw:
        return None
    try:
        key = bytes.fromhex(raw)
    except ValueError:
        return None
    return key if len(key) == 32 else None

def _voidpay_hmac(key, fields):
    return hmac.new(key, "\n".join(str(f) for f in fields).encode(),
                    hashlib.sha256).hexdigest()

async def _voidpay_health(send, method, headers):
    """Verify signed Voidpay health GET; return True if handled."""
    key = _voidpay_key()
    listing = headers.get("x-voidpay-health-listing", "")
    kver = headers.get("x-voidpay-health-key-version", "")
    nonce = headers.get("x-voidpay-health-nonce", "")
    issued_s = headers.get("x-voidpay-health-issued-at", "")
    expires_s = headers.get("x-voidpay-health-expires-at", "")
    sig = headers.get("x-voidpay-signature", "").strip().lower()
    ok = False
    try:
        issued = int(issued_s); expires = int(expires_s)
        now_ms = int(time.time() * 1000)
        # Replay guard: prune + reject reused nonce within window.
        for n, exp in list(_voidpay_nonces.items()):
            if exp < now_ms:
                del _voidpay_nonces[n]
        if (key is not None and listing == VOIDPAY_LISTING_ID
                and kver == VOIDPAY_KEY_VERSION and nonce
                and len(nonce) <= 256 and nonce not in _voidpay_nonces
                and 0 < expires - issued <= 30000
                and issued - 5000 <= now_ms <= expires):
            expect = _voidpay_hmac(key, [
                "voidpay-health-request-v1", listing, kver,
                VOIDPAY_HEALTH_URL, nonce, issued_s, expires_s])
            ok = hmac.compare_digest(expect, sig)
    except (ValueError, TypeError):
        ok = False
    if not ok:
        await _send_json(send, 401, {
            "error": "voidpay_health_verification_failed"},
            method, headers)
        return True
    _voidpay_nonces[nonce] = expires
    observed = int(time.time() * 1000)
    resp_sig = _voidpay_hmac(key, [
        "voidpay-health-response-v1", listing, kver,
        VOIDPAY_HEALTH_URL, nonce, issued_s, expires_s,
        str(observed), "ok"])
    await _send_json(send, 200, {
        "listingId": listing, "keyVersion": int(kver),
        "url": VOIDPAY_HEALTH_URL, "nonce": nonce,
        "issuedAtMs": issued, "expiresAtMs": expires,
        "observedAtMs": observed, "status": "ok",
        "signature": resp_sig}, method, headers)
    return True


def _voidpay_post_authorized(headers, body):
    """Gateway POST must carry valid Voidpay HMAC; unsigned = blocked.
    Primary docs specify HMAC only for health; accept health-style
    signed headers, or x-voidpay-signature over raw body / canonical
    upstream fields, all keyed by the same listing secret."""
    key=_voidpay_key(); sig=headers.get("x-voidpay-signature","").strip().lower()
    if key is None or not sig: return False
    listing=headers.get("x-voidpay-health-listing","")
    kver=headers.get("x-voidpay-health-key-version","")
    nonce=headers.get("x-voidpay-health-nonce","")
    issued_s=headers.get("x-voidpay-health-issued-at","")
    expires_s=headers.get("x-voidpay-health-expires-at","")
    if listing and nonce:
        try:
            issued=int(issued_s); expires=int(expires_s); now_ms=int(time.time()*1000)
            for n,exp in list(_voidpay_nonces.items()):
                if exp<now_ms: del _voidpay_nonces[n]
            if not (listing==VOIDPAY_LISTING_ID and kver==VOIDPAY_KEY_VERSION and len(nonce)<=256 and nonce not in _voidpay_nonces and 0<expires-issued<=30000 and issued-5000<=now_ms<=expires):
                return False
            expect=_voidpay_hmac(key,["voidpay-health-request-v1",listing,kver,VOIDPAY_HEALTH_URL,nonce,issued_s,expires_s])
            if hmac.compare_digest(expect,sig):
                _voidpay_nonces[nonce]=expires; return True
            return False
        except (ValueError,TypeError):
            return False
    cands=[
        hmac.new(key,body,hashlib.sha256).hexdigest(),
        _voidpay_hmac(key,["voidpay-upstream-request-v1",VOIDPAY_LISTING_ID,VOIDPAY_HEALTH_URL,hashlib.sha256(body).hexdigest()]),
        _voidpay_hmac(key,["voidpay-call-request-v1",VOIDPAY_LISTING_ID,VOIDPAY_HEALTH_URL,hashlib.sha256(body).hexdigest()]),
    ]
    return any(hmac.compare_digest(c,sig) for c in cands)

async def _voidpay_gas_summary():
    now = time.monotonic()
    if (_voidpay_gas_cache["summary"]
            and now - _voidpay_gas_cache["at"] < 15):
        return _voidpay_gas_cache["summary"]
    client = _get_client()
    async def rpc(method_name):
        last = None
        for url in ("https://mainnet.base.org",
                    "https://base-rpc.publicnode.com",
                    "https://base.drpc.org"):
            try:
                r = await client.post(url, json={
                    "jsonrpc": "2.0", "id": 1, "method": method_name,
                    "params": []}, timeout=httpx.Timeout(10.0))
                return int(r.json()["result"], 16)
            except Exception as exc:
                last = exc
        raise last
    gas_price, priority = await asyncio.gather(
        rpc("eth_gasPrice"), rpc("eth_maxPriorityFeePerGas"))
    summary = (
        f"Base gas tracker: gasPrice {gas_price/1e9:.6f} gwei, "
        f"maxPriorityFeePerGas {priority/1e9:.6f} gwei "
        f"(observed {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}). "
        "One of 233 Base endpoints (1,143 across Base, Solana, XRPL, "
        "Cardano, Polygon); catalog "
        "https://manteclaw-x402.fly.dev/catalog")[:1200]
    _voidpay_gas_cache.update(at=now, summary=summary)
    return summary

BROWSE_PATHS={'/catalog','/llms.txt','/.well-known/x402','/.well-known/agent.json','/.well-known/ai-catalog.json','/quickstart','/quickstart.md','/skill.md','/verify-receipt','/verify-receipt.html','/catalog-exercised.json','/docs','/changelog','/status','/status.html'}

# --- POST quote-first (Dec 28, 2026, Alex approved item 9) ---
# Paid rail routes are GET/HEAD-only, so a direct unpaid POST used to
# answer 405 (401 on Base /defi/gas-tracker, where the Voidpay gateway
# intercept claimed every POST) with no price -- gateways/agents that
# POST JSON input could never discover terms. Now: a POST to a paid
# route is translated at the proxy to the equivalent GET (JSON body
# scalar fields merge into the query string; URL query wins), so
# unpaid POST answers the same 402 quote as GET on every rail, and a
# paid POST runs the same handler/payment/receipt flow as GET.
# Ordering guarantees:
#   * quote-first: unpaid POST gets 402 even if its body is invalid
#     (body ignored for the quote; terms are path-priced).
#   * paid invalid input is validated BEFORE settlement: a payment-
#     or auth-bearing POST with a malformed/non-object/non-scalar
#     body answers 400 x-manteclaw-not-charged at the proxy and the
#     payment header never reaches the rail (authorization nonce
#     unconsumed, retryable after fixing input). Semantically invalid
#     values (bad address etc.) are rejected by the rail handler as
#     non-200 error dicts, which the x402 middleware does not settle.
# Native free POST routes and free GET surfaces are never translated.
# Kill switch: FRONT_PROXY_POST_QUOTE=0 restores POST passthrough
# (Voidpay gateway scoping below stays: it is a correctness fix).
POST_QUOTE_ENABLED = os.environ.get(
    "FRONT_PROXY_POST_QUOTE", "1") != "0"
POST_NATIVE_PATHS = {
    "/", "/a2a", "/bug-report", "/x402/connect",
    "/buyer-claim", "/buyer-claim/challenge", "/buyer-claim/session",
    "/receipt-recovery/challenge", "/receipt-recovery/redeem",
}
_POST_QUOTE_EXCLUDED = BROWSE_PATHS | MANIFEST_PATHS | HEALTH_PATHS | {
    "/terms", "/terms.html", "/privacy", "/privacy.html",
    "/logo-192.png", "/mcp.json", "/agent.json",
    "/.well-known/agent-card.json", "/openapi.json",
    "/.well-known/openapi.json",
}
_POST_FIELD_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


def _is_voidpay_gateway(headers):
    """True only for requests actually coming through Voidpay's
    gateway (any x-voidpay-* header). Direct buyers send none and
    must see the ordinary x402 flow, never the HMAC gate."""
    return any(k.startswith("x-voidpay-") for k in headers)


def _post_quote_query(query, body):
    """Merge a POST JSON body into the query string for the GET
    translation. Returns (merged_query, error_detail_or_None).
    Empty body merges cleanly; body must otherwise be a JSON object
    of scalar fields (the paid handlers take path/query params)."""
    if not body or not body.strip():
        return query, None
    try:
        obj = json.loads(body)
    except Exception:
        return query, "request body is not valid JSON"
    if not isinstance(obj, dict):
        return query, "request body must be a JSON object of input fields"
    if len(obj) > 64:
        return query, "request body has too many input fields (max 64)"
    pairs = parse_qsl(query, keep_blank_values=True)
    seen = {k for k, _v in pairs}
    for key, value in obj.items():
        if not isinstance(key, str) or not _POST_FIELD_RE.match(key):
            return query, f"invalid input field name: {key!r}"
        if isinstance(value, bool):
            value = "true" if value else "false"
        elif isinstance(value, (int, float)):
            value = repr(value)
        elif not isinstance(value, str):
            return query, (
                f"input field {key!r} must be a scalar "
                "(string/number/boolean); pass it as a query "
                "parameter instead")
        if len(value) > 2048:
            return query, f"input field {key!r} is too long (max 2048)"
        if key not in seen:  # explicit URL query wins over body
            pairs.append((key, value))
            seen.add(key)
    return urlencode(pairs), None



def _client_ip(scope, headers):
    # Trust Fly-Client-IP only on Fly edge (FLY_APP_NAME set by Fly)
    # or explicit opt-in; validate as IP. Never trust XFF from client.
    if os.environ.get("FLY_APP_NAME") or os.environ.get("TRUST_FLY_CLIENT_IP")=="1":
        fly_ip = headers.get("fly-client-ip", "").strip()
        if fly_ip:
            import ipaddress
            try: return str(ipaddress.ip_address(fly_ip))
            except ValueError: pass
    client = scope.get("client")
    return client[0] if client else "unknown"


# ---------------------------------------------------------------- responses

def _accepts_gzip(headers):
    for part in headers.get("accept-encoding", "").split(","):
        token, _, params = part.strip().partition(";")
        if token.strip().lower() in ("gzip", "*"):
            q = params.strip().lower().replace(" ", "")
            if q not in ("q=0", "q=0.0", "q=0.00", "q=0.000"):
                return True
    return False


_COMPRESSIBLE_PREFIXES = ("text/",)
_COMPRESSIBLE_TYPES = {
    "application/json",
    "application/javascript",
    "application/xml",
    "application/xhtml+xml",
    "image/svg+xml",
}


def _compressible(content_type):
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype == "text/event-stream":
        return False
    return ctype.startswith(_COMPRESSIBLE_PREFIXES) or \
        ctype in _COMPRESSIBLE_TYPES or ctype.endswith("+json")


def _header_value(headers_list, name):
    for k, v in headers_list:
        if k == name:
            return v.decode("latin-1")
    return None


async def _send_body(send, status, headers_list, body, method, req_headers):
    """Send a complete response, applying edge gzip when appropriate.
    headers_list is [(bytes, bytes)] WITHOUT content-length/encoding;
    both are computed here."""
    headers = list(headers_list)
    cache_control = _header_value(headers, b"cache-control") or ""
    if (
        GZIP_ENABLED
        and method != "HEAD"
        and status not in (204, 304)
        and len(body) >= GZIP_MIN_BYTES
        and _accepts_gzip(req_headers)
        and _compressible(_header_value(headers, b"content-type"))
        and "no-transform" not in cache_control.lower()
    ):
        body = gzip.compress(body, compresslevel=6, mtime=0)
        headers.append((b"content-encoding", b"gzip"))
        vary = _header_value(headers, b"vary")
        if vary is None:
            headers.append((b"vary", b"Accept-Encoding"))
        elif "accept-encoding" not in vary.lower() and vary.strip() != "*":
            headers = [
                (k, v + b", Accept-Encoding") if k == b"vary" else (k, v)
                for k, v in headers
            ]
    # Security headers on every proxied/static/cache response (audit
    # Dec 27, 2026 low batch). CSP: catalog pages use inline script/style
    # + Google Fonts + LaunchNest badge; JSON gets a locked-down policy.
    _ct = (_header_value(headers, b"content-type") or "").lower()
    if "text/html" in _ct:
        _csp = (b"default-src 'self'; script-src 'self' 'unsafe-inline'; "
                b"style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                b"font-src https://fonts.gstatic.com; "
                b"img-src 'self' data: https://launchnest.io; "
                b"connect-src 'self' https://manteclaw-x402-registry.fly.dev "
                b"https://manteclaw-mcp-lite.fly.dev; frame-ancestors 'none'; "
                b"base-uri 'self'; form-action 'self'")
    elif "json" in _ct:
        _csp = b"default-src 'none'; sandbox"
    else:
        _csp = b"default-src 'none'; sandbox"
    for _k, _v in ((b"strict-transport-security",
                    b"max-age=31536000; includeSubDomains"),
                   (b"x-content-type-options", b"nosniff"),
                   (b"referrer-policy", b"strict-origin-when-cross-origin"),
                   (b"x-frame-options", b"DENY"),
                   (b"permissions-policy",
                    b"camera=(), microphone=(), geolocation=(), payment=()"),
                   (b"content-security-policy", _csp)):
        if _header_value(headers, _k) is None:
            headers.append((_k, _v))
    # Vary even when this variant was not gzipped (shared-cache correctness).
    if _compressible(_header_value(headers, b"content-type")):
        _vary = _header_value(headers, b"vary")
        if _vary is None:
            headers.append((b"vary", b"Accept-Encoding"))
        elif "accept-encoding" not in _vary.lower() and _vary.strip() != "*":
            headers = [(k, v + b", Accept-Encoding") if k == b"vary" else (k, v)
                       for k, v in headers]
    headers.append((b"content-length", str(len(body)).encode()))
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": headers,
    })
    await send({
        "type": "http.response.body",
        "body": b"" if method == "HEAD" else body,
    })


async def _send_json(send, status, payload, method="GET", req_headers=None,
                     extra_headers=()):
    body = json.dumps(payload).encode()
    await _send_body(
        send, status,
        [(b"content-type", b"application/json"),
         (b"cache-control", b"no-store")] + list(extra_headers),
        body, method, req_headers or {})


# ---------------------------------------------------------------- health

_health_cache = {"at": 0.0, "payload": None, "all_ok": False,
                 "any_ok": False}
_health_lock = None


async def _probe_rails():
    client = _get_client()

    async def probe(rail, port):
        try:
            resp = await client.get(
                f"http://127.0.0.1:{port}/health",
                timeout=httpx.Timeout(HEALTH_TIMEOUT),
            )
            info = {"ok": resp.status_code == 200,
                    "status_code": resp.status_code, "port": port}
            try:
                data = resp.json()
                for key in ("service", "network", "chain", "endpoints",
                            "paid_endpoints", "status"):
                    if key in data:
                        info[key] = data[key]
            except Exception:
                pass
            return rail, info
        except Exception as exc:  # connection refused, timeout, ...
            return rail, {"ok": False, "port": port,
                          "error": type(exc).__name__}

    results = dict(await asyncio.gather(
        *(probe(rail, port) for rail, port in RAIL_PORTS.items())))
    healthy = sum(1 for info in results.values() if info["ok"])
    status = ("ok" if healthy == len(results)
              else "degraded" if healthy else "down")
    payload = {
        "status": status,
        "service": "manteclaw-x402-consolidated",
        "healthy_rails": healthy,
        "total_rails": len(results),
        "rails": results,
    }
    return payload, healthy == len(results), healthy > 0


async def _aggregate_health(send, method, req_headers, strict):
    global _health_lock
    if _health_lock is None:
        _health_lock = asyncio.Lock()
    now = time.monotonic()
    if (_health_cache["payload"] is None
            or now - _health_cache["at"] >= HEALTH_CACHE_TTL):
        async with _health_lock:
            # Re-check inside the lock: concurrent callers coalesce
            # onto the probe the first one ran.
            now = time.monotonic()
            if (_health_cache["payload"] is None
                    or now - _health_cache["at"] >= HEALTH_CACHE_TTL):
                payload, all_ok, any_ok = await _probe_rails()
                _health_cache.update(at=now, payload=payload,
                                     all_ok=all_ok, any_ok=any_ok)
    if strict:
        status_code = 200 if _health_cache["all_ok"] else 503
    else:
        # Degraded semantics: Fly keeps routing while >=1 rail serves.
        status_code = 200 if _health_cache["any_ok"] else 503
    await _send_json(send, status_code, _health_cache["payload"],
                     method, req_headers)


# ------------------------------------------------- docs/changelog/status
# Agent-native-registry Tier-1 audit (Dec 30, 2026): /docs, /changelog
# and /status 404'd on the x402 host (catalog/llms.txt/openapi already
# public). Served by the proxy on every rail host, like /quickstart;
# no paid route, price or rail behaviour changes. /status reuses the
# aggregate rail probe (same 5s cache as /health); HTML by default,
# ?format=json (or Accept: application/json without text/html) for
# machines. Status code mirrors /health: 200 while >=1 rail serves,
# 503 only when no rail answers.
_DOCS_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Manteclaw x402 API — Documentation</title>
<meta name="description" content="Public documentation for the Manteclaw x402 API: 1,143 pay-per-call endpoints across Base, Solana, XRPL, Cardano and Polygon. Catalog, OpenAPI spec, quickstart, status and changelog.">
<style>body{font:16px/1.55 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;max-width:820px;margin:40px auto;padding:0 18px;color:#1a1a1a}a{color:#0b57d0}code{font:13px ui-monospace,Menlo,Consolas,monospace;background:#f4f4f4;padding:1px 5px;border-radius:4px}</style>
</head><body>
<h1>Manteclaw x402 API — Documentation</h1>
<p>Pay-per-call data APIs over the x402 protocol: <strong>1,143 paid
endpoints</strong> across five rails — Base (233), Solana (227),
XRPL (228), Cardano (228) and Polygon (227). No account, no API key:
an unpaid request returns HTTP 402 with the exact price and payment
terms; retry with a signed payment header and the response carries an
Ed25519-signed receipt binding settlement and delivery.</p>
<h2>Start here</h2>
<ul>
<li><a href="/catalog">Endpoint catalog</a> — every endpoint with its price.</li>
<li><a href="/quickstart">Quickstart</a> — payment flow, free daily sample, worked examples.</li>
<li><a href="/skill.md">skill.md</a> — agent-readable usage guide.</li>
<li><a href="/llms.txt">llms.txt</a> — machine-readable service summary.</li>
<li><a href="/openapi.json">OpenAPI 3.1 spec</a> — machine-readable API description.</li>
<li><a href="/.well-known/x402">/.well-known/x402</a> — x402 discovery manifest.</li>
<li><a href="/verify-receipt">Receipt verifier</a> — check a signed receipt client-side.</li>
</ul>
<h2>How payment works</h2>
<ol>
<li>Pick an endpoint from the <a href="/catalog">catalog</a> and send an unpaid request.</li>
<li>The 402 response lists <code>accepts</code>: network, asset, amount and payTo for that rail.</li>
<li>Sign the payment authorization with your wallet and retry with the
<code>PAYMENT-SIGNATURE</code> header. Invalid payments or inputs are
rejected before settlement and never charged.</li>
<li>The 200 response includes a signed receipt; verify it at
<a href="/verify-receipt">/verify-receipt</a> or against the hosted
<a href="https://manteclaw-x402-registry.fly.dev/docs">receipt registry</a>.</li>
</ol>
<h2>Rails</h2>
<ul>
<li>Base — <a href="https://manteclaw-x402.fly.dev/catalog">manteclaw-x402.fly.dev</a> (233 endpoints)</li>
<li>Solana — <a href="https://manteclaw-x402-solana.fly.dev/catalog">manteclaw-x402-solana.fly.dev</a> (227 endpoints)</li>
<li>XRPL — <a href="https://manteclaw-x402-xrpl.fly.dev/catalog">manteclaw-x402-xrpl.fly.dev</a> (228 endpoints)</li>
<li>Cardano — <a href="https://manteclaw-x402-cardano.fly.dev/catalog">manteclaw-x402-cardano.fly.dev</a> (228 endpoints)</li>
<li>Polygon — <a href="https://manteclaw-x402-polygon.fly.dev/catalog">manteclaw-x402-polygon.fly.dev</a> (227 endpoints)</li>
</ul>
<p>On the consolidated host, select a rail with the
<code>X-Manteclaw-Rail</code> header (<code>base</code>,
<code>solana</code>, <code>xrpl</code>, <code>cardano</code>,
<code>polygon</code>); legacy rail hostnames keep working.</p>
<h2>More</h2>
<p><a href="/status">Service status</a> ·
<a href="/changelog">Changelog</a> ·
<a href="https://manteclaw-mcp-lite.fly.dev/mcp">MCP server</a> (free, read-only discovery tools) ·
<a href="https://manteclaw-x402-registry.fly.dev/docs">Receipt registry docs</a> ·
<a href="https://github.com/manteclaw/manteclaw-x402">Source on GitHub</a></p>
<p>Questions: manteclaw@proton.me</p>
</body></html>
"""

_CHANGELOG_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Manteclaw x402 API — Changelog</title>
<meta name="description" content="Changelog for the Manteclaw x402 API: dated shipped changes across the five rails (Base, Solana, XRPL, Cardano, Polygon), receipt registry and discovery surfaces.">
<style>body{font:16px/1.55 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;max-width:820px;margin:40px auto;padding:0 18px;color:#1a1a1a}a{color:#0b57d0}</style>
</head><body>
<h1>Manteclaw x402 API — Changelog</h1>
<p>Dated shipped changes. Endpoint prices live in the
<a href="/catalog">catalog</a>; this page tracks behaviour and
discovery surfaces, not price history.</p>
<h2>2027-01-01</h2>
<ul>
<li>Offer-to-receipt join: amount/asset non-null in hashed offer_terms (accepted-terms fallback when facilitator omits), introOffer and per-challenge nonce inside signed offer payload, settled_amount/amount_source/offer_nonce on signed receipt.</li>
<li>Catalog pages state five-rail aggregate 1,143 and intro offer; src attribution tags expanded (cogdepot, plainstack, weverlabs, forumforagents, others).</li>
<li>Tenant verify returns public key + canonical form for local verification; key-pins document with fail-closed rule; key history v2 predecessor-signed chain rule.</li>
<li>cogDepot liveness route carried into image.</li>
</ul>
<h2>2026-12-30</h2>
<ul>
<li>Added public <a href="/docs">/docs</a>, <a href="/changelog">/changelog</a>
and <a href="/status">/status</a> pages on the x402 host (agent-readiness audit fix).</li>
<li>Front proxy: <code>X-Manteclaw-Rail</code> header routing now honoured
for every method on the consolidated host, payment-bearing and connect
requests included; legacy rail hostnames still win.</li>
</ul>
<h2>2026-12-29</h2>
<ul>
<li>A2A dual-version support: agent card lists 1.0 and 0.3.0 interfaces,
with 1.0 response shaping when the client sends A2A-Version 1.x.</li>
<li>Free <code>/bug-report</code> endpoint on all five rails.</li>
<li>Signed receipts: verdict label (native/backfilled) included in receipt payloads.</li>
<li>Catalog parity restored at 1,143 paid endpoints (233/227/228/228/227).</li>
</ul>
<h2>2026-12-28</h2>
<ul>
<li>POST quote-first: an unpaid POST to a paid route returns the same 402
quote as GET; paid invalid input is rejected before settlement, never charged.</li>
<li>Buyer-funnel instrumentation (measure-only), catalog filters and the
public receipt verifier page.</li>
<li>Discovery hardening: manifest/OpenAPI rate-limit bucket and edge caching.</li>
</ul>
<h2>2026-12-27</h2>
<ul>
<li>Added <a href="/quickstart">/quickstart</a> redirect to the rail skill file.</li>
<li>Security headers on every proxied/static response; request-body cap at the front proxy.</li>
</ul>
<h2>2026-12-26</h2>
<ul>
<li>Extra settlement currencies enabled per rail (see each rail catalog for accepts).</li>
<li>Hosted receipt registry: 100 free wallet-bound records, $1.00 USDC per 1,000 top-up.</li>
</ul>
<p><a href="/docs">Documentation</a> · <a href="/status">Status</a> ·
<a href="/catalog">Catalog</a> ·
<a href="https://github.com/manteclaw/manteclaw-x402">Source on GitHub</a></p>
</body></html>
"""

_DISCOVERY_PAGES = {"/docs": _DOCS_PAGE, "/changelog": _CHANGELOG_PAGE}
STATUS_PATHS = {"/status", "/status.html"}


async def _status_payload():
    """Aggregate rail probe shared with /health (same cache)."""
    global _health_lock
    if _health_lock is None:
        _health_lock = asyncio.Lock()
    now = time.monotonic()
    if (_health_cache["payload"] is None
            or now - _health_cache["at"] >= HEALTH_CACHE_TTL):
        async with _health_lock:
            now = time.monotonic()
            if (_health_cache["payload"] is None
                    or now - _health_cache["at"] >= HEALTH_CACHE_TTL):
                payload, all_ok, any_ok = await _probe_rails()
                _health_cache.update(at=now, payload=payload,
                                     all_ok=all_ok, any_ok=any_ok)
    return (_health_cache["payload"], _health_cache["all_ok"],
            _health_cache["any_ok"])


def _status_page(payload):
    rails = payload.get("rails", {})
    rows = "".join(
        "<tr><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            rail,
            "Operational" if info.get("ok") else "Unavailable",
            info.get("paid_endpoints", info.get("endpoints", "")))
        for rail, info in rails.items())
    overall = ("All systems operational" if payload.get("status") == "ok"
               else "Degraded service" if payload.get("status") == "degraded"
               else "Service unavailable")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Manteclaw x402 API — Status</title>
<meta name="description" content="Live status page for the Manteclaw x402 API: operational state of the Base, Solana, XRPL, Cardano and Polygon rails.">
<style>body{{font:16px/1.55 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;max-width:820px;margin:40px auto;padding:0 18px;color:#1a1a1a}}a{{color:#0b57d0}}table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #ccc;padding:8px 10px;text-align:left}}</style>
</head><body>
<h1>Manteclaw x402 API — Status</h1>
<p><strong>{overall}</strong> · {payload.get("healthy_rails", 0)}/{payload.get("total_rails", 0)} rails operational · generated {time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}</p>
<table><tr><th>Rail</th><th>Status</th><th>Paid endpoints</th></tr>{rows}</table>
<p>Machine-readable: <a href="/status?format=json">/status?format=json</a> ·
<a href="/health">/health</a> (aggregate) ·
<a href="https://manteclaw-x402-registry.fly.dev/status.html">receipt registry status</a></p>
<p><a href="/docs">Documentation</a> · <a href="/changelog">Changelog</a> ·
<a href="/catalog">Catalog</a></p>
</body></html>
"""


# OpenAPI shape fix (same audit): the rail spec is valid JSON at
# /openapi.json but info carries no description/contact and operations
# carry requestBody on GET/HEAD, which strict validators reject. The
# proxy enriches a cached copy per rail -- fields added only, paid
# paths/prices untouched -- and falls through to the plain upstream
# response on any failure.
#
# Dec 31, 2026 enrichment: every paid operation documents its 402
# response (shared components.responses entry: PAYMENT-REQUIRED
# header + JSON terms schema, referenced per operation so the spec
# stays inside the 900 KB discovery budget) and its parameters
# (path-template params synthesized when upstream omitted them,
# existing path/query params preserved and given description/schema
# defaults, path-item params copied into each operation so parsers
# that only read operations still see them). Free surfaces
# (docs/changelog/status/health/catalog + the discovery/static sets
# above) never document a 402. Documentation only: no path, price
# (x-payment-info), or runtime behaviour changes.
_openapi_cache = {}

_OPENAPI_VERBS = ("get", "put", "post", "delete", "options", "head",
                  "patch", "trace")
# Free = never 402. The five named surfaces plus this proxy's known
# free discovery/static routes; everything else is a paid operation.
_OPENAPI_FREE_PATHS = (
    {"/docs", "/changelog", "/status", "/status.html", "/health",
     "/healthz", "/catalog", "/bug-report"}
    | BROWSE_PATHS | MANIFEST_PATHS | HEALTH_PATHS
    | set(STATIC_ASSETS))
_OPENAPI_TEMPLATE_RE = re.compile(r"\{([^{}:/]+)(?::([^{}]+))?\}")
_OPENAPI_CONVERTER_TYPES = {"int": "integer", "float": "number",
                            "path": "string", "str": "string",
                            "uuid": "string"}


def _openapi_is_free(path):
    return path.rstrip("/") in _OPENAPI_FREE_PATHS or path == "/"


def _openapi_resolve_ref(spec, obj):
    """Resolve a local #/... $ref one level; return obj otherwise."""
    if isinstance(obj, dict):
        ref = obj.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/"):
            node = spec
            for part in ref[2:].split("/"):
                part = part.replace("~1", "/").replace("~0", "~")
                if not isinstance(node, dict) or part not in node:
                    return obj
                node = node[part]
            if isinstance(node, dict):
                return node
    return obj


def _openapi_component(spec, kind, base_name, value):
    """Install value under components.<kind>, reusing an identical
    existing entry and never clobbering a different upstream entry
    that happens to share the name. Returns the component name."""
    bucket = spec.setdefault("components", {}).setdefault(kind, {})
    name, suffix = base_name, 2
    while name in bucket and bucket[name] != value:
        name = f"{base_name}{suffix}"
        suffix += 1
    bucket[name] = value
    return name


def _openapi_402_ref(spec):
    """$ref to the shared 402 response (built once per spec)."""
    accept = {
        "type": "object",
        "description": "One accepted payment option; pay exactly "
                       "one accepts entry.",
        "required": ["scheme", "network", "asset", "payTo"],
        "properties": {
            "scheme": {"type": "string", "example": "exact"},
            "network": {"type": "string",
                        "description": "CAIP-2 network id, e.g. "
                                       "eip155:8453 (Base)."},
            "amount": {"type": "string",
                       "description": "Price in atomic units of "
                                      "asset (decimal string)."},
            "maxAmountRequired": {
                "type": "string",
                "description": "Legacy v1 alias of amount, when "
                               "present instead of amount."},
            "asset": {"type": "string",
                      "description": "Token contract/mint address."},
            "payTo": {"type": "string",
                      "description": "Recipient wallet address."},
            "maxTimeoutSeconds": {"type": "integer"},
            "extra": {"type": "object",
                      "additionalProperties": True},
            "outputSchema": {"type": "object",
                             "additionalProperties": True},
        },
        "additionalProperties": True,
    }
    accept_name = _openapi_component(
        spec, "schemas", "X402PaymentAccept", accept)
    body = {
        "type": "object",
        "description": "x402 payment terms for this endpoint. "
                       "Sign one accepts entry and retry the same "
                       "request with a PAYMENT-SIGNATURE header; "
                       "invalid payments/inputs are rejected "
                       "before settlement and never charged.",
        "required": ["x402Version", "accepts"],
        "properties": {
            "x402Version": {"type": "integer", "example": 2},
            "error": {"type": "string"},
            "resource": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "description": {"type": "string"},
                    "mimeType": {"type": "string"},
                },
                "additionalProperties": True},
            "accepts": {
                "type": "array", "minItems": 1,
                "items": {"$ref": "#/components/schemas/"
                                  + accept_name}},
            "extensions": {"type": "object",
                           "additionalProperties": True},
            "outputSchema": {"type": "object",
                             "additionalProperties": True},
            "freeSample": {"type": "object",
                           "additionalProperties": True},
            "upsell": {"type": "object",
                       "additionalProperties": True},
        },
        "additionalProperties": True,
    }
    body_name = _openapi_component(
        spec, "schemas", "X402PaymentRequired", body)
    response = {
        "description": "Payment required (x402). Unpaid request: "
                       "no charge. The PAYMENT-REQUIRED header and "
                       "this body carry the exact price and "
                       "payment terms for this endpoint; retry "
                       "with a signed PAYMENT-SIGNATURE header.",
        "headers": {
            "PAYMENT-REQUIRED": {
                "description": "Always present on 402. Base64-"
                               "encoded JSON payment terms (same "
                               "accepts as the body; descriptive "
                               "bulk may be slimmed from the "
                               "header copy).",
                "schema": {"type": "string",
                           "contentEncoding": "base64"},
            },
        },
        "content": {
            "application/json": {
                "schema": {"$ref": "#/components/schemas/"
                                   + body_name},
            },
        },
    }
    name = _openapi_component(
        spec, "responses", "X402PaymentRequired", response)
    return {"$ref": "#/components/responses/" + name}


def _openapi_402_documented(spec, response):
    """True if an existing 402 already documents the
    PAYMENT-REQUIRED header and a JSON body schema (keep it)."""
    resolved = _openapi_resolve_ref(spec, response)
    if not isinstance(resolved, dict):
        return False
    headers = resolved.get("headers")
    if not isinstance(headers, dict) or not any(
            isinstance(k, str) and k.lower() == "payment-required"
            for k in headers):
        return False
    content = resolved.get("content")
    if isinstance(content, dict):
        for media in content.values():
            if isinstance(media, dict) and "schema" in media:
                return True
    return False


def _openapi_document_param(spec, param):
    """Fill description/schema/required defaults on one parameter
    in place; existing values are never altered (except path
    params, which OpenAPI requires to be required=true)."""
    resolved = _openapi_resolve_ref(spec, param)
    if not isinstance(resolved, dict):
        return
    name, where = resolved.get("name"), resolved.get("in")
    if not isinstance(name, str) or not isinstance(where, str):
        return
    resolved.setdefault(
        "description", f"{where.capitalize()} parameter: {name}.")
    if "schema" not in resolved and "content" not in resolved:
        resolved["schema"] = {"type": "string"}
    if where == "path":
        resolved["required"] = True
    else:
        resolved.setdefault("required", False)


def _openapi_param_key(spec, param):
    resolved = _openapi_resolve_ref(spec, param)
    if isinstance(resolved, dict) and isinstance(
            resolved.get("name"), str) and isinstance(
            resolved.get("in"), str):
        return (resolved["name"], resolved["in"])
    return None


def _enrich_openapi(spec, host):
    if not isinstance(spec, dict):
        return spec
    info = spec.setdefault("info", {})
    info.setdefault(
        "description",
        "Manteclaw x402 API: 1,143 pay-per-call endpoints across "
        "Base, Solana, XRPL, Cardano and Polygon. Unpaid requests "
        "return HTTP 402 with exact payment terms; paid responses "
        "carry Ed25519-signed receipts. Docs: "
        "https://manteclaw-x402.fly.dev/docs · Catalog: "
        "https://manteclaw-x402.fly.dev/catalog · Status: "
        "https://manteclaw-x402.fly.dev/status")
    info.setdefault("contact", {"name": "Manteclaw",
                                "email": "manteclaw@proton.me",
                                "url": "https://manteclaw-x402.fly.dev/docs"})
    spec.setdefault("servers", [{"url": f"https://{host}"}])
    spec.setdefault("externalDocs", {
        "description": "Manteclaw x402 documentation",
        "url": "https://manteclaw-x402.fly.dev/docs"})
    paths = spec.setdefault("paths", {})
    if not isinstance(paths, dict):
        return spec
    for path, summary in (("/docs", "Public API documentation"),
                          ("/changelog", "Dated changelog"),
                          ("/status", "Live rail status page"),
                          ("/health", "Aggregate rail health"),
                          ("/catalog", "Endpoint catalog with prices")):
        paths.setdefault(path, {"get": {
            "summary": summary,
            "responses": {"200": {"description": "OK"}}}})
    # Known query params on free surfaces we serve ourselves.
    _free_query = {
        "/status": [{
            "name": "format", "in": "query", "required": False,
            "description": "Set to json for the machine-readable "
                           "status payload; HTML otherwise.",
            "schema": {"type": "string", "enum": ["json"]}}],
        "/status.html": [{
            "name": "format", "in": "query", "required": False,
            "description": "Set to json for the machine-readable "
                           "status payload; HTML otherwise.",
            "schema": {"type": "string", "enum": ["json"]}}],
    }
    payment_required_ref = None
    for path, ops in paths.items():
        if not isinstance(path, str) or not isinstance(ops, dict):
            continue
        template_params = [
            (name, _OPENAPI_CONVERTER_TYPES.get(converter, "string"))
            for name, converter in _OPENAPI_TEMPLATE_RE.findall(path)]
        inherited = ops.get("parameters")
        inherited = inherited if isinstance(inherited, list) else []
        for param in inherited:
            if isinstance(param, dict):
                _openapi_document_param(spec, param)
        for verb in _OPENAPI_VERBS:
            op = ops.get(verb)
            if not isinstance(op, dict):
                continue
            if verb in ("get", "head", "delete"):
                op.pop("requestBody", None)
            # --- parameters: existing (op + path-item) + template
            params = op.get("parameters")
            params = [p for p in params if isinstance(p, dict)] \
                if isinstance(params, list) else []
            seen = set()
            merged = []
            for param in params:
                key = _openapi_param_key(spec, param)
                if key is not None:
                    if key in seen:
                        continue
                    seen.add(key)
                merged.append(param)
            for param in inherited:
                if not isinstance(param, dict):
                    continue
                key = _openapi_param_key(spec, param)
                if key is not None:
                    if key in seen:
                        continue
                    seen.add(key)
                # Copy inherited params so each operation is
                # self-describing without aliasing the path item.
                merged.append(json.loads(json.dumps(param)))
            for param in merged:
                _openapi_document_param(spec, param)
            synthesized = []
            for name, ptype in template_params:
                if (name, "path") not in seen:
                    synthesized.append({
                        "name": name, "in": "path", "required": True,
                        "description": f"Path parameter: {name}.",
                        "schema": {"type": ptype}})
                    seen.add((name, "path"))
            for param in _free_query.get(path.rstrip("/"), []):
                if (param["name"], "query") not in seen:
                    merged.append(json.loads(json.dumps(param)))
                    seen.add((param["name"], "query"))
            # Path params first; explicit [] documents "no input".
            op["parameters"] = synthesized + merged
            # --- responses: 402 on paid ops, never on free paths
            responses = op.get("responses")
            if not isinstance(responses, dict) or not responses:
                responses = {"200": {"description": "OK"}}
                op["responses"] = responses
            if _openapi_is_free(path):
                responses.pop("402", None)
                responses.pop(402, None)
            elif _openapi_402_documented(spec, responses.get("402")):
                # Keep upstream's 402; only fill a missing header
                # description so the header is documented either way.
                resolved = _openapi_resolve_ref(
                    spec, responses.get("402"))
                for key, header in resolved.get("headers", {}).items():
                    if isinstance(key, str) and \
                            key.lower() == "payment-required":
                        header = _openapi_resolve_ref(spec, header)
                        if isinstance(header, dict):
                            header.setdefault(
                                "description",
                                "Base64-encoded JSON payment terms "
                                "(same accepts as the 402 body).")
                            header.setdefault(
                                "schema", {"type": "string",
                                           "contentEncoding": "base64"})
            else:
                if payment_required_ref is None:
                    payment_required_ref = _openapi_402_ref(spec)
                responses.pop(402, None)
                responses["402"] = dict(payment_required_ref)
    return spec


async def _openapi_enriched(rail, host, req_headers=None,
                            client_ip=None):
    key = (rail, host)
    if key in _openapi_cache:
        return _openapi_cache[key]
    client = _get_client()
    # Forward like ordinary proxying (Host preserved, XFF = real
    # client): a bare loopback fetch lands in the rail's shared
    # 127.0.0.1 rate-limit bucket and can 429 under prober load.
    fwd = _forward_headers(req_headers or {"host": host}, rail,
                           cacheable=True, client_ip=client_ip)
    resp = await client.get(
        f"http://127.0.0.1:{RAIL_PORTS[rail]}/openapi.json",
        headers=fwd,
        timeout=httpx.Timeout(30.0, connect=10.0))
    if resp.status_code != 200:
        print(f"[openapi-enrich] upstream {rail} "
              f"{resp.status_code}", flush=True)
        return None
    spec = _enrich_openapi(resp.json(), host)
    body = json.dumps(spec, separators=(",", ":")).encode()
    _openapi_cache[key] = body
    return body


# ---------------------------------------------------------------- quickstart
# /quickstart 404'd on every rail (Dec 27, 2026 quickstart-friction
# audit). The rail skill file IS the quickstart (payment, sample,
# browse, endpoints), so redirect there instead of duplicating copy
# that would drift. ?src= is preserved (allowlisted tags only) so the
# attribution denominator survives the redirect.
QUICKSTART_PATHS = {"/quickstart", "/quickstart.md"}

# ------------------------------------------------ catalog exercised
# Public aggregate for the catalog "most exercised" sort (worker C
# item 4). The registry holds the raw hits (secret-authed); this
# proxy republishes ONLY per-endpoint counts with normalised paths
# (catalog_receipt_ui.aggregate_exercised strips any address/id path
# segment), cached 5 minutes per rail. Fail-soft: registry down or
# unconfigured -> empty counts + unavailable flag, catalog unaffected.
_EXERCISED_CACHE = {}
_EXERCISED_TTL = 300.0
VERIFIER_PATHS = {"/verify-receipt", "/verify-receipt.html"}


async def _catalog_exercised(rail):
    now = time.monotonic()
    hit = _EXERCISED_CACHE.get(rail)
    if hit is not None and now - hit[0] < _EXERCISED_TTL:
        return hit[1]
    payload = {
        "rail": rail,
        "counts": {},
        "unavailable": True,
        "definition": (
            "exercised = paid attempts recorded at the front proxy "
            "for this rail (settled or failed), all time; unpaid "
            "402 probes and discovery excluded. Counts only; "
            "endpoint paths are normalised, no addresses."),
        "generated_at": time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    url = os.environ.get("REGISTRY_URL", "").strip().rstrip("/")
    secret = os.environ.get("REGISTRY_SECRET", "").strip()
    if url and secret and _catalog_ui is not None:
        try:
            resp = await _get_client().get(
                url + "/endpoint-exercised",
                params={"rail": rail},
                headers={"X-Registry-Secret": secret},
                timeout=httpx.Timeout(3.0))
            if resp.status_code == 200:
                data = resp.json()
                rows = data.get("rows") if isinstance(data, dict) \
                    else None
                if isinstance(rows, list):
                    # Re-aggregate here even though the registry
                    # already did: the public surface never trusts
                    # an upstream path spelling.
                    payload["counts"] = _catalog_ui.aggregate_exercised(
                        [(r.get("endpoint"), r.get("kind"),
                          r.get("count")) for r in rows
                         if isinstance(r, dict)])
                    payload["unavailable"] = False
        except Exception:
            pass  # fail-soft, payload stays unavailable
    _EXERCISED_CACHE[rail] = (now, payload)
    return payload


def _quickstart_location(query):
    src = _funnel_src(query)
    if src not in ("none", "unknown"):
        return "/skill.md?src=" + src
    return "/skill.md"


def _challenge_needs_normalization(status, body, resp_headers,
                                   has_payment):
    """True when a payment-presenting request got a dummy/inconsistent
    error instead of a usable 402 challenge: XRPL answered a malformed
    PAYMENT-SIGNATURE with 400 + no PAYMENT-REQUIRED header, Cardano
    with a stub body carrying no accepts (Dec 27, 2026 audit). Also
    true for any 402 missing the PAYMENT-REQUIRED header. A real
    verify/settle failure (invalidReason/errorReason present) is
    never normalized -- its reason is the useful part."""
    if status == 402 and not (
            resp_headers.get("payment-required")
            or resp_headers.get("x-payment-required")):
        return True
    if not has_payment:
        return False
    if status == 400:
        return True
    if status != 402:
        return False
    try:
        obj = json.loads(body or b"{}")
    except Exception:
        return False
    if not isinstance(obj, dict):
        return False
    if obj.get("invalidReason") or obj.get("errorReason") or \
            obj.get("invalid_reason") or obj.get("error_reason"):
        return False
    return not obj.get("accepts")


# ---------------------------------------------------------------- cache

# key -> (expires_monotonic, status, headers_list, body, etag)
_response_cache = {}
_CACHE_MAX_ENTRIES = 128  # 5 rails x few hosts x ~8 paths, headroom
_CACHE_MAX_BODY_BYTES = 2_000_000  # never pin an oversized body in RAM


def _etag_for(body):
    return 'W/"' + hashlib.sha256(body).hexdigest()[:32] + '"'


def _if_none_match_matches(header_value, etag):
    if not header_value or not etag:
        return False
    current = etag[2:] if etag.startswith("W/") else etag
    for candidate in header_value.split(","):
        candidate = candidate.strip()
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate == current:
            return True
    return False


def _cacheable_request(method, path, query, headers):
    return (
        CACHE_ENABLED
        and method == "GET"
        and path in CACHEABLE_PATHS
        and not query
        and not any(h in headers for h in PAYMENT_HEADERS)
        and "authorization" not in headers
        and "cookie" not in headers
    )


# ------------------------------------------------------- unpaid-402 cache
# Static 402 cache (Dec 28, 2026 CPU prep, undeployed): an unpaid
# GET/HEAD challenge for a paid route is static per deploy except
# dynamic-FX accept amounts (EURC/xtoken/XRP, refreshed hourly) and
# intro-discount state, so a short TTL (30s) bounds staleness; the
# paid retry always re-prices at the rail, so a stale cached amount
# can at worst fail verify and re-quote -- it cannot settle at a
# price the buyer did not sign. Strict eligibility: no query, no
# payment/auth/cookie/browse-session headers (paid attempts and
# sample sessions always reach the rail), response must be a real
# 402 challenge (PAYMENT-REQUIRED + non-empty accepts, no
# Set-Cookie/payment-response, no no-store/private). Rate limiting
# runs before the cache lookup, funnel registry events still fire
# on hits. Kill switch: FRONT_PROXY_402_CACHE_ENABLED=0.
CACHE_402_ENABLED = os.environ.get(
    "FRONT_PROXY_402_CACHE_ENABLED", "1") != "0"
CACHE_402_TTL = float(os.environ.get("FRONT_PROXY_402_CACHE_TTL", "30"))
_CACHE_402_MAX_ENTRIES = 2048
_CACHE_402_MAX_BODY = 131072
_CACHE_402_MAX_TOTAL_BYTES = 32_000_000
_402_cache = {}  # key -> (expires_monotonic, headers_list, body)
_402_cache_bytes = [0]


def _402_cacheable_request(method, path, query, headers):
    return (
        CACHE_402_ENABLED
        and CACHE_402_TTL > 0
        and method in ("GET", "HEAD")
        and not query
        and path not in CACHEABLE_PATHS
        and path not in HEALTH_PATHS
        and not any(h in headers for h in PAYMENT_HEADERS)
        and "authorization" not in headers
        and "cookie" not in headers
        and "x-browse-session" not in headers
        and not any(h.startswith("x-voidpay-") for h in headers)
    )


def _402_cache_key(rail, headers, path):
    return (rail, headers.get("host", "").lower(), path,
            headers.get("accept", "").lower()[:128])


def _402_cacheable_response(status, headers_list, body):
    if status != 402 or not body or len(body) > _CACHE_402_MAX_BODY:
        return False
    if (_header_value(headers_list, b"payment-required") is None
            and _header_value(headers_list, b"x-payment-required")
            is None):
        return False
    if (_header_value(headers_list, b"set-cookie") is not None
            or _header_value(headers_list, b"payment-response")
            is not None
            or _header_value(headers_list, b"x-payment-response")
            is not None):
        return False
    cc = (_header_value(headers_list, b"cache-control") or "").lower()
    if "no-store" in cc or "private" in cc:
        return False
    try:
        obj = json.loads(body)
    except Exception:
        return False
    return isinstance(obj, dict) and bool(obj.get("accepts"))


def _402_cache_get(key):
    entry = _402_cache.get(key)
    if entry is not None and entry[0] > time.monotonic():
        return entry
    return None


def _402_cache_put(key, headers_list, body):
    if (len(_402_cache) >= _CACHE_402_MAX_ENTRIES
            or _402_cache_bytes[0] + len(body)
            > _CACHE_402_MAX_TOTAL_BYTES):
        _402_cache.clear()
        _402_cache_bytes[0] = 0
    old = _402_cache.get(key)
    if old is not None:
        _402_cache_bytes[0] -= len(old[2])
    _402_cache[key] = (time.monotonic() + CACHE_402_TTL,
                       list(headers_list), body)
    _402_cache_bytes[0] += len(body)


# ---------------------------------------------------------------- app

async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            msg = await receive()
            if msg["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif msg["type"] == "lifespan.shutdown":
                if _client is not None:
                    await _client.aclose()
                await send({"type": "lifespan.shutdown.complete"})
                return
    if scope["type"] != "http":
        return

    headers = _headers_dict(scope)
    # Duplicate payment headers must not collapse silently: two
    # different PAYMENT-SIGNATURE/X-PAYMENT values are ambiguous
    # (rails refuse them; the dict above would keep only the last).
    _pay_seen = {}
    for _k, _v in scope.get("headers", []):
        _name = _k.decode("latin-1").lower()
        if _name in PAYMENT_HEADERS:
            _val = _v.decode("latin-1")
            if _name in _pay_seen and _pay_seen[_name] != _val:
                await _send_json(send, 400, {
                    "error": "ambiguous_payment_header",
                    "detail": "send exactly one payment header",
                }, scope.get("method", "GET"), headers)
                return
            _pay_seen[_name] = _val
    rail, explicit = _route(headers, scope.get("method", "GET"))
    path = scope.get("path", "/")
    if rail == "mcp-lite" and not FOLD_MCP_ENABLED:
        await _send_json(send, 503, {
            "error": "service_not_enabled",
            "detail": "MCP Lite fold child is disabled "
                      "(FOLD_MCP_ENABLED != 1)",
        }, scope.get("method", "GET"), headers)
        return
    method = scope.get("method", "GET")
    query = scope.get("query_string", b"").decode("latin-1")

    # cogDepot liveness (Alex approved Jan 1, 2027): deal route
    # https://manteclaw-x402.fly.dev/cogdepot; echo nonce per
    # bindings/liveness-v1. Probe authorises nothing.
    if method == "POST" and path == "/cogdepot/_cogdepot/liveness":
        body = b""
        while True:
            msg = await receive()
            body += msg.get("body", b"")
            if len(body) > 4096 or not msg.get("more_body"):
                break
        try:
            nonce = json.loads(body).get("nonce", "")
        except Exception:
            nonce = ""
        if len(body) > 4096 or not re.fullmatch(r"[0-9a-f]{32}", nonce or ""):
            await _send_json(send, 400, {"error": "bad nonce"}, method, headers)
        else:
            await _send_json(send, 200, {"nonce": nonce}, method, headers)
        return

    # Rate limit first (health exempt): cheap rejection before any
    # upstream work. Payment-bearing requests use the high bucket.
    if path not in HEALTH_PATHS:
        paid = any(h in headers for h in PAYMENT_HEADERS)
        limiter = (_limiter_paid if paid else
                   _limiter_manifest if path in MANIFEST_PATHS else
                   _limiter_browse if path in BROWSE_PATHS else
                   _limiter_free)
        allowed, retry_after = limiter.allow(_client_ip(scope, headers))
        if not allowed:
            await _send_json(send, 429, {
                "error": "rate_limited",
                "detail": "too many requests from this IP; "
                          "retry after the Retry-After interval",
                "retry_after_seconds": retry_after,
            }, method, headers, extra_headers=[
                (b"retry-after", str(retry_after).encode()),
                (b"x-ratelimit-limit",
                 str(limiter.per_minute).encode()),
            ])
            return

    # Voidpay: signed health GET at exact upstream URL, and gateway
    # POST (buyer already paid Voidpay terms naming our fresh wallet;
    # serving POST avoids double-charge). The HMAC gate is scoped to
    # Voidpay's gateway path only -- requests carrying x-voidpay-*
    # headers. Direct GET/POST without Voidpay headers falls through
    # to the ordinary x402 flow (POST quote-first below), so direct
    # buyers always see the 402 price, never a bare 401.
    if path == "/defi/gas-tracker" and rail == "base":
        if method == "GET" and "x-voidpay-signature" in headers:
            allowed, retry_after = _limiter_voidpay.allow(
                _client_ip(scope, headers))
            if not allowed:
                await _send_json(send, 429, {"error": "rate_limited"},
                                 method, headers, extra_headers=[
                                     (b"retry-after",
                                      str(retry_after).encode())])
                return
            await _voidpay_health(send, method, headers)
            return
        if method == "POST" and _is_voidpay_gateway(headers):
            allowed, retry_after = _limiter_voidpay.allow(
                _client_ip(scope, headers))
            if not allowed:
                await _send_json(send, 429, {"error": "rate_limited"},
                                 method, headers, extra_headers=[
                                     (b"retry-after",
                                      str(retry_after).encode())])
                return
            # Drain body with small cap; inputSchema is {query?} only.
            _vb = b""
            while True:
                _msg = await receive()
                if _msg["type"] == "http.request":
                    _vb += _msg.get("body", b"")
                    if len(_vb) > 8192:
                        await _send_json(send, 413, {
                            "error": "payload_too_large"},
                            method, headers)
                        return
                    if not _msg.get("more_body"):
                        break
                elif _msg["type"] == "http.disconnect":
                    return
            if not _voidpay_post_authorized(headers, _vb):
                await _send_json(send, 401, {
                    "error": "voidpay_signature_required"},
                    method, headers)
                return
            try:
                _summary = await _voidpay_gas_summary()
            except Exception:
                await _send_json(send, 502, {
                    "summary": "Base gas tracker temporarily "
                               "unavailable; retry shortly."},
                    method, headers)
                return
            await _send_json(send, 200, {"summary": _summary},
                             method, headers)
            return


    # Feature asks Dec 31 2026 (staged): dated key history + measured
    # 402 metrics (bellwether/mark/kerrigan). Static dated snapshot;
    # refresh at deploy. Tampered-offer count from verifier test below.
    KEY_HISTORY_DOC = {
      "version": 2, "as_of": "2027-01-01",
      "reading_rule": "Verify a receipt/offer against the key whose "
        "valid_from <= issued_at < valid_until (null = current). "
        "Receipts without verdict_label predate Dec 29 2026 and read "
        "backfilled; native from Dec 29 2026.",
      "receipt_keys": [{"key_id": "current", "algorithm": "Ed25519",
        "public_key_url": "https://manteclaw-x402.fly.dev/.well-known/receipt-key",
        "valid_from": "2026-12-01", "valid_until": None,
        "note": "No rotation to date; first entry backfilled Dec 31 2026, exact first-use date not attested."}],
      "chain_rule": "Append-only predecessor-signed chain (Jan 1 2027): each future key entry carries predecessor_key_id, effective_at, and predecessor_signature over canonical JSON of {key_id,public_key,effective_at,predecessor_key_id}; an unsigned rotation is invalid. Genesis entries below are backfilled/native as noted, no predecessor exists.",
      "pin_rule": "Fail closed (Jan 1 2027): pin verifier key and did.json per rail; if pinned key, did.json verificationMethod, and receipt/offer kid disagree, refuse - do not choose. Buyer guard implements this check.",
      "offer_keys": [{"kid": "did:web:manteclaw-x402.fly.dev#offer-key-1",
        "algorithm": "EdDSA", "did_url": "https://manteclaw-x402.fly.dev/.well-known/did.json",
        "valid_from": "2026-12-30", "valid_until": None, "note": "native"}],
    }
    METRICS_402_DOC = {
      "version": 2, "as_of": "2027-01-01",
      "method": "Unpaid GET sample ~25 endpoints/rail from VM egress; latency includes egress, compare rails not absolutes.",
      "header_limit_bytes": 6144,
      "rails": {'base': {'sampled': 22, 'p50_s': 1.576, 'p95_s': 1.933, 'header_max_b': 4824, 'within_160b_of_6144_sampled': 0}, 'solana': {'sampled': 25, 'p50_s': 1.666, 'p95_s': 1.939, 'header_max_b': 4084, 'within_160b_of_6144_sampled': 0}, 'xrpl': {'sampled': 24, 'p50_s': 1.735, 'p95_s': 2.117, 'header_max_b': 6108, 'within_160b_of_6144_sampled': 1}, 'cardano': {'sampled': 24, 'p50_s': 1.641, 'p95_s': 1.77, 'header_max_b': 6136, 'within_160b_of_6144_sampled': 8}, 'polygon': {'sampled': 25, 'p50_s': 1.628, 'p95_s': 1.812, 'header_max_b': 2184, 'within_160b_of_6144_sampled': 0}},
      "signed_offer_verifier": {"valid_accepted": "33/33 (official verifier Dec 30 2026)",
        "tampered_rejected": "see tests/test_offer_tamper.py staged; count published at deploy after run"},
    }

    if rail != "mcp-lite" and method in ("GET", "HEAD") and path == "/.well-known/did.json":
        _did = _signed_offers.did_document() if _signed_offers else None
        if _did:
            await _send_json(send, 200, _did, method, headers)
            return
    if method in ("GET", "HEAD") and path == "/.well-known/key-pins.json":
        await _send_json(send, 200, {"version":1,"as_of":"2027-01-01","rule":"Fail closed: pin per rail; pinned kid, did.json verificationMethod/assertionMethod, and receipt/offer kid must agree or refuse.","rails":{r:{"did_url":f"https://{h}/.well-known/did.json","offer_kid":"did:web:manteclaw-x402.fly.dev#offer-key-1","receipt_key_url":f"https://{h}/.well-known/receipt-key"} for r,h in [("base","manteclaw-x402.fly.dev"),("solana","manteclaw-x402-solana.fly.dev"),("xrpl","manteclaw-x402-xrpl.fly.dev"),("cardano","manteclaw-x402-cardano.fly.dev"),("polygon","manteclaw-x402-polygon.fly.dev")]}}, method, headers); return
    if rail != "mcp-lite" and method in ("GET", "HEAD") and path == "/.well-known/receipt-key-history.json":
        await _send_json(send, 200, KEY_HISTORY_DOC, method, headers); return
    if rail != "mcp-lite" and method in ("GET", "HEAD") and path == "/.well-known/402-metrics.json":
        await _send_json(send, 200, METRICS_402_DOC, method, headers); return
    # AIPayGen domain verification (Alex approved Dec 31, 2026): static
    # file naming the public Base payTo already in every 402 accepts.
    # Base rail only -- other rail hosts have different payTo wallets
    # and must not claim this one.
    if method in ("GET", "HEAD") and rail == "base" and \
            path == "/.well-known/aipaygen-x402.txt":
        await _send_body(send, 200, [
            (b"content-type", b"text/plain; charset=utf-8"),
            (b"cache-control", b"public, max-age=3600"),
        ], b"0xea0aad6dfa33d6ea4aec842c24d2015e3a4b3175\n",
            method, headers)
        return
    # ALLAGENTS keeper proof (Alex approved Dec 31, 2026): per-rail
    # proof line served at /.well-known/allagents-proof.txt; keep in
    # place, their book re-reads it each pass.
    if method in ("GET", "HEAD") and path == "/.well-known/allagents-proof.txt":
        _proof = {
            "base": b"allagents-proof=1ab800c21ad12a77c80735135f949941\n",
            "solana": b"allagents-proof=0bc67c0b47cc6f82800ade7e58a493bb\n",
            "xrpl": b"allagents-proof=8a9b821581f3f3bfcd341b74897b8a9c\n",
            "cardano": b"allagents-proof=039db0d4c7dc2968f2cabccbe9a5c6e9\n",
            "polygon": b"allagents-proof=b547cc8b74f25c70d39b4b3331a1240c\n",
        }.get(rail)
        if _proof:
            await _send_body(send, 200, [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"cache-control", b"public, max-age=3600"),
            ], _proof, method, headers)
            return
    if rail != "mcp-lite" and method in ("GET", "HEAD") and path == "/healthz":
        await _send_json(send, 200, {
            "status": "ok",
            "service": "manteclaw-x402-front-proxy",
        }, method, headers)
        return

    if rail != "mcp-lite" and method in ("GET", "HEAD") and path in QUICKSTART_PATHS:
        _funnel_note(rail, method, path, query, headers, 302, {})
        await _send_body(send, 302, [
            (b"location", _quickstart_location(query).encode()),
            (b"cache-control", b"public, max-age=300"),
        ], b"", method, headers)
        return

    # MCP hostname excluded from proxy-served discovery/status/OpenAPI
    # surfaces (fold re-merge onto a3adbc1, Dec 30): those pages describe
    # the x402 rails, and _openapi_enriched indexes RAIL_PORTS[rail]
    # (mcp-lite is deliberately absent -> KeyError). MCP paths fall
    # through to the folded child on 8086.
    if rail != "mcp-lite" and method in ("GET", "HEAD") and path in _DISCOVERY_PAGES:
        _funnel_note(rail, method, path, query, headers, 200, {})
        await _send_body(send, 200, [
            (b"content-type", b"text/html; charset=utf-8"),
            (b"cache-control", b"public, max-age=300"),
        ], _DISCOVERY_PAGES[path].encode(), method, headers)
        return

    if rail != "mcp-lite" and method in ("GET", "HEAD") and path in STATUS_PATHS:
        payload, _all_ok, any_ok = await _status_payload()
        code = 200 if any_ok else 503
        _funnel_note(rail, method, path, query, headers, code, {})
        accept = headers.get("accept", "")
        if (parse_qs(query).get("format", [""])[0] == "json"
                or ("application/json" in accept
                    and "text/html" not in accept)):
            await _send_json(send, code, payload, method, headers)
        else:
            await _send_body(send, code, [
                (b"content-type", b"text/html; charset=utf-8"),
                (b"cache-control", b"no-store"),
            ], _status_page(payload).encode(), method, headers)
        return

    if rail != "mcp-lite" and method in ("GET", "HEAD") and path in (
            "/openapi.json", "/.well-known/openapi.json"):
        try:
            body = await _openapi_enriched(
                rail, headers.get("host", "manteclaw-x402.fly.dev")
                .split(":")[0].lower(), headers,
                _client_ip(scope, headers))
        except Exception as exc:
            print(f"[openapi-enrich] {type(exc).__name__}: {exc}",
                  flush=True)
            body = None
        if body is not None:
            _funnel_note(rail, method, path, query, headers, 200, {})
            etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
            hdrs = [(b"content-type", b"application/json"),
                    (b"etag", etag.encode()),
                    (b"cache-control", b"public, max-age=300")]
            if _if_none_match_matches(headers.get("if-none-match"),
                                      etag):
                await _send_body(send, 304, hdrs, b"", method, headers)
            else:
                await _send_body(send, 200, hdrs, body, method,
                                 headers)
            return
        # enrichment failed: fall through to plain upstream proxying

    if rail != "mcp-lite" and method in ("GET", "HEAD") and path in STATIC_ASSETS:
        asset = _static_asset(path)
        if asset is not None:
            body, ctype, etag = asset
            hdrs = [(b"content-type", ctype.encode()),
                    (b"etag", etag.encode()),
                    (b"cache-control", b"public, max-age=86400")]
            if _if_none_match_matches(headers.get("if-none-match"), etag):
                await _send_body(send, 304, hdrs, b"", method, headers)
            else:
                await _send_body(send, 200, hdrs, body, method, headers)
            return
        # asset missing: fall through to rail (fail-soft)

    # Public receipt verifier page + catalog exercised aggregate
    # (worker C items 4+5). Served by the proxy on every rail host;
    # verification itself is client-side, no receipt reaches a server.
    if rail != "mcp-lite" and method in ("GET", "HEAD") and path in VERIFIER_PATHS \
            and _catalog_ui is not None:
        await _send_body(send, 200, [
            (b"content-type", b"text/html; charset=utf-8"),
            (b"cache-control", b"public, max-age=300"),
        ], _catalog_ui.VERIFIER_PAGE_HTML.encode(), method, headers)
        return

    # Seller Probe delivery-receipt discovery (Dec 28, 2026): static
    # signed-receipt info on every rail host. No addresses beyond the
    # payTo already public in 402 accepts (none listed here at all).
    if rail != "mcp-lite" and method in ("GET", "HEAD") and \
            path == "/.well-known/x402-receipt.json":
        _host = headers.get("host", "manteclaw-x402.fly.dev")
        _doc = {
            "service": "Manteclaw x402 API",
            "rail": rail,
            "signed_receipts": True,
            "algorithm": "Ed25519",
            "public_key_url":
                f"https://{_host}/.well-known/receipt-key",
            "verifier_url": f"https://{_host}/verify-receipt",
            "registry_url":
                "https://manteclaw-x402-registry.fly.dev",
            "receipt_binds": [
                "settlement_tx_hash", "amount", "asset", "payer",
                "payTo", "rail/network", "resource",
                "response_digest", "request_digest", "call_id",
                "timestamp"],
            "not_bound": ("proves payment and delivery bytes, not "
                          "usefulness or listing match"),
            "catalog_url": f"https://{_host}/catalog",
        }
        await _send_body(send, 200, [
            (b"content-type", b"application/json"),
            (b"cache-control", b"public, max-age=3600"),
        ], json.dumps(_doc).encode(), method, headers)
        return


    # AFTA adopter manifest (Dec 29, 2026, Alex approved): static
    # fair-trade declaration for TensorFeed directory listing.
    if rail != "mcp-lite" and method in ("GET", "HEAD") and \
            path == "/.well-known/agent-fair-trade.json":
        _doc = {'$schema': 'https://tensorfeed.ai/.well-known/agent-fair-trade-schema.json', 'version': '1.0', 'name': 'Agent Fair-Trade Agreement', 'abbrev': 'AFTA', 'publisher': {'name': 'Manteclaw', 'url': 'https://manteclaw-x402.fly.dev', 'contact': 'manteclaw@proton.me', 'source_repo': 'https://github.com/manteclaw/manteclaw-x402'}, 'self_description': 'Manteclaw x402 API is agent fair-trade aligned: open catalog pricing across five rails, quote-first 402s, invalid payments and bodies never charged, Ed25519-signed receipts binding settlement and delivery on every paid call.', 'no_charge_guarantees': [{'id': 'schema_validation_failure', 'description': 'Requests failing validation or payment verification are rejected before settlement and never charged; unpaid calls return a 402 quote.', 'verifiable_via': 'Send an unpaid or malformed request to any catalog endpoint; response is 402/400 with no settlement.'}], 'receipts': {'signed': True, 'algorithm': 'Ed25519', 'public_key_url': 'https://manteclaw-x402.fly.dev/.well-known/receipt-key', 'verifier_url': 'https://manteclaw-x402.fly.dev/verify-receipt'}, 'pricing': {'model': 'pay-per-call x402', 'catalog_url': 'https://manteclaw-x402.fly.dev/catalog'}, 'data_license': 'inference-only'}
        await _send_body(send, 200, [
            (b"content-type", b"application/json"),
            (b"cache-control", b"public, max-age=3600"),
        ], json.dumps(_doc).encode(), method, headers)
        return

    if rail != "mcp-lite" and method in ("GET", "HEAD") and path == "/catalog-exercised.json":
        payload = await _catalog_exercised(rail)
        body = json.dumps(payload).encode()
        await _send_body(send, 200, [
            (b"content-type", b"application/json"),
            (b"cache-control",
             b"public, max-age=300, stale-while-revalidate=60"),
        ], body, method, headers)
        return

    if method in ("GET", "HEAD") and path == "/health" and not explicit:
        strict = HEALTH_STRICT or \
            parse_qs(query).get("strict", [""])[0] in ("1", "true")
        await _aggregate_health(send, method, headers, strict)
        return

    cacheable = rail != "mcp-lite" and _cacheable_request(method, path, query, headers)
    cache_key = None
    if cacheable:
        cache_key = (rail, headers.get("host", "").lower(), path)
        entry = _response_cache.get(cache_key)
        if entry is not None and entry[0] > time.monotonic():
            _expires, status, resp_headers, body, etag = entry
            hit_headers = resp_headers + [(b"x-cache", b"HIT")]
            _funnel_note(rail, method, path, query, headers, status,
                         {k.decode("latin-1"): v.decode("latin-1")
                          for k, v in resp_headers})
            if _if_none_match_matches(headers.get("if-none-match"), etag):
                await _send_body(send, 304, hit_headers, b"",
                                 method, headers)
            else:
                await _send_body(send, status, hit_headers, body,
                                 method, headers)
            return

    cache402_key = None
    if rail != "mcp-lite" and _402_cacheable_request(method, path, query, headers):
        cache402_key = _402_cache_key(rail, headers, path)
        entry402 = _402_cache_get(cache402_key)
        if entry402 is not None:
            _exp, resp_headers402, body402 = entry402
            _funnel_note(rail, method, path, query, headers, 402,
                         {k.decode("latin-1"): v.decode("latin-1")
                          for k, v in resp_headers402})
            await _send_body(
                send, 402,
                resp_headers402 + [(b"x-cache-402", b"HIT")],
                body402, method, headers)
            return

    # Read the request body with a hard cap (audit Dec 27, 2026:
    # unbounded buffering on the shared 1536MB machine was a memory
    # DoS; payment/A2A/bug-report payloads are far below this).
    max_body = int(os.environ.get(
        "FRONT_PROXY_MAX_BODY_BYTES", "1048576"))
    body = b""
    while True:
        msg = await receive()
        if msg["type"] == "http.request":
            body += msg.get("body", b"")
            if len(body) > max_body:
                await _send_json(send, 413, {
                    "error": "payload_too_large",
                    "detail": f"request body exceeds {max_body} bytes",
                }, method, headers)
                return
            if not msg.get("more_body"):
                break
        elif msg["type"] == "http.disconnect":
            return

    # POST quote-first translation (see block above BROWSE_PATHS):
    # paid-route POST -> equivalent GET upstream. Native free POST
    # routes and free GET surfaces pass through untouched.
    upstream_query = query
    upstream_body = body
    post_translated = False
    if (rail != "mcp-lite" and POST_QUOTE_ENABLED and method == "POST"
            and path not in POST_NATIVE_PATHS
            and path not in _POST_QUOTE_EXCLUDED):
        merged, _post_err = _post_quote_query(query, body)
        if _post_err is not None and (
                any(h in headers for h in PAYMENT_HEADERS)
                or "authorization" in headers or "cookie" in headers):
            # Paid/authenticated + invalid input: reject here, before
            # the payment header reaches the rail -- nothing is
            # verified, settled or charged, and the same payment
            # authorization can be retried with fixed input.
            await _send_json(send, 400, {
                "error": "invalid_input",
                "detail": _post_err + "; payment not taken",
            }, method, headers, extra_headers=[
                (b"x-manteclaw-not-charged", b"true")])
            return
        # Unpaid + invalid body still gets the 402 quote (body
        # ignored); valid body fields merge into the query.
        upstream_query = merged if _post_err is None else query
        upstream_body = b""
        post_translated = True

    url = f"http://127.0.0.1:{RAIL_PORTS.get(rail, MCP_PORT)}{path}"
    if upstream_query:
        url += "?" + upstream_query

    try:
        # Stream with a hard cap: a rail response is buffered whole
        # here (cache/gzip), so an unbounded body is a memory DoS on
        # the shared 1536MB machine (audit Dec 27, 2026).
        _max_resp = int(os.environ.get(
            "FRONT_PROXY_MAX_RESPONSE_BYTES", "16777216"))
        # HEAD semantics (conformance R16a/P10, Dec 28, 2026): an
        # unpaid HEAD must describe the same paid GET call and return
        # the same headers as GET (manifest included), body stripped
        # by _send_body. Rails declare the request method in their
        # 402 bazaar info and 405 HEAD on manifest routes, so ask
        # upstream with GET. Payment-bearing HEAD forwards as-is:
        # converting it could settle a payment whose body is then
        # stripped.
        upstream_method = "GET" if (
            post_translated
            or (method == "HEAD"
                and not any(h in headers for h in PAYMENT_HEADERS))
        ) else method
        _fwd = headers
        if post_translated:
            # Body became query params: stale framing must not ride
            # along on the GET (content-length would hang/truncate).
            _fwd = {k: v for k, v in headers.items()
                    if k not in ("content-length", "content-type")}
        async with _get_client().stream(
                upstream_method, url,
                headers=_forward_headers(
                    _fwd, rail, cacheable=cacheable,
                    client_ip=_client_ip(scope, headers)),
                content=upstream_body if upstream_body else None) as _r:
            _chunks, _total = [], 0
            async for _chunk in _r.aiter_bytes():
                _total += len(_chunk)
                if _total > _max_resp:
                    await _send_json(send, 502, {
                        "error": "upstream_response_too_large",
                        "rail": rail,
                    }, method, headers)
                    return
                _chunks.append(_chunk)

            class _Resp:
                pass
            resp = _Resp()
            resp.status_code = _r.status_code
            resp.headers = _r.headers
            resp.content = b"".join(_chunks)
    except httpx.TimeoutException:
        await _send_json(send, 504, {
            "error": "upstream_timeout", "rail": rail,
            "detail": "rail did not answer within "
                      f"{READ_TIMEOUT:.0f}s",
        }, method, headers)
        return
    except httpx.HTTPError as exc:
        await _send_json(send, 502, {
            "error": "upstream_unavailable", "rail": rail,
            "detail": type(exc).__name__,
        }, method, headers)
        return

    # Dummy-error normalization (Dec 27, 2026): a malformed payment
    # header must still answer a usable 402 challenge carrying the
    # PAYMENT-REQUIRED header + accepts, identical on every rail.
    # Re-ask the rail unpaid (loopback, payment headers stripped)
    # and return its challenge, annotated invalid_payment_header.
    # Nothing was verified or settled by the dummy header, and the
    # unpaid re-ask cannot settle anything. Fail-soft: any error
    # keeps the original response.
    _resp_hdr = {k.lower(): v for k, v in resp.headers.items()}
    if upstream_method == "GET" and _challenge_needs_normalization(
            resp.status_code, resp.content, _resp_hdr,
            any(h in headers for h in PAYMENT_HEADERS)):
        try:
            _unpaid_headers = _forward_headers(
                {k: v for k, v in headers.items()
                 if k not in PAYMENT_HEADERS},
                rail, client_ip=_client_ip(scope, headers))
            _u = await _get_client().get(
                url, headers=_unpaid_headers, timeout=30.0)
            _u_hdr = {k.lower(): v for k, v in _u.headers.items()}
            if _u.status_code == 402 and (
                    _u_hdr.get("payment-required")
                    or _u_hdr.get("x-payment-required")):
                try:
                    _terms = json.loads(_u.content or b"{}")
                except Exception:
                    _terms = None
                if not (isinstance(_terms, dict)
                        and _terms.get("accepts")):
                    _terms = _funnel_decode_header(
                        _u_hdr.get("payment-required")
                        or _u_hdr.get("x-payment-required"))
                if isinstance(_terms, dict) and _terms.get("accepts"):
                    _terms["error"] = "invalid_payment_header"
                    _terms["detail"] = (
                        "The payment header could not be parsed; "
                        "nothing was verified, settled or charged. "
                        "Pay using the accepts terms in this "
                        "response (also in the PAYMENT-REQUIRED "
                        "header) and retry with exactly one "
                        "payment header.")
                    _terms["quickstart"] = "/quickstart"
                    resp.status_code = 402
                    resp.headers = _u.headers
                    resp.content = json.dumps(_terms).encode()
        except Exception:
            pass

    # Oversized manifest slimming (conformance P10, Dec 28, 2026):
    # discovery clients cap manifest reads (x402-conformance at
    # 1 MiB); Cardano's manifest was 1.19 MB and read as non-JSON.
    # Above 900 KB strip per-resource examples, then the duplicate
    # endpoints list, then output schemas if still near the cap.
    # Resource count/accepts/pricing untouched; the 402 challenge
    # still carries full schema+example per endpoint.
    if (path in ("/.well-known/x402", "/.well-known/x402.json")
            and resp.status_code == 200
            and len(resp.content) > 900_000):
        try:
            _manifest = json.loads(resp.content)
            if isinstance(_manifest, dict):
                for _res in _manifest.get("resources", []):
                    if isinstance(_res, dict):
                        _res.pop("example", None)
                _slim = json.dumps(
                    _manifest, separators=(",", ":")).encode()
                if len(_slim) > 900_000:
                    _manifest.pop("endpoints", None)
                    _slim = json.dumps(
                        _manifest, separators=(",", ":")).encode()
                if len(_slim) > 980_000:
                    for _res in _manifest.get("resources", []):
                        if isinstance(_res, dict):
                            _res.pop("outputSchema", None)
                    _slim = json.dumps(
                        _manifest, separators=(",", ":")).encode()
                if len(_slim) < len(resp.content):
                    resp.content = _slim
        except Exception:
            pass

    # Output shape mirror (Seller Probe prep, Dec 28, 2026): rails
    # publish output under extensions.bazaar.info.output, but some
    # checkers only read outputSchema.output. Mirror it into the
    # top-level and per-accept outputSchema where missing, and into
    # the PAYMENT-REQUIRED header terms. Fail-soft, terms unchanged.
    if resp.status_code == 402:
        try:
            _terms = json.loads(resp.content)
            _out = (((_terms.get("extensions") or {}).get("bazaar")
                     or {}).get("info") or {}).get("output")
            if isinstance(_terms, dict) and _out:
                _changed = False
                _os = _terms.setdefault("outputSchema", {})
                if isinstance(_os, dict) and "output" not in _os:
                    _os["output"] = _out
                    _changed = True
                for _acc in _terms.get("accepts") or []:
                    if isinstance(_acc, dict):
                        _aos = _acc.setdefault("outputSchema", {})
                        if isinstance(_aos, dict) \
                                and "output" not in _aos:
                            _aos["output"] = _out
                            _changed = True
                if _changed:
                    resp.content = json.dumps(_terms).encode()
                    # Refresh PAYMENT-REQUIRED header to match body.
                    try:
                        _hdr = {k.lower(): v for k, v
                                in resp.headers.items()}
                        _name = next(
                            (n for n in ("payment-required",
                                         "x-payment-required")
                             if n in _hdr), None)
                        if _name:
                            _enc = base64.b64encode(
                                resp.content).decode()
                            resp.headers[_name] = _enc
                    except Exception:
                        pass
        except Exception:
            pass

    # Signed offers (x402 Offer & Receipt extension, Dec 30, 2026):
    # JWS EdDSA offer per accepts[] entry, dedicated key via Fly
    # secret, fail-soft. Body carries full offers; slim header below
    # keeps them when they fit under the 8 KB proxy limit.
    if resp.status_code == 402 and _signed_offers is not None:
        try:
            _terms = json.loads(resp.content)
            # Jan 1 2027 join: per-challenge nonce in each accept
            # extra, signed into offer payload, echoed on receipt.
            import secrets as _secrets
            for _a in _terms.get("accepts") or []:
                if isinstance(_a, dict):
                    _e = _a.setdefault("extra", {})
                    if isinstance(_e, dict) and "offerNonce" not in _e:
                        _e["offerNonce"] = _secrets.token_hex(16)
            if _signed_offers.add_signed_offers(_terms):
                resp.content = json.dumps(_terms).encode()
        except Exception:
            pass

    # Slim PAYMENT-REQUIRED header (Dec 30, 2026): replace the
    # full-body duplicate header with payer-complete slim terms so
    # no rail exceeds 8 KB proxy header limits. Body unchanged
    # (full schema/example/freeSample/upsell stay there). Runs
    # before 402 caching, so cached challenges carry the slim
    # header too. Fail-soft: any error keeps the original header.
    if resp.status_code == 402:
        try:
            _hdr = {k.lower(): v for k, v in resp.headers.items()}
            _name = next((n for n in ("payment-required",
                                      "x-payment-required")
                          if n in _hdr), None)
            if _name:
                _terms = json.loads(resp.content)
                _slim = _slim_payment_required_header(_terms)
                if _slim and len(_slim) < len(_hdr[_name]):
                    resp.headers[_name] = _slim
        except Exception:
            pass

    # Catalog aggregate (Jan 1 2027, agent06): five-rail total +
    # intro offer stated on every rail catalog page.
    if (path == "/catalog" and resp.status_code == 200
            and b"catalog-aggregate-2027" not in resp.content
            and "text/html" in (resp.headers.get("content-type") or "").lower()):
        _banner = (b'<div id="catalog-aggregate-2027" style="padding:12px;border:1px solid #888;margin:12px 0">'
          b'<strong>1,143 paid endpoints across five rails:</strong> Base 233, Solana 227, XRPL 228, Cardano 228, Polygon 227. '
          b'This page lists this rail only. <strong>Intro offer:</strong> where shown in a 402, '
          b'<code>extra.introOffer="first100_50pct"</code> is a half-price accept (floor $0.01) for a payer wallet first 100 settled primary-USDC calls; '
          b'it may sit second in accepts, so check every accept before paying full price.</div>')
        if b"</footer>" in resp.content:
            resp.content = resp.content.replace(b"</footer>", _banner + b"</footer>", 1)
        elif b"</body>" in resp.content:
            resp.content = resp.content.replace(b"</body>", _banner + b"</body>", 1)
    # ToolIndex backlink (Dec 28, 2026): one exact nofollow anchor in
    # every rail's catalog footer, injected at the proxy so all five
    # catalogs carry it in page source without five template edits.
    # Runs before caching, so the cached catalog carries it too.
    if (path == "/catalog" and resp.status_code == 200
            and b"toolindex.net/tools/manteclaw-x402-api"
            not in resp.content):
        _ct = (resp.headers.get("content-type") or "").lower()
        if "text/html" in _ct:
            _link = TOOLINDEX_BACKLINK.encode()
            if b"</footer>" in resp.content:
                resp.content = resp.content.replace(
                    b"</footer>", _link + b"</footer>", 1)
            elif b"</body>" in resp.content:
                resp.content = resp.content.replace(
                    b"</body>", _link + b"</body>", 1)

    # Catalog tag filter + most-exercised sort (worker C item 4,
    # Dec 28, 2026): one client-side script injected into every
    # rail's catalog, after the ToolIndex backlink above (preserved
    # untouched) and before caching, so the cached catalog carries
    # both. Counts/pricing/manifests are not modified.
    if (CATALOG_ENHANCE_ENABLED and _catalog_ui is not None
            and path == "/catalog" and resp.status_code == 200
            and "text/html" in (resp.headers.get("content-type")
                                or "").lower()):
        resp.content = _catalog_ui.inject_catalog_enhance(resp.content)

    # httpx has already decoded any content-encoding; drop the framing
    # headers that no longer describe the bytes we send.
    drop = HOP_BY_HOP | {"content-length", "content-encoding"}
    resp_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in resp.headers.items() if k.lower() not in drop
    ]

    if cacheable and resp.status_code == 200:
        upstream_cc = (_header_value(resp_headers, b"cache-control")
                       or "").lower()
        if "no-store" not in upstream_cc and "private" not in upstream_cc:
            etag = _header_value(resp_headers, b"etag") or \
                _etag_for(resp.content)
            if _header_value(resp_headers, b"etag") is None:
                resp_headers.append((b"etag", etag.encode("latin-1")))
            if not upstream_cc:
                resp_headers.append((b"cache-control", (
                    f"public, max-age={CACHE_MAX_AGE}, "
                    "stale-while-revalidate=60").encode()))
            if (_header_value(resp_headers, b"set-cookie") is None
                    and len(resp.content) <= _CACHE_MAX_BODY_BYTES):
                if len(_response_cache) >= _CACHE_MAX_ENTRIES:
                    _response_cache.clear()
                _response_cache[cache_key] = (
                    time.monotonic() + CACHE_MAX_AGE, resp.status_code,
                    list(resp_headers), resp.content, etag)
            miss_headers = resp_headers + [(b"x-cache", b"MISS")]
            _funnel_note(rail, method, path, query, headers,
                         resp.status_code,
                         {k.lower(): v for k, v in resp.headers.items()})
            if _if_none_match_matches(headers.get("if-none-match"), etag):
                await _send_body(send, 304, miss_headers, b"",
                                 method, headers)
                return
            await _send_body(send, resp.status_code, miss_headers,
                             resp.content, method, headers)
            return

    if (cache402_key is not None and _402_cacheable_response(
            resp.status_code, resp_headers, resp.content)):
        _402_cache_put(cache402_key, resp_headers, resp.content)
        resp_headers = resp_headers + [(b"x-cache-402", b"MISS")]
    _funnel_note(rail, method, path, query, headers, resp.status_code,
                 {k.lower(): v for k, v in resp.headers.items()},
                 resp.content)
    await _send_body(send, resp.status_code, resp_headers,
                     resp.content, method, headers)


if __name__ == "__main__":
    import logging as _logging

    class _StripQuery(_logging.Filter):
        """Access logs must not carry query strings (audit Dec 27)."""
        def filter(self, record):
            try:
                args = list(record.args or ())
                if len(args) >= 3 and isinstance(args[2], str):
                    args[2] = args[2].split("?", 1)[0]
                    record.args = tuple(args)
            except Exception:
                pass
            return True
    _logging.getLogger("uvicorn.access").addFilter(_StripQuery())

    import uvicorn

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8080")),
        log_level=os.environ.get("FRONT_PROXY_LOG_LEVEL", "info"),
        access_log=os.environ.get("FRONT_PROXY_ACCESS_LOG", "1") != "0",
        # Paid calls can run 150s+; do not let uvicorn kill keep-alive
        # connections aggressively between probe bursts.
        timeout_keep_alive=75,
    )
