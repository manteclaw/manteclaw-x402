"""
Manteclaw x402 service — Polygon settlement variant (shared library).

Config, the endpoint registry, and upstream data helpers for the
Polygon PoS rail. The catalog is Polygon-native: Bor chain data via
public JSON-RPC, Heimdall checkpoint/milestone data, the official
Polygon gas station and staking APIs, DeFiLlama (chain=Polygon),
CoinGecko (POL / polygon ecosystem), DexScreener (chainId=polygon)
and GeckoTerminal (polygon_pos). All sources are keyless/public and
were live-verified on Dec 11, 2026 before handlers were built on
them (see BUILD-REPORT.md for the probe table, including the sources
that were rejected: polygon-rpc.com now 401s, Polygonscan's keyless
API is gone, Blockscout 403s from this network, bridges.llama.fi
503s).

Config is env-driven:
  POLYGON_NETWORK          eip155:137 (default)
  POLYGON_FACILITATOR_URL  default: PayAI facilitator (primary since
                           the Dec 11, 2026 flip — Polygon Labs' settle
                           signer was underfunded for gas at launch)
  POLYGON_FACILITATOR_FALLBACK_URL  default: Polygon Labs facilitator
  POLYGON_PAY_TO           merchant address (default: dedicated
                           Polygon merchant wallet — public address
                           only; the key never leaves wallet.json)
  POLYGON_RPC_URLS         comma-separated Bor RPC endpoints
  PUBLIC_BASE_URL          default https://manteclaw-x402-polygon.fly.dev
  PORT                     listen port (Fly sets it; default 8080)
"""
import asyncio
import json
import os
import time

import httpx

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

NETWORK = os.environ.get("POLYGON_NETWORK", "eip155:137")
CHAIN_ID = 137
FACILITATOR_URL = os.environ.get(
    "POLYGON_FACILITATOR_URL", "https://facilitator.payai.network")
FACILITATOR_FALLBACK_URL = os.environ.get(
    "POLYGON_FACILITATOR_FALLBACK_URL", "https://x402.polygon.technology")
PUBLIC_BASE_URL = os.environ.get(
    "PUBLIC_BASE_URL", "https://manteclaw-x402-polygon.fly.dev")

# Dedicated Polygon merchant wallet (Alex, Dec 11, 2026). Public
# address only — receiving needs no key, and the key file
# (~/workspace/x402-polygon/wallet.json, chmod 600) is never read by
# the server, never staged to the repo, never printed.
PAY_TO = os.environ.get(
    "POLYGON_PAY_TO", "0x63ab663eCdbd46c5E645C5160c04C154bb71cCfd")

# Native USDC on Polygon (Circle FiatToken). EIP-712 domain verified
# on-chain Dec 11, 2026: name()="USD Coin", and the computed domain
# separator for (USD Coin, "2", chainId 137, this address) matches
# the contract's DOMAIN_SEPARATOR() exactly
# (0xcaa2ce1a5703ccbe253a34eb3166df60a705c561b44b192061e28f2a985be2ca).
USDC = "0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359"
USDC_EIP712_NAME = "USD Coin"
USDC_EIP712_VERSION = "2"
USDC_DECIMALS = 6

# Bor RPC endpoints (keyless, live-verified Dec 11, 2026):
# publicnode serves the full method set incl. bor_* and feeHistory;
# dRPC answers the same set and is the fallback. polygon-rpc.com is
# NOT used: it now returns HTTP 401 without an API key.
RPC_URLS = [u.strip() for u in os.environ.get(
    "POLYGON_RPC_URLS",
    "https://polygon-bor-rpc.publicnode.com,https://polygon.drpc.org",
).split(",") if u.strip()]
# Ethereum mainnet RPC — POL staking lives in the StakeManager
# contract on Ethereum; read-only calls only.
ETH_RPC_URL = os.environ.get(
    "ETH_RPC_URL", "https://ethereum-rpc.publicnode.com")
STAKE_MANAGER = "0x5e3Ef299fDDf15eAa0432E6e66473ace8c13D908"

GAS_STATION_BASE = "https://gasstation.polygon.technology"
HEIMDALL_BASE = "https://heimdall-api.polygon.technology"
STAKING_API_BASE = "https://staking-api.polygon.technology"
CG_BASE = "https://api.coingecko.com/api/v3"
LLAMA_BASE = "https://api.llama.fi"
YIELDS_BASE = "https://yields.llama.fi"
STABLES_BASE = "https://stablecoins.llama.fi"
DS_BASE = "https://api.dexscreener.com"
GT_BASE = "https://api.geckoterminal.com/api/v2"

# Well-known Polygon contracts (verified on-chain or by source docs).
POL_NATIVE = "0x0000000000000000000000000000000000001010"  # POL system contract
CHILD_CHAIN_MANAGER = "0xA6FA4fB5f76172d178d61B04b0ecd319C5d1C0aa"
STATE_SENDER = "0x0000000000000000000000000000000000001001"
AAVE_V3_POOL = "0x794a61358D6845594F94dc1DB02A252b5b4814aD"
UNISWAP_V3_FACTORY = "0x1F98431c8aD98523631AE4a59f267346ea31F984"
QUICKSWAP_V2_FACTORY = "0x5757371414417b8C6CAad45bAeF941aBc7d3Ab32"

# Curated Polygon tokens for wallet scans / token composites.
# Symbol/decimals are immutable on-chain metadata.
CURATED_TOKENS = [
    {"address": USDC, "symbol": "USDC", "decimals": 6, "name": "USD Coin (native)"},
    {"address": "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174", "symbol": "USDC.e", "decimals": 6, "name": "USD Coin (bridged)"},
    {"address": "0xc2132D05D31c914a87C6611C10748AEb04B58e8F", "symbol": "USDT", "decimals": 6, "name": "Tether USD (PoS)"},
    {"address": "0x8f3Cf7ad23Cd3CaDbD9735AFf958023239c6A063", "symbol": "DAI", "decimals": 18, "name": "Dai Stablecoin (PoS)"},
    {"address": "0x7ceB23fD6bC0adD59E62ac25578270cFf1b9f619", "symbol": "WETH", "decimals": 18, "name": "Wrapped Ether (PoS)"},
    {"address": "0x0d500B1d8E8eF31E21C99d1Db9A6444d3ADf1270", "symbol": "WPOL", "decimals": 18, "name": "Wrapped POL"},
    {"address": "0x1BFD67037B42Cf73acF2047067bd4F2C47D9BfD6", "symbol": "WBTC", "decimals": 8, "name": "Wrapped BTC (PoS)"},
    {"address": "0xD6DF932A45C0f255f85145f286eA0b292B21C90B", "symbol": "AAVE", "decimals": 18, "name": "Aave (PoS)"},
    {"address": "0x53E0bca35eC356BD5ddDFebbD1Fc0fD03FaBad39", "symbol": "LINK", "decimals": 18, "name": "ChainLink (PoS)"},
    {"address": "0xb33EaAd8d922B1083446DC23f610c2567fB5180f", "symbol": "UNI", "decimals": 18, "name": "Uniswap (PoS)"},
    # CRV address corrected Dec 24, 2026: the previous value had one
    # wrong hex digit (...502fAb... for ...502DAB...) and pointed at a
    # dead address with no code; this is Curve's official Polygon
    # Bridge CRV (docs.curve.finance supported-chains), verified
    # on-chain (code + name/symbol) and on DexScreener/GeckoTerminal.
    {"address": "0x172370d5Cd63279eFa6d502DAB29171933a610AF", "symbol": "CRV", "decimals": 18, "name": "Curve DAO (PoS)"},
]
CURATED_BY_SYMBOL = {t["symbol"]: t for t in CURATED_TOKENS}

# ===== Stablecoin price sanity guard (Dec 24, 2026) =====
# A KNOWN Polygon stablecoin contract priced outside $0.90-$1.10 is
# upstream / wrong-pair data (the Dec 24, 2026 Base NVDAc/USDC
# ~$140.89 bug family), never a price to serve. DexScreener pairs
# failing the guard are dropped in favour of sane pairs (honest
# stablecoin_price_sanity error if none remain); pair listings null
# + flag the rejected price. No EURC on this rail, so one USD band.
_STABLE_USD_BAND = (0.90, 1.10)
_KNOWN_STABLECOINS = {
    t["address"].lower(): (t["symbol"], _STABLE_USD_BAND)
    for t in CURATED_TOKENS
    if t["symbol"] in ("USDC", "USDC.e", "USDT", "DAI")
}
_KNOWN_STABLECOIN_CG_IDS = {
    "usd-coin": ("USDC", _STABLE_USD_BAND),
    "tether": ("USDT", _STABLE_USD_BAND),
    "dai": ("DAI", _STABLE_USD_BAND),
}


def _stablecoin_sanity(addr, price):
    """None if sane / not a known stablecoin; else rejection dict.
    A missing/unparseable price for a known stable also rejects."""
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


def _stablecoin_guard_error(addr, price, token_key="token"):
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
        token_key: addr,
        **rej,
    }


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


def _sane_ds_pairs(pairs, token):
    """DexScreener pairs for `token`, base-token filtered, with
    insane stablecoin pairs dropped.

    DexScreener's priceUsd / priceChange / fdv / marketCap describe
    the pair's BASE token, and token-pairs also returns pairs where
    the queried token is merely the quote currency. Picking the
    deepest pair unfiltered priced USDT as PISO PH ($0.001241, the
    deepest USDT-quoted pair) and DAI as DLGNS ($1.32) on Dec 24,
    2026 — and the stablecoin band alone cannot catch it, since the
    next-deepest wrong pair (PUDS/USDT, $0.9999) sits inside the
    band. Same fix as Base USDC (NVDAc/USDC ~$140.89): keep only
    pairs whose baseToken is the queried token, for every token,
    then drop known-stablecoin pairs priced out of band. Returns
    the kept list, or an error dict when nothing remains."""
    if not isinstance(pairs, list) or not pairs:
        return pairs
    addr = str(token or "").lower()
    base = [p for p in pairs
            if str((p.get("baseToken") or {}).get("address") or "")
            .lower() == addr]
    if not base:
        return {
            "error": (
                f"no DexScreener pairs with {token} as the base "
                f"token on Polygon; quote-side pairs are excluded "
                f"because their price describes the other asset"),
            "error_code": "no_base_token_pairs",
            "token": token,
        }
    if addr not in _KNOWN_STABLECOINS:
        return base
    kept = [p for p in base
            if not _stablecoin_sanity(token, p.get("priceUsd"))]
    if kept:
        return kept
    pairs = base
    def _liq(p):
        try:
            return float((p.get("liquidity") or {}).get("usd") or 0)
        except (TypeError, ValueError):
            return 0.0
    deepest = max(pairs, key=_liq)
    return _stablecoin_guard_error(token, deepest.get("priceUsd"))


def _flag_gt_pool_sanity(out, pool, base_key="base_token_price_usd",
                         quote_key="quote_token_price_usd"):
    """Null + flag GeckoTerminal pool prices whose base/quote token
    (relationships ids are "polygon_pos_<address>") is a known
    Polygon stablecoin priced out of band."""
    rel = (pool or {}).get("relationships") or {}
    for side, key in (("base", base_key), ("quote", quote_key)):
        if not key or key not in out:
            continue
        token_id = str(((rel.get(f"{side}_token") or {}).get("data")
                        or {}).get("id") or "")
        addr = token_id.rsplit("_", 1)[-1]
        rej = _stablecoin_sanity(addr, out.get(key))
        if rej:
            out[key] = None
            out[f"{side}_price_sanity"] = "rejected_out_of_band"
            out[f"{side}_rejected_price_usd"] = rej["rejected_price_usd"]
            out["sanity_band_usd"] = rej["sanity_band_usd"]
    return out


def _flag_pair_sanity(out, pair, price_key="price_usd"):
    """Null + flag out[price_key] when the pair's BASE token is a
    known Polygon stablecoin priced out of band (priceUsd describes
    the base token). Returns out."""
    if pair.get("chainId") == "polygon":
        rej = _stablecoin_sanity(
            (pair.get("baseToken") or {}).get("address"),
            pair.get("priceUsd"))
        if rej:
            out[price_key] = None
            out["price_sanity"] = "rejected_out_of_band"
            out["stablecoin_symbol"] = rej["symbol"]
            out["rejected_price_usd"] = rej["rejected_price_usd"]
            out["sanity_band_usd"] = rej["sanity_band_usd"]
    return out

async def _gt_token_price(token):
    """GeckoTerminal token-aggregate price, for tokens with no
    DexScreener base-token pairs (USDT on Polygon trades almost
    entirely as the quote currency, so base filtering alone would
    leave it priceless). Returns a price dict in the token_price /
    dex_price shape (superset of both), a stablecoin guard-error
    dict, or None when GeckoTerminal has no price either."""
    data = await _get_json(
        GT_BASE + f"/networks/polygon_pos/tokens/{token}")
    row = data.get("data") if isinstance(data, dict) else None
    a = (row or {}).get("attributes") or {}
    price = a.get("price_usd")
    if price is None:
        return None
    guard = _stablecoin_guard_error(token, price)
    if guard:
        return guard
    return {"token": token, "symbol": a.get("symbol"),
            "price_usd": price,
            "price_change": None, "price_change_24h": None,
            "volume_24h_usd": (a.get("volume_usd") or {}).get("h24"),
            "liquidity_usd": None,
            "total_reserve_in_usd": a.get("total_reserve_in_usd"),
            "fdv": a.get("fdv_usd"),
            "market_cap": a.get("market_cap_usd"),
            "pair_address": None, "dex": None, "pairs_found": 0,
            "source": "geckoterminal",
            "note": ("no DexScreener pairs with this token as the "
                     "base token; price is GeckoTerminal's token "
                     "aggregate")}


# Explicit proxy + trust_env=False: this VM's NO_PROXY env contains
# bracketed IPv6 entries that crash httpx's env parsing, and all VM
# egress must go through the proxy. On Fly there are no proxy env
# vars, so _proxy is None and the client connects directly.
_proxy = (os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
          or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy"))
# verify: this VM's egress proxy MITMs TLS with a CA in SSL_CERT_FILE;
# httpx with trust_env=False would ignore it and fail verification.
# On Fly the env var is unset and httpx's default bundle applies.
_verify = os.environ.get("SSL_CERT_FILE") or True
http_client = httpx.AsyncClient(timeout=25.0, proxy=_proxy, trust_env=False,
                                verify=_verify,
                                headers={"User-Agent": "manteclaw-x402-polygon/1.0"})
_sync_client = httpx.Client(timeout=15.0, proxy=_proxy, trust_env=False,
                            verify=_verify,
                            headers={"User-Agent": "manteclaw-x402-polygon/1.0"})


# ===== shared endpoint registry =====

REGISTRY = []  # {path, name, description, price (USD float), category, handler}


def endpoint(path, name, description, price, category):
    """Register a paid endpoint. `price` is the USD price (float);
    routes use the rail band $0.01-$0.25 — see BUILD-REPORT.md."""
    def deco(fn):
        REGISTRY.append({"path": path, "name": name,
                         "description": description,
                         "price": float(price), "category": category,
                         "handler": fn})
        return fn
    return deco


def usd_price_str(price) -> str:
    return f"${float(price):.2f}"


def atomic_for(price) -> str:
    """USDC atomic amount (6 dp) for a USD price."""
    return str(int(round(float(price) * 1_000_000)))


# ===== generic JSON helpers =====

# --- SSRF guard for attacker-influenced URLs (NFT tokenURI) ---
# Audit Dec 27, 2026: tokenURI is contract-controlled; fetching it
# unchecked let a paid caller make the rail GET loopback/Fly-private
# URLs and return the JSON. Only https to a host resolving entirely
# to global IPs, no redirects, capped body. (http allowed:
# IP guard is the boundary; metadata integrity is not load-bearing.) Residual: DNS is
# re-resolved by httpx (rebinding TOCTOU); pinning would break TLS
# SNI/cert validation, so this is defence-in-depth, not proof.
async def _fetch_public_json(url, timeout=8.0, max_bytes=262144):
    import ipaddress as _ipaddr
    import socket as _socket
    from urllib.parse import urlparse as _urlparse
    try:
        parts = _urlparse(url)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or not host:
            return None
        if host == "localhost" or host.endswith((".localhost", ".internal", ".local")):
            return None
        if parts.username or parts.password:
            return None
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, parts.port or 443, proto=_socket.IPPROTO_TCP)
        if not infos:
            return None
        for info in infos:
            ip = _ipaddr.ip_address(info[4][0])
            if not ip.is_global:
                return None
        async with http_client.stream(
                "GET", url, timeout=timeout,
                follow_redirects=False) as r:
            if r.status_code != 200:
                return None
            body = b""
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > max_bytes:
                    return None
        return json.loads(body)
    except Exception:
        return None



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


def _first(data):
    if isinstance(data, list):
        return data[0] if data else {"error": "empty upstream response"}
    return data


def _cap_list(data, cap=100):
    if isinstance(data, list):
        return {"count": len(data), "items": data[:cap],
                "truncated": len(data) > cap}
    return data


# Small in-memory TTL cache for heavy upstream payloads (DeFiLlama
# /protocols and yields /pools are megabytes) and hot price reads.
_CACHE = {}


async def _cached(key, ttl, factory):
    now = time.time()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    value = await factory()
    if isinstance(value, dict) and "error" in value and len(value) <= 3:
        return value  # never cache errors
    _CACHE[key] = (now, value)
    return value


# ===== Bor / Ethereum JSON-RPC =====

async def _rpc_call(url, method, params):
    status, body, err = await _capped_json_request(
        "POST", url, allow_private=True, json_body={
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if err:
        raise RuntimeError(f"RPC HTTP {status}: {err}")
    if not isinstance(body, dict):
        raise RuntimeError("RPC returned non-object")
    if body.get("error"):
        raise RuntimeError(f"RPC error: {_safe_err(body['error'])}")
    return body.get("result")


async def _rpc(method, params=None, urls=None):
    """JSON-RPC against the Bor endpoints (or `urls` when given):
    first success wins, each endpoint retried once — publicnode is
    solid but drops the odd connection under rapid successive calls
    (observed Dec 11, 2026). Returns the result, or an error dict."""
    last = None
    for url in (urls or RPC_URLS):
        for _attempt in range(2):
            try:
                return await _rpc_call(url, method, params or [])
            except Exception as exc:
                last = exc
    return {"error": f"RPC {method} failed on all endpoints: {_safe_err(last)}"}


async def _eth_rpc(method, params=None):
    return await _rpc(method, params, urls=[ETH_RPC_URL])


# ===== minimal ABI helpers (eth_call reads) =====

from eth_utils import keccak as _keccak  # noqa: E402


def _sel(sig: str) -> str:
    return "0x" + _keccak(text=sig).hex()[:8]


def _enc_addr(addr: str) -> str:
    return addr.lower().replace("0x", "").rjust(64, "0")


def _enc_uint(n: int) -> str:
    return format(int(n), "064x")


def _dec_uint(raw) -> int:
    if not raw or raw == "0x":
        return 0
    return int(raw, 16)


def _dec_bool(raw) -> bool:
    return _dec_uint(raw) != 0


def _dec_addr(raw) -> str:
    if not raw or len(raw) < 42:
        return "0x0000000000000000000000000000000000000000"
    return "0x" + raw[-40:]


def _dec_str(raw) -> str:
    if not raw or raw == "0x":
        return ""
    b = bytes.fromhex(raw[2:])
    if len(b) >= 64:
        ln = int.from_bytes(b[32:64], "big")
        try:
            return b[64:64 + ln].decode("utf-8", "replace")
        except Exception:
            return ""
    # bytes32-style string
    return b.rstrip(b"\x00").decode("utf-8", "replace")


async def _eth_call(to, data, urls=None):
    return await _rpc("eth_call", [{"to": to, "data": data}, "latest"],
                      urls=urls)


async def _erc20_str(token, sig):
    raw = await _eth_call(token, _sel(sig))
    if isinstance(raw, dict):
        return raw
    return _dec_str(raw)


async def _erc20_uint(token, sig, args=""):
    raw = await _eth_call(token, _sel(sig) + args)
    if isinstance(raw, dict):
        return raw
    return _dec_uint(raw)


async def _token_meta(token):
    """name/symbol/decimals/totalSupply for an ERC20 on Polygon."""
    name = await _erc20_str(token, "name()")
    if isinstance(name, dict):
        return name
    symbol = await _erc20_str(token, "symbol()")
    decimals = await _erc20_uint(token, "decimals()")
    supply = await _erc20_uint(token, "totalSupply()")
    return {"address": token, "name": name, "symbol": symbol,
            "decimals": decimals,
            "total_supply_raw": str(supply),
            "total_supply": supply / (10 ** decimals) if decimals else supply}


def _checksum(addr: str) -> str:
    """EIP-55 checksum casing (display only)."""
    from eth_utils import to_checksum_address
    try:
        return to_checksum_address(addr)
    except Exception:
        return addr


def _wei_to_pol(wei) -> float:
    return int(wei) / 1e18 if wei is not None else 0.0


def _hex_int(v):
    if isinstance(v, str) and v.startswith("0x"):
        return int(v, 16)
    return v


# ===== POL price (CoinGecko, cached) =====

async def _pol_price_usd():
    """Live POL/USD from CoinGecko simple/price, 60 s cache."""
    async def _fetch():
        data = await _get_json(
            CG_BASE + "/simple/price",
            params={"ids": "polygon-ecosystem-token",
                    "vs_currencies": "usd", "include_24hr_change": "true"})
        row = data.get("polygon-ecosystem-token") if isinstance(data, dict) else None
        if not row or "usd" not in row:
            return {"error": "POL price unavailable", "source": "coingecko"}
        return {"usd": row["usd"],
                "usd_24h_change": row.get("usd_24h_change")}
    return await _cached("pol_price", 60, _fetch)


def _trim_block(block, full=False):
    if not isinstance(block, dict):
        return block
    out = {
        "number": _hex_int(block.get("number")),
        "hash": block.get("hash"),
        "parent_hash": block.get("parentHash"),
        "timestamp": _hex_int(block.get("timestamp")),
        "miner": block.get("miner"),
        "gas_used": _hex_int(block.get("gasUsed")),
        "gas_limit": _hex_int(block.get("gasLimit")),
        "base_fee_per_gas": _hex_int(block.get("baseFeePerGas")),
        "tx_count": len(block.get("transactions") or []),
        "size": _hex_int(block.get("size")),
    }
    if full:
        out["transactions"] = block.get("transactions")
    return out


def _trim_tx(tx):
    if not isinstance(tx, dict):
        return tx
    return {
        "hash": tx.get("hash"),
        "block_number": _hex_int(tx.get("blockNumber")),
        "tx_index": _hex_int(tx.get("transactionIndex")),
        "from": tx.get("from"),
        "to": tx.get("to"),
        "value_wei": str(_hex_int(tx.get("value")) or 0),
        "value_pol": _wei_to_pol(_hex_int(tx.get("value")) or 0),
        "gas": _hex_int(tx.get("gas")),
        "gas_price": _hex_int(tx.get("gasPrice")),
        "max_fee_per_gas": _hex_int(tx.get("maxFeePerGas")),
        "max_priority_fee_per_gas": _hex_int(tx.get("maxPriorityFeePerGas")),
        "nonce": _hex_int(tx.get("nonce")),
        "type": _hex_int(tx.get("type")),
        "chain_id": _hex_int(tx.get("chainId")),
        "input_selector": (tx.get("input") or "0x")[:10],
    }
