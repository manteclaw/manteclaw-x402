"""
Manteclaw x402 service — XRPL settlement variant (app entrypoint).

Shared config, helpers and the endpoint registry live in xrpl_lib.py;
the generated XRPL catalog lives in catalog_a.py / catalog_b.py /
catalog_c.py (imported below so their @endpoint registrations run).
See README.md and MAINNET.md.
"""
import html as _html
import os

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

from xrpl_lib import (REGISTRY, endpoint, http_client, _get_json, _xrpl_rpc,
                      NETWORK, IS_MAINNET, FACILITATOR_URL, RPC_URL, INCLUDE_RLUSD,
                      PUBLIC_BASE_URL, RLUSD_HEX, RLUSD_ISSUER, PAY_TO)
from x402_xrpl.server import require_payment, RequireX402PaymentOption

app = FastAPI(title="Manteclaw x402 — XRPL", version="1.0.0")


# ===== service + XRPL-native endpoints =====

@endpoint('/status', 'Service Status', 'Status of this XRPL x402 service: network, payTo, endpoint count.', '2000', '0.005')
async def service_status():
    return {"status": "online", "service": "manteclaw-x402-xrpl", "network": NETWORK,
            "pay_to": PAY_TO, "endpoints": len(REGISTRY),
            "assets": ["XRP"] + (["RLUSD"] if INCLUDE_RLUSD else []),
            "facilitator": FACILITATOR_URL}

@endpoint('/tools', 'Endpoint List', 'Full list of paid endpoints on this service with XRP prices.', '2000', '0.005')
async def tools_list():
    return {"tools": [{"name": e["name"], "endpoint": e["path"],
                       "price_drops": e["drops"], "price_xrp": int(e["drops"]) / 1_000_000}
                      for e in REGISTRY],
            "network": NETWORK, "pay_to": PAY_TO}

@endpoint('/xrpl/ledger', 'XRPL Latest Ledger', 'Latest validated ledger header from the XRP Ledger (index, hash, close time, txn count).', '3000', '0.005')
async def xrpl_ledger():
    res = await _xrpl_rpc("ledger", {"ledger_index": "validated"})
    led = res.get("ledger", {}) if isinstance(res, dict) else {}
    return {"ledger_index": led.get("ledger_index"), "ledger_hash": led.get("ledger_hash"),
            "close_time_iso": led.get("close_time_iso"), "txn_count": led.get("txn_count"),
            "total_coins": led.get("total_coins")}

@endpoint('/xrpl/server-info', 'XRPL Server Info', 'XRPL network server info: validated ledger, load, IO latency.', '3000', '0.005')
async def xrpl_server_info():
    res = await _xrpl_rpc("server_info", {})
    info = res.get("info", {}) if isinstance(res, dict) else {}
    vl = info.get("validated_ledger", {})
    return {"build_version": info.get("build_version"), "io_latency_ms": info.get("io_latency_ms"),
            "validated_ledger": {"age": vl.get("age"), "base_fee_xrp": vl.get("base_fee_xrp"),
                                 "hash": vl.get("hash"), "reserve_base_xrp": vl.get("reserve_base_xrp"),
                                 "seq": vl.get("seq")}}

@endpoint('/xrpl/fees', 'XRPL Fee Levels', 'Current XRPL fee levels (minimum / median / open-ledger) from the fee command.', '3000', '0.005')
async def xrpl_fees():
    res = await _xrpl_rpc("fee", {})
    if not isinstance(res, dict):
        return {"error": "bad upstream response"}
    return {"current_ledger_size": res.get("current_ledger_size"),
            "drops": res.get("drops"), "levels": res.get("levels"),
            "ledger_current_index": res.get("ledger_current_index")}

@endpoint('/xrpl/account', 'XRPL Account Info', 'Account info for an XRPL classic address: XRP balance, sequence, owner count. Query: address.', '3000', '0.005')
async def xrpl_account(address: str):
    res = await _xrpl_rpc("account_info", {"account": address, "ledger_index": "validated"})
    if not isinstance(res, dict):
        return {"error": "bad upstream response"}
    if res.get("error"):
        return {"error": res.get("error"), "address": address}
    ad = res.get("account_data", {})
    bal_drops = ad.get("Balance")
    return {"address": address,
            "balance_drops": bal_drops,
            "balance_xrp": (int(bal_drops) / 1_000_000) if bal_drops is not None else None,
            "sequence": ad.get("Sequence"), "owner_count": ad.get("OwnerCount"),
            "flags": ad.get("Flags")}

@endpoint('/xrpl/price', 'XRP Price', 'Live XRP/USD price, 24h change and market cap (CoinGecko).', '3000', '0.005')
async def xrpl_price():
    data = await _get_json("https://api.coingecko.com/api/v3/simple/price",
                           params={"ids": "ripple", "vs_currencies": "usd",
                                   "include_24hr_change": "true", "include_market_cap": "true"})
    r = data.get("ripple", {}) if isinstance(data, dict) else {}
    return {"asset": "XRP", "usd": r.get("usd"), "usd_24h_change": r.get("usd_24h_change"),
            "usd_market_cap": r.get("usd_market_cap")}

@endpoint('/xrpl/rlusd', 'RLUSD Info', 'RLUSD on XRPL: official issuer, currency code, and how payments in RLUSD work on this service.', '3000', '0.005')
async def xrpl_rlusd():
    return {"asset": "RLUSD", "issuer": RLUSD_ISSUER, "currency_hex": RLUSD_HEX,
            "network": "xrpl:0",
            "accepted_on_this_service": INCLUDE_RLUSD,
            "note": "RLUSD is an issued token: the receiving account needs a trust line to the issuer (0.2 XRP owner reserve). This service enables RLUSD accepts only after that trust line is set."}

# ===== DexScreener handlers ported from server-v5.py =====

@endpoint("/tokens/price", "Token Live Price", "Live USD price of an EVM token from DEX pairs (DexScreener). Query: address.", "5000", "0.01")
async def token_live_price(address: str):
    pairs = await _dex_pairs_for_token(_checksum(address))
    if isinstance(pairs, dict):
        return pairs
    best = _best_pair(pairs)
    return {
        "token": _checksum(address),
        "price_usd": best.get("priceUsd"),
        "price_native": best.get("priceNative"),
        "pair": best.get("pairAddress"),
        "dex": best.get("dexId"),
        "chain": best.get("chainId"),
        "url": best.get("url"),
        "price_change": best.get("priceChange"),
        "network": "base",
    }

@endpoint("/tokens/pairs", "Token Pairs", "All DEX pairs for an EVM token, trimmed to the fields that matter. Query: address.", "5000", "0.01")
async def token_pairs(address: str):
    pairs = await _dex_pairs_for_token(_checksum(address))
    if isinstance(pairs, dict):
        return pairs
    return {
        "token": _checksum(address),
        "pair_count": len(pairs),
        "pairs": [_trim_pair(p) for p in pairs[:20]],
        "network": "base",
    }

@endpoint("/tokens/market", "Token Market Data", "Market cap, FDV, volume and liquidity for an EVM token from its best DEX pair. Query: address.", "5000", "0.01")
async def token_market(address: str):
    pairs = await _dex_pairs_for_token(_checksum(address))
    if isinstance(pairs, dict):
        return pairs
    best = _best_pair(pairs)
    return {
        "token": _checksum(address),
        "symbol": (best.get("baseToken") or {}).get("symbol"),
        "price_usd": best.get("priceUsd"),
        "market_cap": best.get("marketCap"),
        "fdv": best.get("fdv"),
        "liquidity_usd": (best.get("liquidity") or {}).get("usd"),
        "volume_24h": (best.get("volume") or {}).get("h24"),
        "volume_6h": (best.get("volume") or {}).get("h6"),
        "volume_1h": (best.get("volume") or {}).get("h1"),
        "pair": best.get("pairAddress"),
        "dex": best.get("dexId"),
        "network": "base",
    }

@endpoint("/tokens/txns", "Token Transaction Counts", "Buy/sell transaction counts (5m/1h/6h/24h) for an EVM token. Query: address.", "5000", "0.01")
async def token_txns(address: str):
    pairs = await _dex_pairs_for_token(_checksum(address))
    if isinstance(pairs, dict):
        return pairs
    best = _best_pair(pairs)
    return {
        "token": _checksum(address),
        "pair": best.get("pairAddress"),
        "dex": best.get("dexId"),
        "txns": best.get("txns"),
        "volume": best.get("volume"),
        "network": "base",
    }

@endpoint("/tokens/liquidity", "Token Liquidity", "Liquidity depth for an EVM token across its DEX pairs. Query: address.", "5000", "0.01")
async def token_liquidity(address: str):
    pairs = await _dex_pairs_for_token(_checksum(address))
    if isinstance(pairs, dict):
        return pairs
    return {
        "token": _checksum(address),
        "pairs": [
            {
                "pair": p.get("pairAddress"),
                "dex": p.get("dexId"),
                "liquidity_usd": (p.get("liquidity") or {}).get("usd"),
                "liquidity_base": (p.get("liquidity") or {}).get("base"),
                "liquidity_quote": (p.get("liquidity") or {}).get("quote"),
            }
            for p in pairs[:20]
        ],
        "network": "base",
    }

@endpoint("/tokens/price-change", "Token Price Change", "Price change percentages (5m/1h/6h/24h) for an EVM token. Query: address.", "5000", "0.01")
async def token_price_change(address: str):
    pairs = await _dex_pairs_for_token(_checksum(address))
    if isinstance(pairs, dict):
        return pairs
    best = _best_pair(pairs)
    return {
        "token": _checksum(address),
        "price_usd": best.get("priceUsd"),
        "price_change": best.get("priceChange"),
        "pair": best.get("pairAddress"),
        "dex": best.get("dexId"),
        "network": "base",
    }

@endpoint("/tokens/search", "Token Search", "Search DexScreener for tokens and pairs by name, symbol or address. Query: query.", "5000", "0.01")
async def token_search(query: str):
    data = await _get_json(f"{DEXSCREENER}/latest/dex/search", params={"q": query})
    if isinstance(data, dict) and "error" in data:
        return data
    pairs = (data or {}).get("pairs") or []
    return {"query": query, "pair_count": len(pairs), "pairs": [_trim_pair(p) for p in pairs[:20]]}

@endpoint("/tokens/trending", "Trending Tokens", "Currently trending tokens from DexScreener boosts and profiles.", "4000", "0.01")
async def token_trending():
    data = await _get_json(f"{DEXSCREENER}/token-boosts/top/v1")
    if isinstance(data, dict) and "error" in data:
        return data
    items = data if isinstance(data, list) else []
    return {"count": len(items), "tokens": items[:20]}

@endpoint("/tokens/new", "New Token Profiles", "Latest token profiles listed on DexScreener.", "4000", "0.01")
async def token_new():
    data = await _get_json(f"{DEXSCREENER}/token-profiles/latest/v1")
    if isinstance(data, dict) and "error" in data:
        return data
    items = data if isinstance(data, list) else []
    return {"count": len(items), "tokens": items[:20]}

@endpoint("/tokens/boosts", "Token Boosts", "Latest boosted tokens on DexScreener.", "4000", "0.01")
async def token_boosts():
    data = await _get_json(f"{DEXSCREENER}/token-boosts/latest/v1")
    if isinstance(data, dict) and "error" in data:
        return data
    items = data if isinstance(data, list) else []
    return {"count": len(items), "tokens": items[:20]}

@endpoint("/dex/pair", "DEX Pair Detail", "Full detail for one DEX pair. Query: chain, pair.", "5000", "0.01")
async def dex_pair(chain: str, pair: str):
    data = await _get_json(f"{DEXSCREENER}/latest/dex/pairs/{chain}/{_checksum(pair)}")
    if isinstance(data, dict) and "error" in data:
        return data
    pairs = (data or {}).get("pairs") or []
    if not pairs:
        return {"error": "pair not found", "chain": chain, "pair": pair}
    return {"chain": chain, "pair": _trim_pair(pairs[0]), "network": "base"}

@endpoint("/dex/search", "DEX Search", "Search DexScreener pairs by query string. Query: query.", "5000", "0.01")
async def dex_search(query: str):
    data = await _get_json(f"{DEXSCREENER}/latest/dex/search", params={"q": query})
    if isinstance(data, dict) and "error" in data:
        return data
    pairs = (data or {}).get("pairs") or []
    return {"query": query, "pair_count": len(pairs), "pairs": [_trim_pair(p) for p in pairs[:20]]}

@endpoint("/dex/profiles/latest", "Latest DEX Profiles", "Latest token profiles across DEXes.", "4000", "0.01")
async def dex_latest_profiles():
    data = await _get_json(f"{DEXSCREENER}/token-profiles/latest/v1")
    if isinstance(data, dict) and "error" in data:
        return data
    items = data if isinstance(data, list) else []
    return {"count": len(items), "tokens": items[:20]}

@endpoint("/dex/boosts/latest", "Latest DEX Boosts", "Latest token boosts across DEXes.", "4000", "0.01")
async def dex_latest_boosts():
    data = await _get_json(f"{DEXSCREENER}/token-boosts/latest/v1")
    if isinstance(data, dict) and "error" in data:
        return data
    items = data if isinstance(data, list) else []
    return {"count": len(items), "tokens": items[:20]}

@endpoint("/dex/volume", "DEX Volume Overview", "Aggregate DEX volume overview from DexScreener.", "5000", "0.01")
async def dex_volume():
    data = await _get_json(f"{LLAMA}/overview/dexs")
    if isinstance(data, dict) and "error" in data:
        return data
    protocols = (data or {}).get("protocols") or []
    top = sorted(protocols, key=lambda x: float(x.get("total24h") or 0), reverse=True)[:10]
    total = sum(float(x.get("total24h") or 0) for x in protocols)
    return {
        "total_24h_usd": total,
        "top_dexs": [
            {"name": x.get("name"), "volume_24h_usd": x.get("total24h"), "volume_7d_usd": x.get("total7d")}
            for x in top
        ],
    }

# ===== generated catalog (210 total endpoints) =====

import catalog_a  # noqa: E402,F401
import catalog_b  # noqa: E402,F401
import catalog_c  # noqa: E402,F401

# ===== routes, payment middleware, discovery, health =====

for _e in REGISTRY:
    app.get(_e["path"])(_e["handler"])

for _e in REGISTRY:
    _options = None
    if INCLUDE_RLUSD:
        _options = [
            RequireX402PaymentOption(asset="XRP", amount=_e["drops"]),
            RequireX402PaymentOption(asset=RLUSD_HEX, amount=_e["rlusd"], issuer=RLUSD_ISSUER),
        ]
    app.middleware("http")(
        require_payment(
            path=_e["path"],
            price=_e["drops"],
            pay_to_address=PAY_TO,
            network=NETWORK,
            asset="XRP",
            facilitator_url=FACILITATOR_URL,
            source_tag=804681468,
            payment_options=_options,
            resource=f"manteclaw-x402-xrpl:{_e['path']}",
            description=_e["description"],
        )
    )


def _catalog():
    resources = []
    for e in REGISTRY:
        accepts = [{"scheme": "exact", "network": NETWORK, "asset": "XRP",
                    "amount": e["drops"], "payTo": PAY_TO}]
        if INCLUDE_RLUSD:
            accepts.append({"scheme": "exact", "network": NETWORK, "asset": RLUSD_HEX,
                            "amount": e["rlusd"], "payTo": PAY_TO,
                            "extra": {"issuer": RLUSD_ISSUER, "name": "RLUSD"}})
        resources.append({
            "url": PUBLIC_BASE_URL + e["path"],
            "name": e["name"],
            "description": e["description"],
            "mimeType": "application/json",
            "accepts": accepts,
        })
    return {
        "name": "Manteclaw Agent Services (XRPL)",
        "description": "Pay-per-call data APIs settled in XRP on the XRP Ledger via x402: XRPL network data, EVM token and DEX market data (DexScreener). RLUSD accepted on every route once enabled.",
        "version": "1.0.0",
        "wallet": PAY_TO,
        "network": NETWORK,
        "x402Version": 2,
        "resources": resources,
    }


@app.get("/.well-known/x402")
async def well_known_x402():
    return _catalog()


@app.get("/.well-known/x402.json")
async def well_known_x402_json():
    return _catalog()


@app.get("/health")
async def health():
    return {"status": "ok", "service": "manteclaw-x402-xrpl", "network": NETWORK,
            "pay_to": PAY_TO, "endpoints": len(REGISTRY)}


@app.get("/")
async def root():
    return {"service": "manteclaw-x402-xrpl", "network": NETWORK, "pay_to": PAY_TO,
            "endpoints": len(REGISTRY), "catalog": "/.well-known/x402",
            "catalog_page": "/catalog", "health": "/health",
            "sister_catalogs": [
                {"chain": "Base", "catalog": "https://manteclaw-x402.fly.dev/catalog",
                 "assets": ["USDC", "EURC", "AUSD", "frxUSD", "USDT", "DAI", "GHO", "USDe"]},
                {"chain": "Solana", "catalog": "https://manteclaw-x402-solana.fly.dev/catalog",
                 "assets": ["USDC", "EURC", "USDT", "PYUSD", "USDe", "frxUSD"]},
            ]}


# ===== /catalog — the public shareable catalog page =====
# Mirrors the Base (server-v5.py) and Solana (server-solana.py) services,
# which serve an HTML catalog page at /catalog. Theirs is a static export;
# this one is rendered from REGISTRY at startup, so the page can never
# drift from the endpoints and prices the server actually serves.

_GROUP_LABELS = {
    "status": "Service", "tools": "Service", "xrpl": "XRPL Core",
    "ledger": "Ledger", "ledger-entry": "Ledger Entries",
    "account": "Accounts", "tx": "Transactions", "book": "Order Books",
    "amm": "AMM Pools", "paths": "Payment Paths", "nft": "NFTs",
    "tokens-xrpl": "XRPL Tokens", "xrpl-dex": "XRPL DEX",
    "issuers": "Issuers", "network": "Network", "scan": "Ledger Scans",
    "market": "Market Data", "tokens": "Token Market Data",
    "dex": "DEX Market Data", "util": "Utilities",
    "premium": "Premium Reports",
}
_GROUP_ORDER = ["Service", "XRPL Core", "Ledger", "Ledger Entries", "Accounts",
                "Transactions", "Order Books", "AMM Pools", "Payment Paths",
                "NFTs", "XRPL Tokens", "XRPL DEX", "Issuers", "Network",
                "Ledger Scans", "Market Data", "Token Market Data",
                "DEX Market Data", "Utilities", "Premium Reports"]


def _group_of(path):
    seg = path.strip("/").split("/")[0] if path.strip("/") else ""
    return _GROUP_LABELS.get(seg, seg.replace("-", " ").title())


def _xrp_str(drops):
    s = f"{int(drops) / 1_000_000:.6f}".rstrip("0").rstrip(".")
    return s or "0"


def _is_premium(e):
    return e["path"].startswith("/premium/") or int(e["drops"]) >= 100000


_CATALOG_PAGE_CACHE = None


def _catalog_page():
    global _CATALOG_PAGE_CACHE
    if _CATALOG_PAGE_CACHE is not None:
        return _CATALOG_PAGE_CACHE

    esc = _html.escape
    base = PUBLIC_BASE_URL.rstrip("/")
    total = len(REGISTRY)
    premium = [e for e in REGISTRY if _is_premium(e)]
    standard = [e for e in REGISTRY if not _is_premium(e)]
    std_xrp = sorted({_xrp_str(e["drops"]) for e in standard}, key=float)
    std_rlusd = sorted({e["rlusd"] for e in standard}, key=float)

    groups = {}
    for e in REGISTRY:
        groups.setdefault(_group_of(e["path"]), []).append(e)
    ordered_groups = [g for g in _GROUP_ORDER if g in groups]
    ordered_groups += [g for g in groups if g not in ordered_groups]

    # --- endpoint cards (server-rendered, in group order) ---
    cards = []
    for g in ordered_groups:
        for e in sorted(groups[g], key=lambda x: x["path"]):
            prem = _is_premium(e)
            search_text = esc((e["name"] + " " + e["path"] + " " + e["description"]).lower(), quote=True)
            cards.append(
                f'<article class="card{" premium" if prem else ""}" '
                f'data-group="{esc(g, quote=True)}" data-drops="{int(e["drops"])}" '
                f'data-tier="{"premium" if prem else "standard"}" data-search="{search_text}">'
                f'<div class="card-top"><h3>{esc(e["name"])}</h3>'
                f'{"<span class=\"tag-premium\">Premium</span>" if prem else ""}</div>'
                f'<p class="path mono">{esc(base + e["path"])}</p>'
                f'<p class="desc">{esc(e["description"])}</p>'
                f'<p class="prices"><span class="price">{_xrp_str(e["drops"])} XRP</span>'
                + (f'<span class="price alt">{esc(e["rlusd"])} RLUSD</span>' if INCLUDE_RLUSD else "")
                + "</p></article>"
            )

    pills = ['<button type="button" class="pill active" data-pill="all">All categories</button>']
    for g in ordered_groups:
        pills.append(
            f'<button type="button" class="pill" data-pill="{esc(g, quote=True)}">'
            f'{esc(g)} <span class="pill-n">{len(groups[g])}</span></button>'
        )

    inside = "".join(
        f'<li><strong>{esc(g)}</strong> — {len(groups[g])} endpoint{"s" if len(groups[g]) != 1 else ""}</li>'
        for g in ordered_groups
    )

    first_paths = ["/xrpl/ledger", "/xrpl/price", "/tokens/trending", "/premium/network-report"]
    by_path = {e["path"]: e for e in REGISTRY}
    first_calls = ""
    for p in first_paths:
        e = by_path.get(p)
        if e:
            first_calls += (
                f'<div class="pick"><p class="path mono">{esc(base + e["path"])}</p>'
                f'<p><strong>{esc(e["name"])}</strong> — {esc(e["description"])}</p>'
                f'<p class="prices"><span class="price">{_xrp_str(e["drops"])} XRP</span>'
                + (f'<span class="price alt">{esc(e["rlusd"])} RLUSD</span>' if INCLUDE_RLUSD else "")
                + "</p></div>"
            )

    # A real 402 for /xrpl/ledger, built from the live registry entry.
    led = by_path.get("/xrpl/ledger")
    accepts = []
    if led:
        accepts.append(
            '    {"scheme": "exact", "network": "' + NETWORK + '", "amount": "' + led["drops"]
            + '", "asset": "XRP",\n     "payTo": "' + PAY_TO + '", "maxTimeoutSeconds": 600}'
        )
        if INCLUDE_RLUSD:
            accepts.append(
                '    {"scheme": "exact", "network": "' + NETWORK + '", "amount": "' + led["rlusd"]
                + '", "asset": "' + RLUSD_HEX + '",\n     "payTo": "' + PAY_TO
                + '", "maxTimeoutSeconds": 600, "extra": {"issuer": "' + RLUSD_ISSUER + '"}}'
            )
    example_402 = (
        '{\n  "x402Version": 2,\n  "resource": {"url": "manteclaw-x402-xrpl:/xrpl/ledger",\n'
        '    "description": "Latest validated ledger header from the XRP Ledger (index, hash, close time, txn count).",\n'
        '    "mimeType": "application/json"},\n  "accepts": [\n'
        + ",\n".join(accepts)
        + '\n  ],\n  "error": "PAYMENT-SIGNATURE header is required"\n}'
    )

    rlusd_panel = ""
    if INCLUDE_RLUSD:
        rlusd_panel = (
            '<div class="panel"><h3>RLUSD</h3>'
            "<p>Ripple's regulated dollar stablecoin on XRPL. Every endpoint also quotes an "
            "RLUSD amount — standard calls run " + esc(std_rlusd[0]) + "–" + esc(std_rlusd[-1])
            + " RLUSD, premium reports " + esc(premium[0]["rlusd"]) + " RLUSD.</p>"
            '<p class="mono small">Issuer ' + esc(RLUSD_ISSUER) + "</p></div>"
        )

    page = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
<meta name="color-scheme" content="light dark" />
<meta name="description" content="Manteclaw x402 XRPL Catalog — __TOTAL__ pay-per-call endpoints on the XRP Ledger: XRPL network data, ledger entries, accounts, order books, AMM pools, NFTs and EVM token / DEX market data. Pay per call in XRP or RLUSD via x402. No API key, no subscription." />
<meta property="og:title" content="Manteclaw x402 XRPL Catalog" />
<meta property="og:description" content="__TOTAL__ live x402 endpoints on the XRP Ledger (xrpl:0), priced per call in XRP or RLUSD." />
<meta property="og:type" content="website" />
<meta property="og:site_name" content="Manteclaw" />
<link rel="icon" href="data:," />
<title>Manteclaw x402 XRPL Catalog</title>
<link rel="preconnect" href="https://fonts.googleapis.com" />
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
<link href="https://fonts.googleapis.com/css2?family=Public+Sans:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;700&display=swap" rel="stylesheet" />
<style>
  :root{
    --bg:#F5F6F8; --surface:#FFFFFF; --surface-2:#ECEFF4; --ink:#0C1322;
    --muted:#45566C; --faint:#6B7B90; --line:#D8DEE8; --accent:#0052FF;
    --accent-hover:#0043D1; --on-accent:#FFFFFF; --price-bg:#E4F5EA; --price-ink:#0A6330;
    --navy:#081A45; --navy-2:#0B2563; --navy-ink:#FFFFFF; --navy-muted:#B9C9F2;
    --code-bg:#0A1120; --code-ink:#D7E3F8; --gold:#B8860B; --gold-bg:#FBF3D9; --gold-line:#E4C95B;
    --shadow:0 1px 2px rgba(12,19,34,.06),0 8px 24px -12px rgba(12,19,34,.18);
  }
  @media (prefers-color-scheme: dark){
    :root{
      --bg:#070B12; --surface:#0F1624; --surface-2:#182236; --ink:#EDF2FA;
      --muted:#A9B8CC; --faint:#8496AE; --line:#24314A; --accent:#5B8CFF;
      --accent-hover:#7BA3FF; --on-accent:#06122E; --price-bg:#10331F; --price-ink:#63D68F;
      --navy:#0A1E4E; --navy-2:#0E2A66; --navy-muted:#B9C9F2;
      --code-bg:#04070D; --code-ink:#D7E3F8; --gold:#E3B93E; --gold-bg:#2E2708; --gold-line:#8A6D1F;
      --shadow:0 1px 2px rgba(0,0,0,.4),0 8px 24px -12px rgba(0,0,0,.6);
    }
  }
  *{box-sizing:border-box}
  [hidden]{display:none !important}
  html{scroll-behavior:smooth}
  body{margin:0;background:var(--bg);color:var(--ink);
    font-family:"Public Sans",system-ui,-apple-system,"Segoe UI",sans-serif;
    font-size:16px;line-height:1.55;-webkit-font-smoothing:antialiased}
  .mono{font-family:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,monospace}
  .small{font-size:.82rem;word-break:break-all}
  a{color:var(--accent)} a:hover{color:var(--accent-hover)}
  :focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:4px}
  .wrap{max-width:1120px;margin:0 auto;padding:0 20px}
  .hero{background:var(--navy);color:var(--navy-ink);border-bottom:6px solid var(--accent)}
  .hero-inner{padding:44px 0 40px}
  .hero-top{display:flex;flex-wrap:wrap;align-items:center;gap:10px 14px;margin-bottom:26px}
  .brand{font-weight:800;font-size:1.05rem;letter-spacing:-.01em}
  .brand .dot{color:#6E97FF}
  .live{display:inline-flex;align-items:center;gap:7px;font-size:.8rem;font-weight:600;color:var(--navy-muted);
    border:1px solid rgba(255,255,255,.28);border-radius:999px;padding:5px 12px}
  .live i{width:8px;height:8px;border-radius:50%;background:#34D399;display:inline-block}
  .hero-top .spacer{flex:1}
  .hero-top a{color:#fff;font-size:.88rem;font-weight:600;text-decoration:none;border:1px solid rgba(255,255,255,.35);
    border-radius:8px;padding:8px 14px;display:inline-flex;align-items:center}
  .hero-top a:hover{background:rgba(255,255,255,.12);color:#fff}
  h1{font-size:clamp(2rem,5.2vw,3.3rem);line-height:1.06;letter-spacing:-.025em;margin:0 0 16px;font-weight:800;max-width:16ch}
  .hero p.lede{font-size:clamp(1.02rem,2vw,1.2rem);line-height:1.6;color:var(--navy-muted);max-width:62ch;margin:0 0 28px}
  .hero p.lede strong{color:#fff}
  .baseurl{display:flex;flex-wrap:wrap;gap:10px;align-items:stretch;margin-bottom:22px}
  .baseurl code{background:var(--code-bg);color:var(--code-ink);border:1px solid rgba(255,255,255,.16);
    border-radius:10px;padding:12px 16px;font-size:.95rem;display:flex;align-items:center;overflow-x:auto;white-space:nowrap;max-width:100%}
  .btn{appearance:none;border:0;cursor:pointer;font:inherit;font-weight:700;border-radius:10px;
    padding:10px 18px;display:inline-flex;align-items:center;gap:8px;text-decoration:none;font-size:.95rem}
  .btn-primary{background:var(--accent);color:var(--on-accent)}
  .btn-primary:hover{background:var(--accent-hover);color:var(--on-accent)}
  .payto{background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.22);border-radius:12px;
    padding:14px 18px;display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center}
  .payto .k{font-size:.78rem;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--navy-muted)}
  .payto code{font-size:.95rem;word-break:break-all}
  main section{padding:34px 0 6px}
  h2{font-size:1.55rem;letter-spacing:-.02em;margin:0 0 8px;font-weight:800}
  .sec-sub{color:var(--muted);max-width:68ch;margin:0 0 20px}
  .steps{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px;margin-bottom:18px}
  .step,.panel,.pick{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:16px 18px;box-shadow:var(--shadow)}
  .step h3,.panel h3{margin:0 0 6px;font-size:1rem}
  .step p,.panel p{margin:0;color:var(--muted)}
  .step .n{display:inline-flex;width:26px;height:26px;border-radius:50%;background:var(--accent);color:var(--on-accent);
    align-items:center;justify-content:center;font-weight:700;font-size:.85rem;margin-bottom:8px}
  pre.code{background:var(--code-bg);color:var(--code-ink);border-radius:12px;padding:16px 18px;overflow-x:auto;
    font-family:"JetBrains Mono",ui-monospace,Menlo,monospace;font-size:.8rem;line-height:1.5;margin:0 0 8px}
  .pay-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px}
  .inside{columns:2;column-gap:28px;margin:0;padding-left:20px;color:var(--muted)}
  .inside li{margin-bottom:5px;break-inside:avoid}
  .inside strong{color:var(--ink)}
  .picks{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px}
  .pick p{margin:0 0 6px;color:var(--muted)}
  .pick .path{color:var(--ink);overflow-wrap:anywhere}
  .controls{margin-bottom:12px}
  .controls .line1{display:flex;flex-wrap:wrap;gap:10px}
  .search{flex:1 1 280px;display:flex;align-items:center;gap:8px;background:var(--surface);border:1px solid var(--line);
    border-radius:10px;padding:0 12px}
  .search input{flex:1;border:0;background:transparent;color:var(--ink);font:inherit;padding:10px 0;min-width:0}
  .search input:focus{outline:none}
  .search:focus-within{outline:2px solid var(--accent);outline-offset:2px}
  select{background:var(--surface);color:var(--ink);border:1px solid var(--line);border-radius:10px;
    font:inherit;padding:10px 12px;min-height:2.25rem}
  .pills{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0 4px}
  .pill{appearance:none;cursor:pointer;font:inherit;font-size:.85rem;font-weight:600;border:1px solid var(--line);
    background:var(--surface);color:var(--muted);border-radius:999px;padding:6px 13px}
  .pill:hover{border-color:var(--accent);color:var(--ink)}
  .pill.active{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
  .pill .pill-n{opacity:.75;font-weight:500}
  .showing{color:var(--faint);font-size:.9rem;margin:10px 0 14px}
  .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:14px}
  .card{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:16px 18px;box-shadow:var(--shadow);
    display:flex;flex-direction:column;gap:7px;min-width:0}
  .card.premium{border-color:var(--gold-line);background:linear-gradient(180deg,var(--gold-bg),var(--surface) 55%)}
  .card-top{display:flex;align-items:flex-start;gap:10px}
  .card h3{margin:0;font-size:1rem;line-height:1.35;flex:1}
  .tag-premium{flex:none;font-size:.7rem;font-weight:800;letter-spacing:.05em;text-transform:uppercase;
    color:var(--gold);border:1px solid var(--gold-line);background:var(--gold-bg);border-radius:999px;padding:3px 9px}
  .card .path{font-size:.78rem;color:var(--accent);word-break:break-all;margin:0}
  .card .desc{margin:0;color:var(--muted);font-size:.92rem;flex:1}
  .prices{display:flex;flex-wrap:wrap;gap:8px;margin:2px 0 0}
  .price{background:var(--price-bg);color:var(--price-ink);font-weight:700;font-size:.85rem;border-radius:8px;padding:4px 10px}
  .price.alt{background:var(--surface-2);color:var(--ink)}
  .empty{border:1px dashed var(--line);border-radius:12px;padding:26px;text-align:center;color:var(--muted)}
  .share-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px}
  .linklist{list-style:none;margin:0;padding:0}
  .linklist li{margin-bottom:9px}
  .linklist a{font-weight:600;text-decoration:none}
  .linklist a span{display:block;font-weight:500;color:var(--faint);font-size:.85rem}
  dl.facts{margin:0}
  dl.facts>div{display:flex;gap:14px;padding:7px 0;border-bottom:1px solid var(--line)}
  dl.facts>div:last-child{border-bottom:0}
  dl.facts dt{flex:0 0 110px;font-weight:700;font-size:.88rem}
  dl.facts dd{margin:0;color:var(--muted);font-size:.92rem;word-break:break-all}
  footer{border-top:1px solid var(--line);margin-top:44px;padding:22px 0 34px;color:var(--faint);font-size:.88rem}
  footer .wrap{display:flex;flex-wrap:wrap;gap:6px 26px;justify-content:space-between}
  .toast{position:fixed;left:50%;bottom:22px;transform:translateX(-50%) translateY(20px);background:var(--ink);color:var(--bg);
    padding:10px 18px;border-radius:999px;font-size:.9rem;font-weight:600;opacity:0;pointer-events:none;transition:opacity .2s,transform .2s}
  .toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
  @media (max-width:640px){
    .inside{columns:1} .grid{grid-template-columns:1fr}
    .wrap{padding:0 16px}
    .hero-inner{padding:32px 0 30px}
    .baseurl{flex-direction:column}
    .baseurl code{white-space:normal;word-break:break-all;font-size:.88rem}
    .baseurl .btn{justify-content:center;min-height:44px}
    .payto{flex-direction:column;align-items:stretch;gap:10px}
    .payto .btn{justify-content:center;min-height:44px}
    .hero-top a{padding:11px 14px}
    pre.code{white-space:pre-wrap;overflow-wrap:anywhere;overflow-x:visible;font-size:.78rem;padding:14px}
    .controls .line1{gap:8px}
    .search{flex:1 1 100%}
    .search input{padding:11px 0}
    select{flex:1 1 140px;min-height:44px}
    .pill{min-height:44px;padding:10px 15px;font-size:.9rem;display:inline-flex;align-items:center;gap:5px}
    .card .path{font-size:.82rem}
    .card .desc{font-size:.95rem}
    dl.facts>div{flex-direction:column;gap:1px}
    dl.facts dt{flex:none}
    .toast{max-width:calc(100vw - 24px);text-align:center}
  }
</style>
</head>
<body>
<header class="hero">
  <div class="wrap hero-inner">
    <div class="hero-top">
      <span class="brand">Manteclaw<span class="dot">.</span></span>
      <span class="live"><i></i> Live on XRPL mainnet</span>
      <span class="spacer"></span>
      <a href="/.well-known/x402">JSON catalog</a>
      <a href="/health">Health</a>
    </div>
    <h1>XRPL data, pay per call.</h1>
    <p class="lede">__TOTAL__ pay-per-call APIs on the <strong>XRP Ledger</strong> — ledger data, accounts,
      order books, AMM pools, NFTs and token market data. Every call is priced in <strong>XRP</strong>__RLUSD_LEDE__,
      paid per request with the x402 protocol. <strong>No API key, no subscription.</strong></p>
    <div class="baseurl">
      <code class="mono" id="baseUrl">__BASE__</code>
      <button type="button" class="btn btn-primary" data-copy="__BASE__">Copy base URL</button>
    </div>
    <div class="payto">
      <span class="k">Payments to</span>
      <code class="mono">__PAYTO__</code>
      <button type="button" class="btn btn-primary" data-copy="__PAYTO__">Copy</button>
    </div>
  </div>
</header>
<main class="wrap">

  <section aria-labelledby="how-h">
    <h2 id="how-h">How paying per call works</h2>
    <p class="sec-sub">x402 is an open payment protocol: the price is in the HTTP exchange itself.
      No accounts, no keys, no monthly bill — you pay for exactly the calls you make.</p>
    <div class="steps">
      <div class="step"><span class="n">1</span><h3>Call any endpoint</h3>
        <p>Send a normal GET request to any URL in the catalog below.</p></div>
      <div class="step"><span class="n">2</span><h3>Get a 402 with the price</h3>
        <p>The server answers <span class="mono">402 Payment Required</span> with the exact amount and the wallet to pay.</p></div>
      <div class="step"><span class="n">3</span><h3>Pay and retry</h3>
        <p>Your x402 client signs an XRP__RLUSD_STEP__ payment, attaches it to the same request, and the data comes back — settled on the XRP Ledger.</p></div>
    </div>
    <pre class="code">__EXAMPLE402__</pre>
    <p class="sec-sub">A real 402 response from this server, for <span class="mono">GET /xrpl/ledger</span>.</p>
  </section>

  <section aria-labelledby="pay-h">
    <h2 id="pay-h">Ways to pay</h2>
    <p class="sec-sub">Two assets, one wallet. Prices are quoted per call in both.</p>
    <div class="pay-grid">
      <div class="panel"><h3>XRP</h3>
        <p>The native asset of the XRP Ledger. Standard calls run __STD_XRP__ XRP;
           the __N_PREMIUM__ premium reports are __PREM_XRP__ XRP each.</p></div>
      __RLUSD_PANEL__
    </div>
  </section>

  <section aria-labelledby="cat-h">
    <h2 id="cat-h">What&rsquo;s inside</h2>
    <p class="sec-sub">__TOTAL__ endpoints in __N_GROUPS__ groups — __N_STANDARD__ standard calls and
      __N_PREMIUM__ premium composite reports.</p>
    <ul class="inside">__INSIDE__</ul>
  </section>

  <section aria-labelledby="pick-h">
    <h2 id="pick-h">Good first calls</h2>
    <p class="sec-sub">A sensible way in: one live network read, one price, one market scan, one premium report.</p>
    <div class="picks">__FIRST_CALLS__</div>
  </section>

  <section aria-labelledby="exp-h" id="catalog">
    <h2 id="exp-h">Full catalog</h2>
    <p class="sec-sub">Every endpoint this server serves, rendered from the live registry — the same data as the
      <a href="/.well-known/x402">machine-readable catalog</a>, so the two can never disagree.</p>
    <div class="controls">
      <div class="line1">
        <label class="search">
          <input id="q" type="search" placeholder="Search endpoints — try &ldquo;amm&rdquo;, &ldquo;whale&rdquo;, &ldquo;nft&rdquo;, &ldquo;trust lines&rdquo;&hellip;" aria-label="Search endpoints" />
        </label>
        <select id="tierFilter" aria-label="Filter by price tier">
          <option value="all">All prices</option>
          <option value="standard">Standard only</option>
          <option value="premium">Premium only</option>
        </select>
        <select id="sortBy" aria-label="Sort endpoints">
          <option value="group">Sort: by category</option>
          <option value="price-asc">Sort: price, low to high</option>
          <option value="price-desc">Sort: price, high to low</option>
          <option value="az">Sort: name A&ndash;Z</option>
        </select>
      </div>
    </div>
    <div class="pills" id="pills" role="group" aria-label="Filter by category">__PILLS__</div>
    <p class="showing" id="showing" aria-live="polite"></p>
    <div class="grid" id="grid">__CARDS__</div>
    <div class="empty" id="empty" hidden>
      <strong>No endpoints match that search</strong><br />
      Try a shorter term — &ldquo;ledger&rdquo;, &ldquo;account&rdquo;, &ldquo;book&rdquo; — or clear the category and price filters.
    </div>
  </section>

  <section aria-labelledby="more-h">
    <h2 id="more-h">More Manteclaw x402 catalogs</h2>
    <p class="sec-sub">Manteclaw runs pay-per-call x402 catalogs on other chains too — pick the chain and assets that suit your wallet.</p>
    <div class="pay-grid">
      <div class="panel"><h3>Base</h3>
        <p>Pay-per-call APIs on Base. Pay in USDC, EURC, AUSD, frxUSD, USDT, DAI, GHO or USDe.</p>
        <p><a href="https://manteclaw-x402.fly.dev/catalog">View the Base catalog</a></p></div>
      <div class="panel"><h3>Solana</h3>
        <p>Pay-per-call APIs on Solana. Pay in USDC, EURC, USDT, PYUSD, USDe or frxUSD.</p>
        <p><a href="https://manteclaw-x402-solana.fly.dev/catalog">View the Solana catalog</a></p></div>
    </div>
  </section>

  <section aria-labelledby="share-h">
    <h2 id="share-h">Share it &amp; plug it in</h2>
    <p class="sec-sub">The live links developers and agent frameworks use to discover the service automatically.</p>
    <div class="share-grid">
      <div class="panel">
        <h3>Live links</h3>
        <ul class="linklist">
          <li><a href="/catalog">This catalog page <span>/catalog</span></a></li>
          <li><a href="/.well-known/x402">x402 discovery catalog <span>/.well-known/x402</span></a></li>
          <li><a href="/health">Health check <span>/health — free</span></a></li>
        </ul>
      </div>
      <dl class="facts panel">
        <div><dt>Network</dt><dd>XRP Ledger mainnet (__NETWORK__)</dd></div>
        <div><dt>Protocol</dt><dd>x402 v2 &middot; exact scheme</dd></div>
        <div><dt>Currency</dt><dd>XRP__RLUSD_FACT__</dd></div>
        <div><dt>Price range</dt><dd>__STD_XRP__ XRP standard &middot; __PREM_XRP__ XRP premium</dd></div>
        <div><dt>Payments to</dt><dd class="mono">__PAYTO__</dd></div>
      </dl>
    </div>
  </section>

</main>
<footer>
  <div class="wrap">
    <span><strong>Manteclaw</strong> &middot; x402 services on Base, Solana and XRPL</span>
    <span>This page is generated from the server&rsquo;s live endpoint registry — the
      <a href="/.well-known/x402">JSON catalog</a> is the machine-readable source of truth.</span>
  </div>
</footer>
<div class="toast" id="toast" role="status" aria-live="polite"></div>
<script>
(function(){
  var grid = document.getElementById('grid');
  var cards = Array.prototype.slice.call(grid.querySelectorAll('.card'));
  var q = document.getElementById('q');
  var tier = document.getElementById('tierFilter');
  var sortBy = document.getElementById('sortBy');
  var pills = document.getElementById('pills');
  var showing = document.getElementById('showing');
  var empty = document.getElementById('empty');
  var group = 'all';
  cards.forEach(function(c, i){ c.dataset.idx = i; });
  function apply(){
    var term = q.value.trim().toLowerCase();
    var visible = [];
    cards.forEach(function(c){
      var ok = (group === 'all' || c.dataset.group === group)
        && (tier.value === 'all' || c.dataset.tier === tier.value)
        && (!term || c.dataset.search.indexOf(term) !== -1);
      c.hidden = !ok;
      if (ok) visible.push(c);
    });
    var sorted = visible.slice();
    if (sortBy.value === 'price-asc') sorted.sort(function(a,b){ return a.dataset.drops - b.dataset.drops; });
    else if (sortBy.value === 'price-desc') sorted.sort(function(a,b){ return b.dataset.drops - a.dataset.drops; });
    else if (sortBy.value === 'az') sorted.sort(function(a,b){
      return a.querySelector('h3').textContent.localeCompare(b.querySelector('h3').textContent); });
    else sorted.sort(function(a,b){ return a.dataset.idx - b.dataset.idx; });
    sorted.forEach(function(c){ grid.appendChild(c); });
    showing.textContent = 'Showing ' + visible.length + ' of __TOTAL__ endpoints';
    empty.hidden = visible.length !== 0;
  }
  q.addEventListener('input', apply);
  tier.addEventListener('change', apply);
  sortBy.addEventListener('change', apply);
  pills.addEventListener('click', function(ev){
    var b = ev.target.closest('.pill');
    if (!b) return;
    pills.querySelectorAll('.pill').forEach(function(p){ p.classList.remove('active'); });
    b.classList.add('active');
    group = b.dataset.pill;
    apply();
  });
  apply();
  var toast = document.getElementById('toast');
  document.querySelectorAll('[data-copy]').forEach(function(btn){
    btn.addEventListener('click', function(){
      var done = function(){
        toast.textContent = 'Copied';
        toast.classList.add('show');
        setTimeout(function(){ toast.classList.remove('show'); }, 1600);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(btn.dataset.copy).then(done, done);
      } else { done(); }
    });
  });
})();
</script>
</body>
</html>
"""

    page = (
        page.replace("__TOTAL__", str(total))
        .replace("__BASE__", esc(base))
        .replace("__PAYTO__", esc(PAY_TO))
        .replace("__NETWORK__", esc(NETWORK))
        .replace("__RLUSD_LEDE__", " or <strong>RLUSD</strong>" if INCLUDE_RLUSD else "")
        .replace("__RLUSD_STEP__", " (or RLUSD)" if INCLUDE_RLUSD else "")
        .replace("__RLUSD_FACT__", " &middot; RLUSD" if INCLUDE_RLUSD else "")
        .replace("__RLUSD_PANEL__", rlusd_panel)
        .replace("__STD_XRP__", (std_xrp[0] + "–" + std_xrp[-1]) if len(std_xrp) > 1 else (std_xrp[0] if std_xrp else ""))
        .replace("__PREM_XRP__", _xrp_str(premium[0]["drops"]) if premium else "")
        .replace("__N_PREMIUM__", str(len(premium)))
        .replace("__N_STANDARD__", str(len(standard)))
        .replace("__N_GROUPS__", str(len(ordered_groups)))
        .replace("__INSIDE__", inside)
        .replace("__FIRST_CALLS__", first_calls)
        .replace("__EXAMPLE402__", esc(example_402))
        .replace("__PILLS__", "".join(pills))
        .replace("__CARDS__", "".join(cards))
    )
    _CATALOG_PAGE_CACHE = page
    return page


@app.get("/catalog", response_class=HTMLResponse)
async def catalog_page():
    """The shareable catalog page, like the Base and Solana services serve
    at /catalog. Free, no payment. Rendered from REGISTRY (see above)."""
    return _catalog_page()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
