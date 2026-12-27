"""
Manteclaw x402 service — XRPL settlement variant.

Same data-service catalog family as the Base (server-v5.py) and Solana
(server-solana.py) services, settled in XRP (and optionally RLUSD) on the
XRP Ledger via the t54 hosted facilitator and the x402-xrpl SDK.

Config is env-driven (see .env.example):
  XRPL_NETWORK          xrpl:1 (testnet, default) | xrpl:0 (mainnet)
  XRPL_FACILITATOR_URL  default: t54 hosted facilitator for the network
  XRPL_PAY_TO           merchant classic address (default: wallet.json)
  XRPL_RPC_URL          JSON-RPC endpoint for the fresh /xrpl/* handlers
  XRPL_INCLUDE_RLUSD    1 = add an RLUSD accepts option on every route
                        (mainnet only; needs the payTo trust line first)
  XRPL_INCLUDE_USDC     1 = add a Circle USDC accepts option on every route
                        (mainnet only; needs the payTo trust line first)
  PORT                  listen port (Fly sets it; default 8080)

The DexScreener handlers below are ported verbatim from server-v5.py
(they were the self-contained subset: httpx + DexScreener only). Paths
use query parameters instead of path parameters because the x402-xrpl
require_payment middleware matches exact URL paths only.
"""
import json
import os

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from Crypto.Hash import keccak as _keccak

from x402_xrpl.server import require_payment, RequireX402PaymentOption

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

NETWORK = os.environ.get("XRPL_NETWORK", "xrpl:1")
IS_MAINNET = NETWORK == "xrpl:0"
FACILITATOR_URL = os.environ.get(
    "XRPL_FACILITATOR_URL",
    "https://xrpl-facilitator-mainnet.t54.ai" if IS_MAINNET
    else "https://xrpl-facilitator-testnet.t54.ai",
)
RPC_URL = os.environ.get(
    "XRPL_RPC_URL",
    "https://xrplcluster.com/" if IS_MAINNET
    else "https://s.altnet.rippletest.net:51234/",
)
INCLUDE_RLUSD = os.environ.get("XRPL_INCLUDE_RLUSD", "0") == "1"
INCLUDE_USDC = os.environ.get("XRPL_INCLUDE_USDC", "0") == "1"
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "https://manteclaw-x402-xrpl.fly.dev")

RLUSD_HEX = "524C555344000000000000000000000000000000"
RLUSD_ISSUER = "rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De"  # official RLUSD issuer, mainnet

USDC_HEX = "5553444300000000000000000000000000000000"
USDC_ISSUER = "rGm7WCVp9gb4jZHWTEtGUr4dd74z2XuWhE"  # Circle native USDC issuer, mainnet
# USDC amounts reuse each route's "rlusd" registry field: that field is the
# route's USD price, and USDC is a $1 stablecoin exactly like RLUSD.

DEXSCREENER = "https://api.dexscreener.com"
LLAMA = "https://api.llama.fi"


def _default_pay_to() -> str:
    env = os.environ.get("XRPL_PAY_TO")
    if env:
        return env
    try:
        with open(os.path.join(BASE_DIR, "wallet.json")) as f:
            return json.load(f)["address"]  # address only; the seed is never read by the server
    except Exception:
        return ""


PAY_TO = _default_pay_to()

# Explicit proxy + trust_env=False: this VM's NO_PROXY env contains
# bracketed IPv6 entries that crash httpx's env parsing, and all VM
# egress must go through the proxy. On Fly there are no proxy env vars,
# so _proxy is None and the client connects directly.
_proxy = (os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
          or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy"))
# verify: this VM's egress proxy MITMs TLS with a CA in SSL_CERT_FILE;
# httpx with trust_env=False would ignore it and fail verification.
# On Fly the env var is unset and httpx's default bundle applies.
_verify = os.environ.get("SSL_CERT_FILE") or True
http_client = httpx.AsyncClient(timeout=20.0, proxy=_proxy, trust_env=False, verify=_verify,
                                headers={"User-Agent": "manteclaw-x402-xrpl/1.0"})


# ===== shared endpoint registry =====

REGISTRY = []  # {path, name, description, drops, rlusd, handler}


def endpoint(path, name, description, drops, rlusd):
    def deco(fn):
        REGISTRY.append({"path": path, "name": name, "description": description,
                         "drops": drops, "rlusd": rlusd, "handler": fn})
        return fn
    return deco


# ===== shared helpers =====


# ===== upstream hardening (audit Dec 27, 2026) =====
# Capped, redirect-checked upstream JSON fetches; sanitized error
# text (no URLs with keys/query, no long hex secrets); trusted
# client-IP resolution; TTL cache for heavy global payloads.
_UPSTREAM_MAX_BYTES = 16 * 1024 * 1024
_HEAVY_CACHE = {}
_HEAVY_LOCK = None


def _safe_url(url):
    """Origin only (scheme://host[:port]) — safe to echo in errors."""
    from urllib.parse import urlsplit
    try:
        p = urlsplit(str(url))
        if p.scheme and p.hostname:
            port = f":{p.port}" if p.port else ""
            return f"{p.scheme}://{p.hostname}{port}"
    except Exception:
        pass
    return "upstream"


def _safe_err(exc, limit=200):
    """Exception text safe to return to callers: URLs reduced to
    origin, credential-looking assignments and long hex redacted."""
    import re as _re
    text = str(exc)
    text = _re.sub(r"https?://[^\s'\")\]]+",
                   lambda m: _safe_url(m.group(0)), text)
    text = _re.sub(
        r"(?i)(api[_-]?key|token|secret|password|authorization)"
        r"[=: ]+[^\s,;]+", r"\1=<redacted>", text)
    text = _re.sub(r"\b[0-9a-fA-F]{40,}\b", "<redacted>", text)
    return text[:limit]


def _sanitize_upstream_url(url, allow_private=False):
    """Validate + path-quote an upstream URL built by interpolating
    caller input into a fixed-host template. Percent-encodes each
    path segment (so ../, ?, #, %2F in a value cannot traverse or
    inject query), drops fragment/credentials, rejects local hosts.
    Returns the URL or None."""
    import ipaddress as _ipa
    from urllib.parse import quote, unquote, urlsplit, urlunsplit
    try:
        p = urlsplit(str(url))
        host = (p.hostname or "").lower()
        _ = p.port  # raises on a malformed port
    except Exception:
        return None
    if p.scheme not in ("http", "https") or not host:
        return None
    if p.username or p.password:
        return None
    if not allow_private:
        if host == "localhost" or host.endswith(
                (".localhost", ".local", ".internal")):
            return None
        try:
            if not _ipa.ip_address(host).is_global:
                return None
        except ValueError:
            pass
    segs = []
    for seg in p.path.split("/"):
        raw = unquote(seg)
        if raw in (".", ".."):
            # quote() never encodes "." (unreserved): hard-code
            segs.append("%2E" if raw == "." else "%2E%2E")
        else:
            segs.append(quote(raw, safe="-._~:@!$&'()*+,;="))
    return urlunsplit((p.scheme, p.netloc, "/".join(segs), p.query, ""))


async def _capped_json_request(method, url, params=None, json_body=None,
                               headers=None, allow_private=False):
    """One upstream JSON request: 16MiB body cap, redirects followed
    manually for GET only (max 3, each target re-validated, so an
    upstream cannot bounce us to loopback/private). Returns
    (status, data, error); error is None on HTTP 200 + valid JSON."""
    import json as _json
    from urllib.parse import urljoin
    current = _sanitize_upstream_url(url, allow_private=allow_private)
    if current is None:
        return 502, None, "upstream URL rejected"
    for hop in range(4):
        try:
            async with http_client.stream(
                    method, current,
                    params=params if hop == 0 else None,
                    json=json_body if method != "GET" else None,
                    headers=headers, follow_redirects=False) as r:
                if method == "GET" and r.status_code in (
                        301, 302, 303, 307, 308):
                    loc = r.headers.get("location")
                    if loc:
                        nxt = _sanitize_upstream_url(
                            urljoin(current, loc),
                            allow_private=allow_private)
                        if nxt is None:
                            return 502, None, "upstream redirect rejected"
                        current = nxt
                        continue
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > _UPSTREAM_MAX_BYTES:
                        return 502, None, "upstream response too large"
                if r.status_code != 200:
                    return (r.status_code, None,
                            f"upstream HTTP {r.status_code}")
                try:
                    return 200, _json.loads(body), None
                except Exception:
                    return 502, None, "upstream returned non-JSON"
        except Exception as exc:
            return 502, None, _safe_err(exc)
    return 502, None, "upstream redirect loop"


def _sync_get_json_capped(url, params=None, timeout=10.0):
    """Blocking twin of _capped_json_request for import-time FX
    seeds: 2MiB cap, manual validated redirects. Data or None."""
    import json as _json
    from urllib.parse import urljoin
    current = _sanitize_upstream_url(url)
    if current is None:
        return None
    for hop in range(4):
        try:
            with httpx.stream(
                    "GET", current,
                    params=params if hop == 0 else None,
                    timeout=timeout, follow_redirects=False) as r:
                if r.status_code in (301, 302, 303, 307, 308):
                    loc = r.headers.get("location")
                    nxt = (_sanitize_upstream_url(urljoin(current, loc))
                           if loc else None)
                    if nxt is None:
                        return None
                    current = nxt
                    continue
                if r.status_code != 200:
                    return None
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > 2 * 1024 * 1024:
                        return None
                return _json.loads(body)
        except Exception:
            return None
    return None


async def _heavy_cached(url, params, fetch):
    """300s TTL + single-flight for heavy global payloads
    (DeFiLlama /protocols, yields /pools, ...): one upstream fetch
    serves every caller instead of a multi-MB scan per paid call."""
    from urllib.parse import urlsplit
    if params or not urlsplit(str(url)).path.endswith(
            ("/protocols", "/pools", "/v2/chains", "/stablecoins")):
        return await fetch()
    global _HEAVY_LOCK
    import asyncio as _asyncio
    import time as _time
    if _HEAVY_LOCK is None:
        _HEAVY_LOCK = _asyncio.Lock()
    async with _HEAVY_LOCK:
        hit = _HEAVY_CACHE.get(url)
        if hit and _time.time() - hit[0] < 300:
            return hit[1]
        data = await fetch()
        if not (isinstance(data, dict) and "error" in data):
            if len(_HEAVY_CACHE) > 32:
                _HEAVY_CACHE.clear()
            _HEAVY_CACHE[url] = (_time.time(), data)
        return data


def _trusted_client_ip(request):
    """Client IP without trusting client-supplied forwarding headers.
    Loopback peer = consolidated front proxy, which overwrites
    X-Forwarded-For with the Fly-Client-IP it validated; direct on
    Fly, Fly-Client-IP is set by Fly's edge; otherwise socket peer."""
    import ipaddress as _ipa
    import os as _os
    peer = (request.client.host
            if getattr(request, "client", None) else "unknown")

    def _valid(v):
        try:
            return str(_ipa.ip_address((v or "").strip()))
        except Exception:
            return None
    try:
        loopback = _ipa.ip_address(peer).is_loopback
    except Exception:
        loopback = False
    if loopback:
        return _valid((request.headers.get("x-forwarded-for") or "")
                      .split(",")[0]) or peer
    if _os.environ.get("FLY_APP_NAME"):
        return _valid(request.headers.get("fly-client-ip")) or peer
    return peer


async def _get_json(url, params=None):
    """GET a public JSON API. Returns the parsed body, or an error dict."""
    async def _fetch():
        _status, data, err = await _capped_json_request(
            "GET", url, params=params)
        if err:
            return {"error": err, "url": _safe_url(url)}
        return data
    return await _heavy_cached(url, params, _fetch)

# ===== Stablecoin price sanity guard (Dec 24, 2026) =====
# Mirrors server-v5.py: these handlers price BASE tokens, so a known
# Base stablecoin contract priced outside its sanity band is
# upstream / wrong-pair data (the Dec 24, 2026 NVDAc/USDC ~$140.89
# bug family), never a price to serve. Insane pairs are dropped in
# favour of sane ones; if none remain, an honest
# stablecoin_price_sanity error is returned. _trim_pair nulls +
# flags an out-of-band base-stablecoin price in pair listings.
# USD stables $0.90-$1.10; EURC (EUR/USD) $0.90-$1.30.
_STABLE_USD_BAND = (0.90, 1.10)
_EURC_USD_BAND = (0.90, 1.30)
_KNOWN_STABLECOINS = {
    "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913": ("USDC", _STABLE_USD_BAND),
    "0xd9aaec86b65d86f6a7b5b1b0c42ffa531710b6ca": ("USDbC", _STABLE_USD_BAND),
    "0x50c5725949a6f0c72e6c4a641f24049a917db0cb": ("DAI", _STABLE_USD_BAND),
    "0xfde4c96c8593536e31f229ea8f37b2ada2699bb2": ("USDT", _STABLE_USD_BAND),
    "0x00000000efe302beaa2b3e6e1b18d08d69a9012a": ("AUSD", _STABLE_USD_BAND),
    "0xe5020a6d073a794b6e7f05678707de47986fb0b6": ("frxUSD", _STABLE_USD_BAND),
    "0x6bb7a212910682dcfdbd5bcbb3e28fb4e8da10ee": ("GHO", _STABLE_USD_BAND),
    "0x5d3a1ff2b6bab83b63cd9ad0787074081a52ef34": ("USDe", _STABLE_USD_BAND),
    "0x60a3e35cc302bfa44cb288bc5a4f316fdb1adb42": ("EURC", _EURC_USD_BAND),
}


def _stablecoin_sanity(addr, price):
    """None if sane / not a known stablecoin; else rejection dict."""
    entry = _KNOWN_STABLECOINS.get(str(addr or "").lower())
    if not entry:
        return None
    symbol, (lo, hi) = entry
    try:
        p = float(price)
    except (TypeError, ValueError):
        p = None
    if p is not None and lo <= p <= hi:
        return None
    return {"symbol": symbol, "rejected_price_usd": p,
            "sanity_band_usd": [lo, hi]}


def _stablecoin_guard_error(addr, price):
    rej = _stablecoin_sanity(addr, price)
    if not rej:
        return None
    lo, hi = rej["sanity_band_usd"]
    return {
        "error": (
            f"stablecoin price sanity check failed: {rej['symbol']} "
            f"priced at ${rej['rejected_price_usd']} outside the "
            f"${lo:.2f}-${hi:.2f} sanity band; refusing to serve a "
            f"possibly wrong price (upstream/wrong-pair data)"),
        "error_code": "stablecoin_price_sanity",
        "token": addr,
        **rej,
    }


def _filter_sane_pairs(pairs, addr):
    """(kept, deepest_rejection_or_None); non-stables pass through."""
    if str(addr or "").lower() not in _KNOWN_STABLECOINS:
        return pairs, None
    kept, rejected = [], []
    for pair in pairs:
        rej = _stablecoin_sanity(addr, pair.get("priceUsd"))
        if rej:
            rejected.append((pair, rej))
        else:
            kept.append(pair)
    if not rejected:
        return kept, None
    def _liq(pr):
        try:
            return float((pr[0].get("liquidity") or {}).get("usd") or 0)
        except (TypeError, ValueError):
            return 0.0
    return kept, max(rejected, key=_liq)[1]


def _best_pair(pairs):
    """Pick the Dexscreener pair with the most liquidity (best price source)."""
    if not pairs:
        return None
    def liq(p):
        try:
            return float((p.get("liquidity") or {}).get("usd") or 0)
        except Exception:
            return 0.0
    return max(pairs, key=liq)

async def _dex_pairs_for_token(addr: str):
    """DexScreener pairs for a Base token where it is the BASE asset.

    The /tokens endpoint also returns pairs where the token is merely
    the quote currency (e.g. NVDAc/USDC for a USDC query); those pairs'
    priceUsd/marketCap/priceChange describe the OTHER asset, so picking
    the deepest-liquidity pair unfiltered priced USDC at ~$140.89 (the
    NVDAc price) on Dec 24, 2026. Filter to chain=base + baseToken=addr
    so every caller's price/market stats describe the queried token.
    """
    data = await _get_json(f"{DEXSCREENER}/latest/dex/tokens/{addr}")
    if isinstance(data, dict) and "error" in data:
        return data
    pairs = data.get("pairs") if isinstance(data, dict) else None
    if not pairs:
        return {"error": "no DEX pairs found for token", "token": addr}
    base_pairs = [
        p for p in pairs
        if p.get("chainId") == "base"
        and (p.get("baseToken") or {}).get("address", "").lower()
        == addr.lower()
    ]
    if not base_pairs:
        return {"error": "no DEX pairs found for token", "token": addr}
    base_pairs, rej = _filter_sane_pairs(base_pairs, addr)
    if not base_pairs:
        return _stablecoin_guard_error(
            addr, rej["rejected_price_usd"] if rej else None)
    return base_pairs

def _trim_pair(p):
    out = {
        "chain": p.get("chainId"),
        "dex": p.get("dexId"),
        "pair": p.get("pairAddress"),
        "url": p.get("url"),
        "base_token": (p.get("baseToken") or {}).get("symbol"),
        "quote_token": (p.get("quoteToken") or {}).get("symbol"),
        "price_usd": p.get("priceUsd"),
        "price_native": p.get("priceNative"),
        "liquidity_usd": (p.get("liquidity") or {}).get("usd"),
        "volume_24h": (p.get("volume") or {}).get("h24"),
        "market_cap": p.get("marketCap"),
        "fdv": p.get("fdv"),
    }
    if p.get("chainId") == "base":
        rej = _stablecoin_sanity(
            (p.get("baseToken") or {}).get("address"), p.get("priceUsd"))
        if rej:
            out["price_usd"] = None
            out["price_sanity"] = "rejected_out_of_band"
            out["stablecoin_symbol"] = rej["symbol"]
            out["rejected_price_usd"] = rej["rejected_price_usd"]
            out["sanity_band_usd"] = rej["sanity_band_usd"]
    return out

def _checksum(addr: str) -> str:
    """EIP-55 checksum address (pure Keccak-256; replaces Web3.to_checksum_address
    so this service does not need web3, whose websockets pin conflicts with xrpl-py)."""
    a = addr.lower().replace("0x", "")
    k = _keccak.new(digest_bits=256)
    k.update(a.encode("ascii"))
    h = k.hexdigest()
    return "0x" + "".join(c.upper() if int(h[i], 16) >= 8 else c for i, c in enumerate(a))

async def _xrpl_rpc(method, params):
    _status, data, err = await _capped_json_request(
        "POST", RPC_URL, json_body={"method": method, "params": [params]},
        allow_private=True)
    if err:
        return {"error": err}
    if not isinstance(data, dict):
        return {"error": "upstream returned non-object"}
    return data.get("result", {"error": "no result"})
