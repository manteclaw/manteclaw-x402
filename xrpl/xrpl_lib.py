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
    try:
        r = await http_client.post(RPC_URL, json={"method": method, "params": [params]})
        data = r.json()
        return data.get("result", {"error": "no result", "raw": data})
    except Exception as e:
        return {"error": str(e)[:200]}
