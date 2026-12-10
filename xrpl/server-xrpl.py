"""
Manteclaw x402 service — XRPL settlement variant (app entrypoint).

Shared config, helpers and the endpoint registry live in xrpl_lib.py;
the generated XRPL catalog lives in catalog_a.py / catalog_b.py /
catalog_c.py (imported below so their @endpoint registrations run).
See README.md and MAINNET.md.
"""
import os

from fastapi import FastAPI
from fastapi.responses import JSONResponse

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
            "endpoints": len(REGISTRY), "catalog": "/.well-known/x402", "health": "/health"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
