"""
Manteclaw x402 service — Cardano settlement variant (shared library).

Config, the endpoint registry, upstream data helpers (Koios, CoinGecko,
DeFiLlama, DexScreener) and the ADA-native price table. Catalog prices
are fixed in ADA per tier (1.2 / 2 / 4 / 8 ADA); the live ADA/USD feed
is used only to derive the optional USDM accept amounts and for
health/status display.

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

# ===== ADA-native price tiers (fixed lovelace, no live conversion) =====
#
# Prices are fixed in ADA per tier so the per-call amount a buyer pays
# never swings with the ADA/USD conversion rate (Alex's direction,
# Dec 10, 2026 — the catalog was USD-denominated before). Every tier
# clears the ~1 ADA min-UTxO by construction; the floor is still
# asserted defensively in lovelace_for_ada.

TIER_LOVELACE = {"T1": 1_200_000, "T2": 2_000_000,
                 "T3": 4_000_000, "T4": 8_000_000}
assert min(TIER_LOVELACE.values()) >= 1_000_000  # min-UTxO floor


def endpoint(path, name, description, ada):
    """Register a paid endpoint. `ada` is the fixed ADA price (float);
    routes use the ADA tiers 1.2 / 2 / 4 / 8 ADA — see TIER_LOVELACE."""
    def deco(fn):
        REGISTRY.append({"path": path, "name": name,
                         "description": description,
                         "ada": float(ada), "handler": fn})
        return fn
    return deco


def tier_of(ada: float) -> str:
    """Tier derived from the ADA amount (the tier table is the source
    of truth — lovelace_for_ada keys off this)."""
    if ada >= 8:
        return "T4"
    if ada >= 4:
        return "T3"
    if ada >= 2:
        return "T2"
    return "T1"


# ===== generic upstream helpers =====

async def _get_json(url, params=None):
    """GET a public JSON API. Returns the parsed body, or an error dict."""
    try:
        r = await http_client.get(url, params=params)
        if r.status_code != 200:
            return {"error": f"upstream HTTP {r.status_code}", "url": url}
        try:
            return r.json()
        except Exception:
            return {"error": "upstream returned non-JSON", "url": url}
    except Exception as e:
        return {"error": str(e)[:200], "url": url}


async def _post_json(url, body):
    """POST JSON to a public API. Returns the parsed body, or an error dict."""
    try:
        r = await http_client.post(url, json=body)
        if r.status_code != 200:
            return {"error": f"upstream HTTP {r.status_code}", "url": url}
        try:
            return r.json()
        except Exception:
            return {"error": "upstream returned non-JSON", "url": url}
    except Exception as e:
        return {"error": str(e)[:200], "url": url}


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
            return {"error": str(data["error"])[:200], "url": url}
    return data


# ===== live ADA/USD price (USDM derivation + display only) =====
#
# ADA prices are fixed in the tier table above — the live feed never
# touches the lovelace amounts. The feed exists so the optional USDM
# accept can be derived from the ADA tier (USDM amount ≈ ADA × rate)
# and so /health and /status can display the current rate. The x402
# SDK's amount handling is synchronous, so the price lives in a
# module-level cache refreshed by an async background task (server
# startup) and opportunistically by paid handlers. EMERGENCY_SEED_USD
# is used only if no fetch has ever succeeded; it only skews the
# derived USDM amount during a total feed outage, never the ADA price.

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
        r = _sync_client.get(CG_BASE + "/simple/price",
                             params={"ids": "cardano", "vs_currencies": "usd"})
        if r.status_code == 200:
            usd = r.json().get("cardano", {}).get("usd")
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
        r = _sync_client.get(DS_BASE + "/latest/dex/search",
                             params={"q": "USDM ADA"})
        if r.status_code == 200:
            pairs = (r.json() or {}).get("pairs") or []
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
    """Fixed ADA price -> lovelace requirement, straight from the tier
    table. No live conversion: the amount is identical at any ADA/USD
    rate. The 1 ADA min-UTxO floor is asserted defensively even though
    every tier clears it by construction."""
    lovelace = TIER_LOVELACE[tier_of(ada)]
    assert lovelace >= 1_000_000, "tier table fell below min-UTxO floor"
    return lovelace


def usdm_for_ada(ada: float) -> str:
    """ADA price -> USDM atomic amount string (6 decimals), DERIVED from
    the ADA tier at the live ADA/USD rate: round(ada × rate × 1e6).
    USDM is a USD stablecoin, so this leg necessarily tracks the rate;
    the ADA leg never does."""
    return str(int(round(ada * ada_price_usd_sync() * (10 ** USDM_DECIMALS))))


def usdcx_for_ada(ada: float) -> str:
    """ADA price -> USDCx atomic amount string (6 decimals), DERIVED
    from the ADA tier at the live ADA/USD rate exactly like
    usdm_for_ada: round(ada × rate × 1e6). USDCx is a USD stablecoin
    (USDC-backed 1:1), so this leg tracks the rate; the ADA leg never
    does."""
    return str(int(round(ada * ada_price_usd_sync() * (10 ** USDCX_DECIMALS))))
