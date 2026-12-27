"""
Manteclaw x402 service — Cardano settlement variant (shared library).

Config, the endpoint registry, upstream data helpers (Koios, CoinGecko,
DeFiLlama, DexScreener) and the ADA-native price table. Catalog prices
are fixed per tier: ADA amounts are floored by the ~1 ADA min-UTxO
(1.2 ADA floor for the $0.01-$0.15 tiers, then 2 / 4 ADA), while the
USDM/USDCx accepts price at the USD market tiers ($0.01 / $0.02 /
$0.05 / $0.10 / $0.15 / $0.25 / $0.50, matching the Base rail); the
live ADA/USD feed is used only for health/status
display.

Config is env-driven:
  CARDANO_NETWORK          cardano:mainnet (default) | cardano:preprod
  CARDANO_FACILITATOR_URL  default: Cardano Foundation hosted facilitator
  CARDANO_PAY_TO           merchant bech32 address (default: wallet.json)
  CARDANO_INCLUDE_USDM     1 = add a USDM accepts option on every route
  CARDANO_INCLUDE_USDCX    1 = add a USDCx accepts option on every route
  KOIOS_BASE_URL           default https://api.koios.rest/api/v1
  PUBLIC_BASE_URL          default https://manteclaw-x402-cardano.fly.dev
  PORT                     listen port (Fly sets it; default 8080)
"""
import json
import os
import time

import httpx

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

NETWORK = os.environ.get("CARDANO_NETWORK", "cardano:mainnet")
IS_MAINNET = NETWORK == "cardano:mainnet"
FACILITATOR_URL = os.environ.get(
    "CARDANO_FACILITATOR_URL",
    "https://x402.mainnet.cardanofoundation.org" if IS_MAINNET
    else "https://x402.preprod.cardanofoundation.org",
)
INCLUDE_USDM = os.environ.get("CARDANO_INCLUDE_USDM", "1") == "1"
INCLUDE_USDCX = os.environ.get("CARDANO_INCLUDE_USDCX", "1") == "1"
PUBLIC_BASE_URL = os.environ.get(
    "PUBLIC_BASE_URL", "https://manteclaw-x402-cardano.fly.dev")
KOIOS_BASE = os.environ.get("KOIOS_BASE_URL", "https://api.koios.rest/api/v1")

# USDM (Moneta) — the Cardano scheme's default stablecoin.
# Policy id + CIP-67 asset-name hex, from the official x402 SDK constants
# (x402/mechanisms/cardano/constants.py). 6 decimals.
USDM_POLICY_ID = "c48cbb3d5e57ed56e276bc45f99ab39abe94e6cd7ac39fb402da47ad"
USDM_ASSET_NAME_HEX = "0014df105553444d"
USDM_ASSET = f"{USDM_POLICY_ID}.{USDM_ASSET_NAME_HEX}"
USDM_DECIMALS = 6

# USDCx (Circle xReserve) — USDC-backed 1:1, minted on Cardano via
# Circle's xReserve framework (launched Feb 27, 2026). Policy id +
# asset-name hex ("USDCx", no CIP-67 label prefix), 6 decimals.
USDCX_POLICY_ID = "1f3aec8bfe7ea4fe14c5f121e2a92e301afe414147860d557cac7e34"
USDCX_ASSET_NAME_HEX = "5553444378"
USDCX_ASSET = f"{USDCX_POLICY_ID}.{USDCX_ASSET_NAME_HEX}"
USDCX_DECIMALS = 6

# ===== Stablecoin price sanity guard (Dec 24, 2026) =====
# A KNOWN Cardano USD stablecoin (USDM / USDCx, by unit) priced
# outside $0.90-$1.10 is upstream / wrong-pair data (the Dec 24,
# 2026 Base NVDAc/USDC ~$140.89 bug family), never a price to
# serve or derive from. Pair listings null + flag the rejected
# price; the ADA/USD DexScreener fallback below only derives from
# a USDM price inside the band. CoinGecko stablecoin ids get the
# same band (EURC $0.90-$1.30, tracking EUR/USD).
_STABLE_USD_BAND = (0.90, 1.10)
_EURC_USD_BAND = (0.90, 1.30)
_KNOWN_STABLECOINS = {
    (USDM_POLICY_ID + USDM_ASSET_NAME_HEX).lower():
        ("USDM", _STABLE_USD_BAND),
    (USDCX_POLICY_ID + USDCX_ASSET_NAME_HEX).lower():
        ("USDCx", _STABLE_USD_BAND),
}
_KNOWN_STABLECOIN_CG_IDS = {
    "usd-coin": ("USDC", _STABLE_USD_BAND),
    "tether": ("USDT", _STABLE_USD_BAND),
    "dai": ("DAI", _STABLE_USD_BAND),
    "euro-coin": ("EURC", _EURC_USD_BAND),
}


def _stablecoin_sanity(unit, price):
    """None if sane / not a known stablecoin; else rejection dict.
    Units may arrive dotted (policy.asset) or concatenated."""
    key = str(unit or "").replace(".", "").lower()
    entry = _KNOWN_STABLECOINS.get(key)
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


def _stablecoin_cg_guard_error(coin, price):
    known = _KNOWN_STABLECOIN_CG_IDS.get(str(coin or "").lower())
    if not known:
        return None
    symbol, (lo, hi) = known
    try:
        p = float(price)
    except (TypeError, ValueError):
        p = None
    if p is not None and lo <= p <= hi:
        return None
    return {
        "error": (
            f"stablecoin price sanity check failed: {symbol} priced "
            f"at ${p} outside the ${lo:.2f}-${hi:.2f} sanity band; "
            f"refusing to serve a possibly wrong price "
            f"(upstream/wrong-pair data)"),
        "error_code": "stablecoin_price_sanity",
        "coin": coin, "symbol": symbol,
        "rejected_price_usd": p, "sanity_band_usd": [lo, hi],
    }


def _sane_ds_pairs(pairs, unit):
    """Pairs with insane known-stablecoin pairs dropped; guard-error
    dict when every pair was rejected, else the kept list."""
    if not isinstance(pairs, list) or not pairs:
        return pairs
    if str(unit or "").replace(".", "").lower() not in _KNOWN_STABLECOINS:
        return pairs
    kept = [p for p in pairs
            if not _stablecoin_sanity(unit, p.get("priceUsd"))]
    if kept:
        return kept
    def _liq(p):
        try:
            return float((p.get("liquidity") or {}).get("usd") or 0)
        except (TypeError, ValueError):
            return 0.0
    deepest = max(pairs, key=_liq)
    rej = _stablecoin_sanity(unit, deepest.get("priceUsd"))
    lo, hi = rej["sanity_band_usd"]
    return {
        "error": (
            f"stablecoin price sanity check failed: {rej['symbol']} "
            f"priced at ${rej['rejected_price_usd']} outside the "
            f"${lo:.2f}-${hi:.2f} sanity band; refusing to serve a "
            f"possibly wrong price (upstream/wrong-pair data)"),
        "error_code": "stablecoin_price_sanity",
        "token": unit,
        **rej,
    }


def _flag_pair_sanity(out, pair):
    """Null + flag out["priceUsd"] when the pair's BASE token is a
    known Cardano stablecoin priced out of band."""
    if pair.get("chainId") == "cardano":
        rej = _stablecoin_sanity(
            (pair.get("baseToken") or {}).get("address"),
            pair.get("priceUsd"))
        if rej:
            out["priceUsd"] = None
            out["price_sanity"] = "rejected_out_of_band"
            out["stablecoin_symbol"] = rej["symbol"]
            out["rejected_price_usd"] = rej["rejected_price_usd"]
            out["sanity_band_usd"] = rej["sanity_band_usd"]
    return out


CG_BASE = "https://api.coingecko.com/api/v3"
LLAMA_BASE = "https://api.llama.fi"
YIELDS_BASE = "https://yields.llama.fi"
STABLES_BASE = "https://stablecoins.llama.fi"
BRIDGES_BASE = "https://bridges.llama.fi"
DS_BASE = "https://api.dexscreener.com"


def _default_pay_to() -> str:
    env = os.environ.get("CARDANO_PAY_TO")
    if env:
        return env
    try:
        with open(os.path.join(BASE_DIR, "wallet.json")) as f:
            return json.load(f)["address"]  # address only; keys never read by the server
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
http_client = httpx.AsyncClient(timeout=25.0, proxy=_proxy, trust_env=False,
                                verify=_verify,
                                headers={"User-Agent": "manteclaw-x402-cardano/1.0"})
_sync_client = httpx.Client(timeout=15.0, proxy=_proxy, trust_env=False,
                            verify=_verify,
                            headers={"User-Agent": "manteclaw-x402-cardano/1.0"})


# ===== shared endpoint registry =====

REGISTRY = []  # {path, name, description, ada, handler}

# ===== Price tiers (fixed lovelace + USD stable tiers) =====
#
# Registry `ada` values (1.2 / 1.3 / 1.4 / 1.5 / 2 / 4 / 8) are
# TIER KEYS, not the amount charged. Repricing Dec 24, 2026: at ADA ~$0.13 the old
# tiers (1.2 / 2 / 4 / 8 ADA, with USDM/USDCx derived from the ADA
# tier) priced standard routes at $0.16-$0.26 vs $0.01-$0.02 on the
# Base rail (2-16x overcharge in the accepts audit). The ADA leg
# cannot reach $0.01: a pure-ADA payment output must clear the
# ~1 ADA min-UTxO, so T1/T2 both sit at the 1.2 ADA floor and the
# premium tiers halve (T3 2 ADA, T4 4 ADA). The USDM/USDCx legs
# have no such floor, so they now price at the USD market tiers
# matching Base ($0.01 / $0.02 / $0.25 / $0.50) instead of being
# derived from the ADA tier at the live rate. Every ADA tier still
# clears the min-UTxO by construction; the floor is asserted
# defensively in lovelace_for_ada.

# Dec 26, 2026 price harmonisation (Alex approved, 14-day test):
# intermediate stable tiers T1-05/T1-10/T1-15 ($0.05/$0.10/$0.15) so
# the Cardano premium composites match the other rails instead of
# sitting at the $0.01 floor. Their ADA leg stays at the 1.2 ADA
# min-UTxO floor (~$0.15 at ADA ~$0.126, so ADA payers were never
# undercharged on these routes; the stale-low leg was USDM/USDCx).
TIER_LOVELACE = {"T1": 1_200_000, "T1-05": 1_200_000,
                 "T1-10": 1_200_000, "T1-15": 1_200_000,
                 "T2": 1_200_000, "T3": 2_000_000, "T4": 4_000_000}
TIER_USD = {"T1": 0.01, "T1-05": 0.05, "T1-10": 0.10, "T1-15": 0.15,
            "T2": 0.02, "T3": 0.25, "T4": 0.50}
# Tier key -> tier. Exact keys only: 1.3/1.4/1.5 are the Dec 26
# intermediate tiers above, not ADA amounts.
TIER_KEYS = {1.2: "T1", 1.3: "T1-05", 1.4: "T1-10", 1.5: "T1-15",
             2.0: "T2", 4.0: "T3", 8.0: "T4"}
assert min(TIER_LOVELACE.values()) >= 1_000_000  # min-UTxO floor


def endpoint(path, name, description, ada):
    """Register a paid endpoint. `ada` is the tier key (see TIER_KEYS);
    the amount charged comes from TIER_LOVELACE / TIER_USD."""
    def deco(fn):
        REGISTRY.append({"path": path, "name": name,
                         "description": description,
                         "ada": float(ada), "handler": fn})
        return fn
    return deco


def tier_of(ada: float) -> str:
    """Tier for a registry tier key (the tier table is the source of
    truth — lovelace_for_ada keys off this). Exact-key lookup so the
    intermediate 1.3/1.4/1.5 keys cannot fall through to T1; unknown
    keys keep the historical threshold behaviour."""
    tier = TIER_KEYS.get(float(ada))
    if tier:
        return tier
    if ada >= 8:
        return "T4"
    if ada >= 4:
        return "T3"
    if ada >= 2:
        return "T2"
    return "T1"


# ===== generic upstream helpers =====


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
        status, data, err = await _capped_json_request(
            "GET", url, params=params)
        if err:
            return {"error": err, "url": _safe_url(url),
                    "upstream_status": status}
        return data
    return await _heavy_cached(url, params, _fetch)


async def _post_json(url, body):
    """POST JSON to a public API. Returns the parsed body, or an error dict."""
    status, data, err = await _capped_json_request(
        "POST", url, json_body=body)
    if err:
        return {"error": err, "url": _safe_url(url),
                "upstream_status": status}
    return data


# ===== Koios (Cardano-native data) =====

async def _koios_get(path, params=None):
    return await _get_json(KOIOS_BASE + path, params=params)


async def _koios_post(path, body):
    return await _post_json(KOIOS_BASE + path, body)


def _first(data, default=None):
    """Koios list-shaped responses: first row or default."""
    if isinstance(data, list) and data:
        return data[0]
    return default if default is not None else data


# ===== CoinGecko / DeFiLlama / DexScreener shortcuts =====

async def _cg(path, params=None):
    return await _get_json(CG_BASE + path, params=params)


async def _llama(path, params=None):
    return await _get_json(LLAMA_BASE + path, params=params)


async def _yields(path, params=None):
    return await _get_json(YIELDS_BASE + path, params=params)


async def _stables(path, params=None):
    return await _get_json(STABLES_BASE + path, params=params)


async def _bridges(path, params=None):
    return await _get_json(BRIDGES_BASE + path, params=params)


async def _ds(path, params=None):
    return await _get_json(DS_BASE + path, params=params)


async def _rpc(url, method, params):
    """Minimal JSON-RPC POST (public chain RPCs)."""
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    data = await _post_json(url, body)
    if isinstance(data, dict):
        if "result" in data:
            return data["result"]
        if "error" in data:
            return {"error": _safe_err(data["error"]), "url": _safe_url(url)}
    return data


# ===== live ADA/USD price (display only) =====
#
# ADA and USDM/USDCx prices are fixed in the tier tables above — the
# live feed never touches any accept amount (since Dec 24, 2026 the
# stable legs price at TIER_USD, not derived from the ADA tier). The
# feed exists so /health and /status can display the current rate.
# EMERGENCY_SEED_USD is used only if no fetch has ever succeeded.

EMERGENCY_SEED_USD = 0.10
_price = {"usd": None, "ts": 0.0}
PRICE_TTL = 60.0


def ada_price_usd_sync() -> float:
    return _price["usd"] if _price["usd"] else EMERGENCY_SEED_USD


def _set_price(usd):
    if usd and usd > 0:
        _price["usd"] = float(usd)
        _price["ts"] = time.time()


def fetch_ada_price_sync() -> float | None:
    """Blocking fetch (startup path). CoinGecko, DexScreener fallback."""
    try:
        _data = _sync_get_json_capped(
            CG_BASE + "/simple/price",
            params={"ids": "cardano", "vs_currencies": "usd"})
        if isinstance(_data, dict):
            usd = (_data.get("cardano") or {}).get("usd")
            if usd:
                _set_price(usd)
                return float(usd)
    except Exception:
        pass
    try:
        # DexScreener fallback: USDM/ADA pairs on Cardano. For a
        # USDM/ADA pair, priceUsd is USDM's USD price (~1.0) and
        # priceNative is ADA per USDM, so ADA/USD = priceUsd/priceNative.
        # (The USDM token page itself only lists a USDM/NIGHT pair —
        # live-verified Dec 10, 2026 — so search is the working route;
        # DexScreener token URLs also want concatenated units, no dot.)
        _data = _sync_get_json_capped(
            DS_BASE + "/latest/dex/search", params={"q": "USDM ADA"})
        if isinstance(_data, dict):
            pairs = _data.get("pairs") or []
            cands = [p for p in pairs
                     if p.get("chainId") == "cardano"
                     and (p.get("baseToken") or {}).get("symbol") == "USDM"
                     and (p.get("quoteToken") or {}).get("symbol") == "ADA"]
            cands.sort(key=lambda p: float(
                (p.get("liquidity") or {}).get("usd") or 0), reverse=True)
            for p in cands:
                try:
                    pu = float(p.get("priceUsd") or 0)
                    pn = float(p.get("priceNative") or 0)
                except (TypeError, ValueError):
                    continue
                # pu is USDM's USD price: only derive ADA/USD from
                # it inside the stablecoin sanity band.
                if _STABLE_USD_BAND[0] <= pu <= _STABLE_USD_BAND[1] and pn > 0:
                    derived = pu / pn
                    if 0.01 < derived < 10:  # sanity band
                        _set_price(derived)
                        return _price["usd"]
    except Exception:
        pass
    return _price["usd"]


async def refresh_ada_price() -> float | None:
    """Async refresh used by the background task and handlers."""
    data = await _cg("/simple/price",
                     params={"ids": "cardano", "vs_currencies": "usd"})
    if isinstance(data, dict):
        usd = (data.get("cardano") or {}).get("usd")
        if usd:
            _set_price(usd)
            return float(usd)
    return _price["usd"]


def lovelace_for_ada(ada: float) -> int:
    """Tier key -> lovelace requirement, straight from the tier
    table. No live conversion: the amount is identical at any ADA/USD
    rate. The 1 ADA min-UTxO floor is asserted defensively even though
    every tier clears it by construction."""
    lovelace = TIER_LOVELACE[tier_of(ada)]
    assert lovelace >= 1_000_000, "tier table fell below min-UTxO floor"
    return lovelace


def ada_amount_for_tier(ada: float) -> float:
    """Tier key -> actual ADA amount charged (for display; the
    registry `ada` value itself is only a tier key since the
    Dec 24, 2026 repricing)."""
    return lovelace_for_ada(ada) / 1_000_000


def usd_for_tier(ada: float) -> float:
    """Tier key -> USD market price of the tier (stablecoin legs)."""
    return TIER_USD[tier_of(ada)]


def usdm_for_ada(ada: float) -> str:
    """Tier key -> USDM atomic amount string (6 decimals) at the
    tier's USD market price (TIER_USD). Dec 24, 2026: no longer
    derived from the ADA tier at the live rate — that priced a
    $0.01 route at ~0.157 USDM because the ADA leg is min-UTxO
    floored; the stable leg has no floor and matches Base."""
    return str(int(round(usd_for_tier(ada) * (10 ** USDM_DECIMALS))))


def usdcx_for_ada(ada: float) -> str:
    """Tier key -> USDCx atomic amount string (6 decimals) at the
    tier's USD market price, exactly like usdm_for_ada."""
    return str(int(round(usd_for_tier(ada) * (10 ** USDCX_DECIMALS))))
