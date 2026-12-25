"""
Manteclaw x402 service — Cardano variant, catalog B: Markets & DeFi.

76 paid endpoints: ADA & crypto markets (CoinGecko), Cardano DeFi
(DeFiLlama), Cardano DEX & tokens (DexScreener) and cross-chain market
data. Handlers are thin async adapters registered via @endpoint from
cardano_lib; upstream failures surface as {"error": ...} dicts.
"""
from cardano_lib import (endpoint, _get_json, _post_json, _cg, _llama,
                         _yields, _stables, _bridges, _ds, _rpc, _first,
                         USDM_ASSET, _flag_pair_sanity, _sane_ds_pairs,
                         _stablecoin_cg_guard_error)

# DexScreener addresses Cardano tokens by unit (policyId + assetNameHex
# concatenated, no separator). USDM_ASSET in cardano_lib is the dotted
# CIP-style form ("<policy>.<assetNameHex>"), which DexScreener returns
# no pairs for — verified live 2026-12-10: the dotted form returned []
# while the concatenated form returned pairs. Strip the dot for DS calls.
_USDM_UNIT = USDM_ASSET.replace(".", "")


def _err(data):
    return isinstance(data, dict) and "error" in data


def _pick(d, keys):
    if not isinstance(d, dict):
        return {}
    return {k: d.get(k) for k in keys if k in d}


_MARKET_KEYS = ("id", "symbol", "name", "image", "current_price",
                "market_cap", "market_cap_rank", "fully_diluted_valuation",
                "total_volume", "high_24h", "low_24h", "price_change_24h",
                "price_change_percentage_24h",
                "price_change_percentage_1h_in_currency",
                "price_change_percentage_24h_in_currency",
                "price_change_percentage_7d_in_currency",
                "price_change_percentage_30d_in_currency",
                "market_cap_change_24h", "market_cap_change_percentage_24h",
                "circulating_supply", "total_supply", "max_supply",
                "ath", "ath_change_percentage", "ath_date",
                "atl", "atl_change_percentage", "atl_date", "last_updated")


def _trim_market_rows(data):
    if _err(data):
        return data
    if not isinstance(data, list):
        return {"markets": []}
    rows = []
    for r in data:
        if not isinstance(r, dict):
            continue
        row = _pick(r, _MARKET_KEYS)
        guard = _stablecoin_cg_guard_error(r.get("id"),
                                           r.get("current_price"))
        if guard:
            row["current_price"] = None
            row["price_sanity"] = "rejected_out_of_band"
            row["rejected_price_usd"] = guard["rejected_price_usd"]
            row["sanity_band_usd"] = guard["sanity_band_usd"]
        sp = r.get("sparkline_in_7d")
        if isinstance(sp, dict) and isinstance(sp.get("price"), list):
            row["sparkline_in_7d"] = {"price": sp["price"]}
        rows.append(row)
    return {"markets": rows}


def _trim_coin_detail(data):
    if _err(data):
        return data
    if not isinstance(data, dict):
        return {"error": "unexpected upstream shape"}
    md = data.get("market_data") or {}
    guard = _stablecoin_cg_guard_error(
        data.get("id"),
        ((md.get("current_price") or {}).get("usd")
         if isinstance(md.get("current_price"), dict) else None))
    if guard:
        return guard
    out = _pick(data, ("id", "symbol", "name", "market_cap_rank",
                       "genesis_date", "last_updated"))
    out["market_data"] = data.get("market_data")
    out["community_data"] = data.get("community_data")
    out["developer_data"] = data.get("developer_data")
    desc = data.get("description")
    if isinstance(desc, dict) and isinstance(desc.get("en"), str):
        out["description_en"] = desc["en"][:500]
    return out


def _trim_chart(data, series=("prices", "market_caps", "total_volumes"),
                cap=500):
    if _err(data):
        return data
    if not isinstance(data, dict):
        return {"error": "unexpected upstream shape"}
    out = {}
    for k in series:
        v = data.get(k)
        out[k] = v[-cap:] if isinstance(v, list) else []
    return out


def _trim_pair(p):
    if not isinstance(p, dict):
        return {}
    return _flag_pair_sanity(_pick(
        p, ("chainId", "dexId", "pairAddress", "url", "baseToken",
            "quoteToken", "priceUsd", "priceNative", "txns",
            "volume", "priceChange", "liquidity", "fdv",
            "marketCap", "pairCreatedAt", "info", "labels")), p)


def _trim_pairs(data, cap=20):
    if _err(data):
        return data
    pairs = data.get("pairs") if isinstance(data, dict) else data
    if not isinstance(pairs, list):
        return {"pairs": []}
    return {"pairs": [_trim_pair(p) for p in pairs[:cap]
                      if isinstance(p, dict)]}


def _best_pair(pairs):
    best, best_liq = None, -1.0
    for p in pairs:
        if not isinstance(p, dict):
            continue
        liq = p.get("liquidity")
        try:
            v = float(liq.get("usd") or 0) if isinstance(liq, dict) else 0.0
        except (TypeError, ValueError):
            v = 0.0
        if v > best_liq:
            best, best_liq = p, v
    return best


def _overview_trim(data, chart_points=90, proto_cap=15):
    """Shared trimming for DeFiLlama /overview/dexs and /overview/fees."""
    if _err(data):
        return data
    if not isinstance(data, dict):
        return {"error": "unexpected upstream shape"}
    out = _pick(data, ("total24h", "total48hto24h", "total7d",
                       "total14dto7d", "total30d", "total60dto30d",
                       "change_1d", "change_7d", "change_1m",
                       "totalAllTime"))
    chart = data.get("totalDataChart")
    if isinstance(chart, list):
        out["totalDataChart"] = chart[-chart_points:]
    protos = data.get("protocols")
    if isinstance(protos, list):
        trimmed = []
        for p in protos:
            if isinstance(p, dict):
                trimmed.append(_pick(p, ("name", "displayName", "slug",
                                         "total24h", "total7d", "total30d",
                                         "change_1d", "change_7d",
                                         "chains", "category")))
        trimmed.sort(key=lambda x: -(x.get("total24h") or 0))
        out["protocols"] = trimmed[:proto_cap]
    return out


def _hex_int(v):
    if isinstance(v, str) and v.startswith("0x"):
        try:
            return int(v, 16)
        except ValueError:
            return None
    if isinstance(v, int):
        return v
    return None


# =====================================================================
# ADA & crypto markets — CoinGecko (22)
# =====================================================================

@endpoint("/ada/price", "ADA Price",
          "Current ADA price in USD, EUR, BTC and ETH with 24h change, volume and market cap from CoinGecko. Use when a current price is needed for valuation, comparison, or display.",
          1.2)
async def ada_price():
    data = await _cg("/simple/price", params={
        "ids": "cardano", "vs_currencies": "usd,eur,btc,eth",
        "include_24hr_change": "true", "include_24hr_vol": "true",
        "include_market_cap": "true", "include_last_updated_at": "true"})
    return data


@endpoint("/ada/market", "ADA Market Row",
          "Full CoinGecko market row for Cardano with 1h, 24h, 7d and 30d price changes and a 7-day sparkline. Use when checking how a price moved across the stated time windows before describing its momentum.",
          1.2)
async def ada_market():
    data = await _cg("/coins/markets", params={
        "vs_currency": "usd", "ids": "cardano",
        "price_change_percentage": "1h,24h,7d,30d", "sparkline": "true"})
    if _err(data):
        return data
    row = _first(data, {})
    return _pick(row, _MARKET_KEYS) | (
        {"sparkline_in_7d": row["sparkline_in_7d"]}
        if isinstance(row, dict) and "sparkline_in_7d" in row else {})


@endpoint("/ada/detail", "ADA Detail",
          "Detailed Cardano coin profile from CoinGecko with market, community and developer data. Use when building a detailed Cardano coin profile — market, community, and developer data — before a narrower market review.",
          2.0)
async def ada_detail():
    data = await _cg("/coins/cardano", params={
        "localization": "false", "tickers": "false", "market_data": "true",
        "community_data": "true", "developer_data": "true",
        "sparkline": "true"})
    return _trim_coin_detail(data)


@endpoint("/ada/history", "ADA Price History",
          "ADA price, market-cap and volume history from CoinGecko for a configurable number of days. Use when reviewing how ADA price, market-cap and volume history changed over time rather than relying on a current snapshot.",
          2.0)
async def ada_history(days: int = 30):
    data = await _cg("/coins/cardano/market_chart",
                     params={"vs_currency": "usd", "days": days})
    return _trim_chart(data)


@endpoint("/ada/chart/7d", "ADA Chart 7d",
          "ADA USD price points over the last 7 days from CoinGecko. Use when reviewing how ADA USD price points over the last 7 days changed over time rather than relying on a current snapshot.",
          1.2)
async def ada_chart_7d():
    data = await _cg("/coins/cardano/market_chart",
                     params={"vs_currency": "usd", "days": 7})
    return _trim_chart(data, series=("prices",))


@endpoint("/ada/chart/30d", "ADA Chart 30d",
          "ADA USD price points over the last 30 days from CoinGecko. Use when reviewing how ADA USD price points over the last 30 days changed over time rather than relying on a current snapshot.",
          1.2)
async def ada_chart_30d():
    data = await _cg("/coins/cardano/market_chart",
                     params={"vs_currency": "usd", "days": 30})
    return _trim_chart(data, series=("prices",))


@endpoint("/ada/chart/90d", "ADA Chart 90d",
          "ADA USD price points over the last 90 days from CoinGecko. Use when reviewing how ADA USD price points over the last 90 days changed over time rather than relying on a current snapshot.",
          2.0)
async def ada_chart_90d():
    data = await _cg("/coins/cardano/market_chart",
                     params={"vs_currency": "usd", "days": 90})
    return _trim_chart(data, series=("prices",))


@endpoint("/ada/chart/365d", "ADA Chart 365d",
          "ADA USD price points over the last 365 days from CoinGecko. Use when reviewing how ADA USD price points over the last 365 days changed over time rather than relying on a current snapshot.",
          2.0)
async def ada_chart_365d():
    data = await _cg("/coins/cardano/market_chart",
                     params={"vs_currency": "usd", "days": 365})
    return _trim_chart(data, series=("prices",))


@endpoint("/ada/ohlc", "ADA OHLC",
          "ADA OHLC candlestick data from CoinGecko for a configurable number of days. Use when reviewing price candles over the stated window to assess trend and volatility rather than relying on a spot price.",
          2.0)
async def ada_ohlc(days: int = 30):
    data = await _cg("/coins/cardano/ohlc",
                     params={"vs_currency": "usd", "days": days})
    if _err(data):
        return data
    return {"ohlc": data if isinstance(data, list) else []}


@endpoint("/ada/multi-price", "ADA Multi-Currency Price",
          "ADA price quoted in USD, EUR, GBP, JPY, BTC, ETH, SOL and XRP from CoinGecko. Use when pricing ADA in several currencies for a report or comparison.",
          1.2)
async def ada_multi_price():
    data = await _cg("/simple/price", params={
        "ids": "cardano",
        "vs_currencies": "usd,eur,gbp,jpy,btc,eth,sol,xrp"})
    return data


@endpoint("/ada/tickers", "ADA Exchange Tickers",
          "ADA trading tickers across exchanges from CoinGecko with USD-converted prices and trust scores. Use when finding where ADA trades and how its exchange tickers and trust scores compare.",
          2.0)
async def ada_tickers():
    data = await _cg("/coins/cardano/tickers")
    if _err(data):
        return data
    tickers = data.get("tickers") if isinstance(data, dict) else None
    out = []
    for t in (tickers or [])[:100]:
        if not isinstance(t, dict):
            continue
        row = _pick(t, ("base", "target", "last", "volume", "trust_score",
                        "trade_url"))
        mkt = t.get("market")
        if isinstance(mkt, dict):
            row["market"] = _pick(mkt, ("name", "identifier"))
        cl = t.get("converted_last")
        if isinstance(cl, dict):
            row["converted_last"] = {"usd": cl.get("usd")}
        out.append(row)
    return {"name": data.get("name") if isinstance(data, dict) else None,
            "tickers": out}


@endpoint("/market/global", "Global Market Stats",
          "Global crypto market statistics from CoinGecko including total market cap, volume and dominance. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          1.2)
async def market_global():
    data = await _cg("/global")
    if _err(data):
        return data
    d = data.get("data") if isinstance(data, dict) else None
    if not isinstance(d, dict):
        return {"error": "unexpected upstream shape"}
    return _pick(d, ("active_cryptocurrencies", "upcoming_icos",
                     "ongoing_icos", "ended_icos", "markets",
                     "total_market_cap", "total_volume",
                     "market_cap_percentage",
                     "market_cap_change_percentage_24h_usd", "updated_at"))


@endpoint("/market/trending", "Trending Coins & NFTs",
          "Trending coins and NFT collections from CoinGecko search data. Use when you have a name, symbol, or partial identifier and need to find matching markets before a detailed lookup.",
          1.2)
async def market_trending():
    data = await _cg("/search/trending")
    if _err(data):
        return data
    if not isinstance(data, dict):
        return {"error": "unexpected upstream shape"}
    coins = []
    for c in (data.get("coins") or []):
        item = c.get("item") if isinstance(c, dict) else None
        if not isinstance(item, dict):
            continue
        row = _pick(item, ("id", "name", "symbol", "market_cap_rank",
                           "thumb"))
        d = item.get("data")
        if isinstance(d, dict):
            row["data"] = _pick(d, ("price", "price_change_percentage_24h",
                                    "market_cap", "total_volume",
                                    "sparkline"))
        coins.append(row)
    nfts = []
    for n in (data.get("nfts") or []):
        if isinstance(n, dict):
            nfts.append(_pick(n, ("id", "name", "symbol",
                                  "floor_price_in_native_currency",
                                  "floor_price_24h_percentage_change")))
    return {"coins": coins, "nfts": nfts}


@endpoint("/market/top-coins", "Top 100 Coins",
          "Top 100 cryptocurrencies by market cap from CoinGecko with 24h and 7d price changes. Use when checking how a price moved across the stated time windows before describing its momentum.",
          2.0)
async def market_top_coins():
    data = await _cg("/coins/markets", params={
        "vs_currency": "usd", "order": "market_cap_desc", "per_page": 100,
        "page": 1, "price_change_percentage": "24h,7d",
        "sparkline": "false"})
    return _trim_market_rows(data)


@endpoint("/market/categories", "Coin Categories",
          "CoinGecko market categories with market cap, 24h change and volume. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          2.0)
async def market_categories():
    data = await _cg("/coins/categories")
    if _err(data):
        return data
    if not isinstance(data, list):
        return {"categories": []}
    return {"categories": [
        _pick(c, ("id", "name", "market_cap", "market_cap_change_24h",
                  "content", "top_3_coins_id", "volume_24h", "updated_at"))
        for c in data if isinstance(c, dict)]}


@endpoint("/market/category", "Coins by Category",
          "Top coins in a given CoinGecko category, ordered by market cap. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          2.0)
async def market_category(category: str):
    data = await _cg("/coins/markets", params={
        "vs_currency": "usd", "category": category,
        "order": "market_cap_desc", "per_page": 50, "page": 1,
        "price_change_percentage": "24h,7d", "sparkline": "false"})
    return _trim_market_rows(data)


@endpoint("/market/search", "Market Search",
          "Search CoinGecko for coins and exchanges matching a query string. Use when you have a name, symbol, or partial identifier and need to find matching markets before a detailed lookup.",
          1.2)
async def market_search(query: str):
    data = await _cg("/search", params={"query": query})
    if _err(data):
        return data
    if not isinstance(data, dict):
        return {"error": "unexpected upstream shape"}
    coins = [_pick(c, ("id", "name", "symbol", "market_cap_rank", "thumb",
                       "large"))
             for c in (data.get("coins") or [])[:25]
             if isinstance(c, dict)]
    exchanges = [_pick(e, ("id", "name", "market_type", "thumb", "large"))
                 for e in (data.get("exchanges") or [])[:10]
                 if isinstance(e, dict)]
    return {"coins": coins, "exchanges": exchanges}


@endpoint("/market/fear-greed", "Fear & Greed Index",
          "Current Crypto Fear and Greed Index value and classification from Alternative.me. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          1.2)
async def market_fear_greed():
    data = await _get_json("https://api.alternative.me/fng/")
    if _err(data):
        return data
    rows = data.get("data") if isinstance(data, dict) else None
    if isinstance(rows, list) and rows:
        return rows[0]
    return {"error": "unexpected upstream shape"}


@endpoint("/market/fear-greed/history", "Fear & Greed History",
          "Historical Crypto Fear and Greed Index values from Alternative.me. Use when reviewing how the Crypto Fear and Greed Index has moved over the stated period instead of relying on a current snapshot.",
          1.2)
async def market_fear_greed_history(limit: int = 30):
    limit = max(1, min(int(limit), 365))
    data = await _get_json(
        f"https://api.alternative.me/fng/?limit={limit}&format=json")
    if _err(data):
        return data
    rows = data.get("data") if isinstance(data, dict) else None
    out = []
    for r in (rows or []):
        if isinstance(r, dict):
            out.append(_pick(r, ("value", "value_classification",
                                 "timestamp")))
    return {"data": out}


@endpoint("/market/stablecoin-share", "Stablecoin Market Share",
          "Estimated share of total crypto market cap held by the top 20 stablecoins, derived from CoinGecko data. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          1.2)
async def market_stablecoin_share():
    glob = await _cg("/global")
    if _err(glob):
        return glob
    stables = await _cg("/coins/markets", params={
        "vs_currency": "usd", "category": "stablecoins",
        "order": "market_cap_desc", "per_page": 20, "page": 1,
        "sparkline": "false"})
    if _err(stables):
        return stables
    total = None
    gd = glob.get("data") if isinstance(glob, dict) else None
    if isinstance(gd, dict):
        tmc = gd.get("total_market_cap")
        if isinstance(tmc, dict):
            total = tmc.get("usd")
    stable_mcap = 0.0
    names = []
    if isinstance(stables, list):
        for r in stables:
            if isinstance(r, dict) and isinstance(r.get("market_cap"),
                                                  (int, float)):
                stable_mcap += float(r["market_cap"])
                names.append(r.get("symbol"))
    share = (stable_mcap / total * 100.0) if total else None
    return {"stablecoin_market_cap_usd": stable_mcap,
            "total_market_cap_usd": total,
            "stablecoin_share_pct": share,
            "top_stablecoins": names,
            "method": "Sum of market caps of the top 20 coins in the "
                      "CoinGecko stablecoins category divided by the "
                      "global total market cap in USD."}


@endpoint("/market/altcoin-season", "Altcoin Season Gauge",
          "Altcoin-season gauge measuring how many top-100 coins outperform Bitcoin over 24h and 7d, derived from CoinGecko data. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          2.0)
async def market_altcoin_season():
    data = await _cg("/coins/markets", params={
        "vs_currency": "usd", "order": "market_cap_desc", "per_page": 100,
        "page": 1, "price_change_percentage": "24h,7d",
        "sparkline": "false"})
    if _err(data):
        return data
    if not isinstance(data, list):
        return {"error": "unexpected upstream shape"}
    excluded = {"USDT", "USDC", "DAI", "WBTC", "WETH", "STETH", "WEETH",
                "USDE", "FDUSD", "TUSD", "PYUSD", "USDS", "BSC-USD",
                "WSTETH", "CBETH", "RETH"}
    btc = next((r for r in data
                if isinstance(r, dict) and r.get("id") == "bitcoin"), None)
    if not isinstance(btc, dict):
        return {"error": "bitcoin row not found upstream"}

    def chg(row, key24, key_extra):
        v = row.get(key24)
        if isinstance(v, (int, float)):
            return float(v)
        v = row.get(key_extra)
        return float(v) if isinstance(v, (int, float)) else None

    btc24 = chg(btc, "price_change_percentage_24h",
                "price_change_percentage_24h_in_currency")
    btc7d = chg(btc, "price_change_percentage_7d_in_currency",
                "price_change_percentage_7d_in_currency")
    considered, outperforming = 0, 0
    for r in data:
        if not isinstance(r, dict) or r.get("id") == "bitcoin":
            continue
        if str(r.get("symbol") or "").upper() in excluded:
            continue
        p24 = chg(r, "price_change_percentage_24h",
                  "price_change_percentage_24h_in_currency")
        p7d = chg(r, "price_change_percentage_7d_in_currency",
                  "price_change_percentage_7d_in_currency")
        if None in (p24, p7d, btc24, btc7d):
            continue
        considered += 1
        if p24 > btc24 and p7d > btc7d:
            outperforming += 1
    index = (outperforming / considered * 100.0) if considered else None
    return {"altcoin_season_index": index,
            "coins_considered": considered,
            "coins_outperforming_btc": outperforming,
            "btc_change_24h_pct": btc24, "btc_change_7d_pct": btc7d,
            "method": "Percentage of the CoinGecko top 100 by market cap "
                      "(excluding Bitcoin, stablecoins and wrapped assets) "
                      "whose 24h AND 7d percentage price changes both "
                      "exceed Bitcoin's. CoinGecko does not expose a 90d "
                      "change for market rows, so 24h+7d are used instead "
                      "of the classic 90d window."}


@endpoint("/exchanges", "Crypto Exchanges",
          "Top 50 crypto exchanges from CoinGecko with trust scores and 24h BTC volume. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          2.0)
async def exchanges_list():
    data = await _cg("/exchanges", params={"per_page": 50, "page": 1})
    if _err(data):
        return data
    if not isinstance(data, list):
        return {"exchanges": []}
    return {"exchanges": [
        _pick(e, ("id", "name", "year_established", "country", "url",
                  "image", "trust_score", "trust_score_rank",
                  "trade_volume_24h_btc", "trade_volume_24h_btc_normalized"))
        for e in data if isinstance(e, dict)]}


# =====================================================================
# Cardano DeFi — DeFiLlama (18)
# =====================================================================

@endpoint("/defi/cardano/tvl", "Cardano TVL",
          "Current total value locked on Cardano from DeFiLlama chain data. Use when comparing protocol or chain traction using total value locked rather than price alone.",
          1.2)
async def defi_cardano_tvl():
    data = await _llama("/v2/chains")
    if _err(data):
        return data
    if isinstance(data, list):
        for row in data:
            if isinstance(row, dict) and row.get("name") == "Cardano":
                return _pick(row, ("name", "gecko_id", "tokenSymbol",
                                   "cmcId", "tvl", "chainId"))
    return {"error": "Cardano chain row not found upstream"}


@endpoint("/defi/cardano/tvl/history", "Cardano TVL History",
          "Full historical total value locked series for Cardano from DeFiLlama. Use when reviewing how full historical total value locked series for Cardano changed over time rather than relying on a current snapshot.",
          2.0)
async def defi_cardano_tvl_history():
    data = await _llama("/v2/historicalChainTvl/Cardano")
    if _err(data):
        return data
    if not isinstance(data, list):
        return {"error": "unexpected upstream shape"}
    return {"chain": "Cardano",
            "history": [_pick(r, ("date", "tvl")) for r in data[-1000:]
                        if isinstance(r, dict)]}


@endpoint("/defi/cardano/protocols", "Cardano DeFi Protocols",
          "DeFi protocols with value locked on Cardano from DeFiLlama, with 1d and 7d TVL changes. Use when inspecting one DeFi protocol’s value, chains, or methodology before comparing it with peers.",
          2.0)
async def defi_cardano_protocols():
    data = await _llama("/protocols")
    if _err(data):
        return data
    out = []
    if isinstance(data, list):
        for p in data:
            if not isinstance(p, dict):
                continue
            chains = p.get("chains") if isinstance(p.get("chains"),
                                                   list) else []
            chain_tvls = p.get("chainTvls")
            has_cardano = ("Cardano" in chains or
                           (isinstance(chain_tvls, dict)
                            and "Cardano" in chain_tvls))
            if not has_cardano:
                continue
            row = _pick(p, ("name", "symbol", "slug", "tvl", "change_1d",
                            "change_7d", "category", "chains"))
            if isinstance(chain_tvls, dict):
                row["chainTvls"] = {"Cardano": chain_tvls.get("Cardano")}
            out.append(row)
    out.sort(key=lambda x: -(x.get("tvl") or 0))
    return {"protocols": out[:100], "count": len(out)}


@endpoint("/defi/cardano/protocol", "Cardano Protocol Detail",
          "DeFiLlama detail for one protocol with its Cardano TVL and recent Cardano TVL series. Use when inspecting one DeFi protocol’s value, chains, or methodology before comparing it with peers.",
          2.0)
async def defi_cardano_protocol(slug: str):
    data = await _llama(f"/protocol/{slug}")
    if _err(data):
        return data
    if not isinstance(data, dict):
        return {"error": "unexpected upstream shape"}
    out = _pick(data, ("name", "symbol", "slug", "tvl", "category",
                       "chains"))
    out["chainTvls"] = data.get("chainTvls")
    cur = data.get("currentChainTvls")
    if isinstance(cur, dict):
        out["currentChainTvls_cardano"] = cur.get("Cardano")
    tvl = data.get("tvl")
    series = []
    if isinstance(tvl, list):
        for point in tvl:
            if not isinstance(point, dict):
                continue
            total_liq = point.get("totalLiquidityUSD")
            # Per-chain breakdowns, when present, live under extra keys;
            # keep the point's date plus any Cardano figure found.
            entry = {"date": point.get("date")}
            for k, v in point.items():
                if isinstance(v, dict) and "Cardano" in str(k):
                    entry[k] = v
            if total_liq is not None and len(entry) == 1:
                entry["totalLiquidityUSD"] = total_liq
            series.append(entry)
    out["tvl_series_last_90"] = series[-90:]
    return out


@endpoint("/defi/protocols", "Top DeFi Protocols",
          "Top 100 DeFi protocols by total value locked across all chains from DeFiLlama. Use when inspecting one DeFi protocol’s value, chains, or methodology before comparing it with peers.",
          2.0)
async def defi_protocols():
    data = await _llama("/protocols")
    if _err(data):
        return data
    rows = [p for p in data if isinstance(p, dict)] \
        if isinstance(data, list) else []
    rows.sort(key=lambda x: -(x.get("tvl") or 0))
    return {"protocols": [
        _pick(p, ("name", "slug", "symbol", "tvl", "change_1d",
                  "change_7d", "chains", "category"))
        for p in rows[:100]]}


@endpoint("/defi/protocol", "Protocol Detail",
          "DeFiLlama detail for one protocol including TVL by chain and methodology. Use when inspecting one DeFi protocol’s value, chains, or methodology before comparing it with peers.",
          2.0)
async def defi_protocol(slug: str):
    data = await _llama(f"/protocol/{slug}")
    if _err(data):
        return data
    if not isinstance(data, dict):
        return {"error": "unexpected upstream shape"}
    return _pick(data, ("name", "symbol", "address", "slug", "tvl",
                        "chainTvls", "currentChainTvls", "methodology",
                        "category", "chains", "description", "url"))


@endpoint("/defi/chains", "DeFi Chains",
          "All chains tracked by DeFiLlama with their total value locked. Use when comparing DeFi value across chains before selecting one for a detailed review.",
          1.2)
async def defi_chains():
    data = await _llama("/v2/chains")
    if _err(data):
        return data
    if not isinstance(data, list):
        return {"chains": []}
    return {"chains": [
        _pick(c, ("name", "gecko_id", "tokenSymbol", "cmcId", "tvl",
                  "chainId"))
        for c in data[:200] if isinstance(c, dict)]}


def _trim_pool(p):
    return _pick(p, ("chain", "project", "symbol", "tvlUsd", "apyBase",
                     "apyReward", "apy", "pool", "stablecoin",
                     "ilRisk", "exposure"))


@endpoint("/defi/yields/cardano", "Cardano Yield Pools",
          "Yield pools on Cardano from DeFiLlama with base, reward and total APY. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review.",
          2.0)
async def defi_yields_cardano():
    data = await _yields("/pools")
    if _err(data):
        return data
    pools = data.get("data") if isinstance(data, dict) else None
    out = [_trim_pool(p) for p in (pools or [])
           if isinstance(p, dict) and p.get("chain") == "Cardano"]
    out.sort(key=lambda x: -(x.get("tvlUsd") or 0))
    return {"pools": out[:100], "count": len(out)}


@endpoint("/defi/yields/top", "Top Yield Pools",
          "Top 50 yield pools with at least $1M TVL across all chains, ranked by APY, from DeFiLlama. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review.",
          2.0)
async def defi_yields_top():
    data = await _yields("/pools")
    if _err(data):
        return data
    pools = data.get("data") if isinstance(data, dict) else None
    out = [_trim_pool(p) for p in (pools or [])
           if isinstance(p, dict)
           and isinstance(p.get("tvlUsd"), (int, float))
           and p["tvlUsd"] >= 1_000_000
           and isinstance(p.get("apy"), (int, float))]
    out.sort(key=lambda x: -(x.get("apy") or 0))
    return {"pools": out[:50]}


@endpoint("/defi/yields/pool", "Yield Pool History",
          "Historical TVL and APY series for one DeFiLlama yield pool. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review.",
          2.0)
async def defi_yields_pool(pool: str):
    data = await _yields(f"/chart/{pool}")
    if _err(data):
        return data
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return {"error": "unexpected upstream shape"}
    return {"data": [
        _pick(r, ("timestamp", "tvlUsd", "apy", "apyBase", "apyReward"))
        for r in rows[-365:] if isinstance(r, dict)]}


@endpoint("/defi/stablecoins", "Stablecoins Overview",
          "Top stablecoins from DeFiLlama with peg type, price and circulating supply. Use when comparing top stablecoins by peg type, price, and circulating supply before selecting one for a detailed review.",
          2.0)
async def defi_stablecoins():
    data = await _stables("/stablecoins", params={"includePrices": "true"})
    if _err(data):
        return data
    assets = data.get("peggedAssets") if isinstance(data, dict) else None
    out = []
    for a in (assets or [])[:60]:
        if not isinstance(a, dict):
            continue
        row = _pick(a, ("id", "name", "symbol", "pegType", "pegMechanism",
                        "price", "minted", "unreleased", "gecko_id"))
        circ = a.get("circulating")
        if isinstance(circ, dict):
            row["circulating"] = circ
        out.append(row)
    return {"peggedAssets": out}


@endpoint("/defi/stablecoin", "Stablecoin Detail",
          "Detail for one stablecoin from DeFiLlama including per-chain balances and token contracts. Use when inspecting one stablecoin’s per-chain balances and token contracts.",
          2.0)
async def defi_stablecoin(id: int):
    data = await _stables(f"/stablecoin/{id}")
    if _err(data):
        return data
    if not isinstance(data, dict):
        return {"error": "unexpected upstream shape"}
    out = _pick(data, ("id", "name", "symbol", "description", "pegType",
                       "pegMechanism", "price", "gecko_id", "url",
                       "totalCirculating", "totalCirculatingUSD",
                       "totalUnreleased", "circulatingPrevDay",
                       "circulatingPrevWeek", "circulatingPrevMonth"))
    balances = data.get("chainBalances")
    if isinstance(balances, dict):
        trimmed_bal = {}
        for chain, bal in balances.items():
            if isinstance(bal, dict):
                entry = _pick(bal, ("totalCirculating",
                                    "totalCirculatingUSD", "minted",
                                    "unreleased", "bridgedTo"))
                toks = bal.get("tokens")
                if isinstance(toks, list):
                    entry["tokens"] = [
                        _pick(t, ("name", "symbol", "address", "amount"))
                        for t in toks[:20] if isinstance(t, dict)]
                trimmed_bal[chain] = entry
        out["chainBalances"] = trimmed_bal
    toks = data.get("tokens")
    if isinstance(toks, list):
        out["tokens"] = [_pick(t, ("name", "symbol", "address", "chain"))
                         for t in toks[:50] if isinstance(t, dict)]
    return out


@endpoint("/defi/dex/cardano", "Cardano DEX Overview",
          "Cardano DEX volume overview from DeFiLlama with recent daily volume and top protocols. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          2.0)
async def defi_dex_cardano():
    data = await _llama("/overview/dexs/Cardano", params={
        "excludeTotalDataChart": "false",
        "excludeTotalDataChartBreakdown": "true"})
    return _overview_trim(data)


@endpoint("/defi/dex/global", "Global DEX Overview",
          "Global DEX volume overview across all chains from DeFiLlama with top protocols. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          2.0)
async def defi_dex_global():
    data = await _llama("/overview/dexs", params={
        "excludeTotalDataChart": "false",
        "excludeTotalDataChartBreakdown": "true"})
    return _overview_trim(data)


@endpoint("/defi/fees/cardano", "Cardano Fees Overview",
          "Cardano protocol fees overview from DeFiLlama with recent daily fees and top protocols. Use when comparing protocols by fees or revenue rather than by locked value.",
          2.0)
async def defi_fees_cardano():
    data = await _llama("/overview/fees/Cardano", params={
        "excludeTotalDataChart": "false",
        "excludeTotalDataChartBreakdown": "true"})
    return _overview_trim(data)


@endpoint("/defi/fees/global", "Global Fees Overview",
          "Global protocol fees overview across all chains from DeFiLlama with top protocols. Use when comparing protocols by fees or revenue rather than by locked value.",
          2.0)
async def defi_fees_global():
    data = await _llama("/overview/fees", params={
        "excludeTotalDataChart": "false",
        "excludeTotalDataChartBreakdown": "true"})
    return _overview_trim(data)


@endpoint("/defi/bridges/cardano", "Cardano Bridges",
          "Bridges connected to Cardano from DeFiLlama with recent Cardano bridge volumes. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          2.0)
async def defi_bridges_cardano():
    bridges = await _bridges("/bridges")
    if _err(bridges):
        return bridges
    rows = bridges.get("bridges") if isinstance(bridges, dict) else bridges
    matched = []
    for b in (rows or []):
        if not isinstance(b, dict):
            continue
        chains = b.get("chains") if isinstance(b.get("chains"),
                                               list) else []
        dest = b.get("destinationChain")
        if "Cardano" in chains or dest == "Cardano":
            matched.append(_pick(b, ("id", "name", "displayName", "icon",
                                     "volumePrevDay", "volumePrev2Day",
                                     "totalBridgedIn", "totalBridgedOut",
                                     "totalDepositors", "chains",
                                     "destinationChain", "url")))
    volume = await _bridges("/bridgevolume/Cardano")
    daily = []
    if isinstance(volume, list):
        daily = [_pick(v, ("date", "depositUSD", "withdrawUSD",
                           "depositTXs", "withdrawTXs"))
                 for v in volume[-30:] if isinstance(v, dict)]
    elif isinstance(volume, dict) and not _err(volume):
        daily = [volume]
    return {"bridges": matched, "bridge_volume_cardano_last_30d": daily}


@endpoint("/defi/cardano/tvl/30d", "Cardano TVL 30d",
          "Cardano TVL over the last 30 days from DeFiLlama with change, minimum and maximum for the window. Use when comparing protocol or chain traction using total value locked rather than price alone.",
          1.2)
async def defi_cardano_tvl_30d():
    data = await _llama("/v2/historicalChainTvl/Cardano")
    if _err(data):
        return data
    if not isinstance(data, list):
        return {"error": "unexpected upstream shape"}
    window = [_pick(r, ("date", "tvl")) for r in data[-30:]
              if isinstance(r, dict) and isinstance(r.get("tvl"),
                                                    (int, float))]
    if not window:
        return {"error": "no TVL points upstream"}
    tvls = [w["tvl"] for w in window]
    first, last = tvls[0], tvls[-1]
    change = ((last - first) / first * 100.0) if first else None
    return {"chain": "Cardano", "points": window,
            "start_tvl": first, "end_tvl": last,
            "change_pct": change, "change_usd": last - first,
            "min_tvl": min(tvls), "max_tvl": max(tvls)}


# =====================================================================
# Cardano DEX & tokens — DexScreener (16)
# =====================================================================
# Curated Cardano majors for /dex/cardano/majors. Units live-verified
# against DexScreener on 2026-12-10 via /latest/dex/search and
# /tokens/v1/cardano/<unit> (each returned live pairs):
#   USDM   c48cbb3d...da47ad + 0014df105553444d (USDM_ASSET, dot stripped)
#   MIN    29d222ce763455e3d7a09a665ce554f00ac89d2e99a1a83d267170c64d494e
#   SUNDAE 9a9693a9a37912a5097918f97918d15240c92ab729a0b7c4aa144d7753554e444145
#   IAG    5d16cc1a177b5d9ba9cfa9793b07e60f1fb70fea1f8aef064415d114494147
# Note: a SUNDAE unit starting 97fbbf64... was NOT used — it returned an
# empty pair list from /tokens/v1 on 2026-12-10, while the 9a9693a9...
# unit above returned live SundaeSwap pairs.
_CARDANO_MAJORS = (
    ("USDM", _USDM_UNIT),
    ("MIN", "29d222ce763455e3d7a09a665ce554f00ac89d2e99a1a83d267170c64d494e"),
    ("SUNDAE",
     "9a9693a9a37912a5097918f97918d15240c92ab729a0b7c4aa144d7753554e444145"),
    ("IAG", "5d16cc1a177b5d9ba9cfa9793b07e60f1fb70fea1f8aef064415d114494147"),
)


@endpoint("/dex/cardano/token", "Cardano Token Pairs (by Unit)",
          "DexScreener pairs for a Cardano token identified by its unit (policy id plus asset name hex). Use when inspecting DEX pair or pool data before relying on a price, liquidity figure, or trading-activity view.",
          1.2)
async def dex_cardano_token(unit: str):
    data = await _ds(f"/tokens/v1/cardano/{unit}")
    return _trim_pairs(data, cap=20)


@endpoint("/dex/cardano/token-pairs", "Cardano Token Pairs List",
          "All DexScreener pairs for a Cardano token identified by its unit. Use when inspecting DEX pair or pool data before relying on a price, liquidity figure, or trading-activity view.",
          1.2)
async def dex_cardano_token_pairs(unit: str):
    data = await _ds(f"/token-pairs/v1/cardano/{unit}")
    return _trim_pairs(data, cap=20)


@endpoint("/dex/cardano/pair", "Cardano Pair Detail",
          "Full DexScreener detail for one Cardano DEX pair by pair address. Use when inspecting DEX pair or pool data before relying on a price, liquidity figure, or trading-activity view.",
          1.2)
async def dex_cardano_pair(pair: str):
    data = await _ds(f"/latest/dex/pairs/cardano/{pair}")
    if _err(data):
        return data
    pairs = data.get("pairs") if isinstance(data, dict) else None
    if isinstance(pairs, list) and pairs and isinstance(pairs[0], dict):
        return _flag_pair_sanity(dict(pairs[0]), pairs[0])
    return {"error": "pair not found upstream"}


@endpoint("/dex/cardano/majors", "Cardano Major Tokens Snapshot",
          "Snapshot of major Cardano tokens (USDM, MIN, SUNDAE, IAG) with the most liquid DexScreener pair for each. Use when inspecting DEX pair or pool data before relying on a price, liquidity figure, or trading-activity view.",
          2.0)
async def dex_cardano_majors():
    out = []
    for symbol, unit in _CARDANO_MAJORS:
        data = await _ds(f"/tokens/v1/cardano/{unit}")
        if _err(data):
            out.append({"symbol": symbol, "unit": unit, "error": data})
            continue
        pairs = data if isinstance(data, list) else []
        sane = _sane_ds_pairs(pairs, unit)
        if isinstance(sane, dict):
            out.append({"symbol": symbol, "unit": unit, "error": sane})
            continue
        best = _best_pair(sane)
        out.append({"symbol": symbol, "unit": unit,
                    "pairs_found": len(pairs),
                    "best_pair": _trim_pair(best) if best else None})
    return {"tokens": out}


@endpoint("/dex/cardano/usdm-pairs", "USDM Pairs",
          "DexScreener pairs for the USDM stablecoin on Cardano. Use when inspecting DEX pair or pool data before relying on a price, liquidity figure, or trading-activity view.",
          1.2)
async def dex_cardano_usdm_pairs():
    data = await _ds(f"/token-pairs/v1/cardano/{_USDM_UNIT}")
    return _trim_pairs(data, cap=20)


@endpoint("/dex/search", "DEX Pair Search",
          "Search DexScreener pairs by token name, symbol or address across all chains. Use when you have a name, symbol, or partial identifier and need to find matching DEX pairs before a detailed lookup.",
          1.2)
async def dex_search(q: str):
    data = await _ds("/latest/dex/search", params={"q": q})
    return _trim_pairs(data, cap=30)


@endpoint("/dex/token", "Token Pairs by Chain",
          "DexScreener pairs for a token on any supported chain. Use when inspecting DEX pair or pool data before relying on a price, liquidity figure, or trading-activity view.",
          1.2)
async def dex_token(chain: str, token: str):
    data = await _ds(f"/tokens/v1/{chain}/{token}")
    return _trim_pairs(data, cap=20)


@endpoint("/dex/token-pairs", "Token Pairs List by Chain",
          "All DexScreener pairs for a token on any supported chain. Use when inspecting DEX pair or pool data before relying on a price, liquidity figure, or trading-activity view.",
          1.2)
async def dex_token_pairs(chain: str, token: str):
    data = await _ds(f"/token-pairs/v1/{chain}/{token}")
    return _trim_pairs(data, cap=20)


@endpoint("/dex/pair", "Pair Detail by Chain",
          "Full DexScreener detail for one DEX pair on any supported chain. Use when inspecting DEX pair or pool data before relying on a price, liquidity figure, or trading-activity view.",
          1.2)
async def dex_pair(chain: str, pair: str):
    data = await _ds(f"/latest/dex/pairs/{chain}/{pair}")
    if _err(data):
        return data
    pairs = data.get("pairs") if isinstance(data, dict) else None
    if isinstance(pairs, list) and pairs and isinstance(pairs[0], dict):
        return _flag_pair_sanity(dict(pairs[0]), pairs[0])
    return {"error": "pair not found upstream"}


def _trim_profile(p):
    return _pick(p, ("url", "chainId", "tokenAddress", "icon", "header",
                     "description", "links", "cto", "pairCreatedAt"))


@endpoint("/dex/profiles/latest", "Latest Token Profiles",
          "Latest token profiles listed on DexScreener across all chains. Use when discovering newly listed token profiles before selecting one for a detailed review.",
          1.2)
async def dex_profiles_latest():
    data = await _ds("/token-profiles/latest/v1")
    if _err(data):
        return data
    if not isinstance(data, list):
        return {"profiles": []}
    return {"profiles": [_trim_profile(p) for p in data[:30]
                         if isinstance(p, dict)]}


def _trim_boost(b):
    return _pick(b, ("url", "chainId", "tokenAddress", "amount",
                     "totalAmount", "icon", "header", "description",
                     "links"))


@endpoint("/dex/boosts/latest", "Latest Token Boosts",
          "Most recently boosted tokens on DexScreener across all chains. Use when screening promoted tokens or pairs before selecting one for a detailed review.",
          1.2)
async def dex_boosts_latest():
    data = await _ds("/token-boosts/latest/v1")
    if _err(data):
        return data
    if not isinstance(data, list):
        return {"boosts": []}
    return {"boosts": [_trim_boost(b) for b in data[:30]
                       if isinstance(b, dict)]}


@endpoint("/dex/boosts/top", "Top Token Boosts",
          "Tokens with the most active boosts on DexScreener across all chains. Use when screening promoted tokens or pairs before selecting one for a detailed review.",
          1.2)
async def dex_boosts_top():
    data = await _ds("/token-boosts/top/v1")
    if _err(data):
        return data
    if not isinstance(data, list):
        return {"boosts": []}
    return {"boosts": [_trim_boost(b) for b in data[:30]
                       if isinstance(b, dict)]}


@endpoint("/dex/orders", "Token Orders",
          "Paid DexScreener orders (profiles, boosts and takeovers) for a token on a given chain. Use when reviewing reported DEX orders before tracing an individual market.",
          1.2)
async def dex_orders(chain: str, token: str):
    data = await _ds(f"/orders/v1/{chain}/{token}")
    if _err(data):
        return data
    if isinstance(data, list):
        return {"orders": data[:30]}
    return data if isinstance(data, dict) else {"orders": []}


@endpoint("/dex/community-takeovers", "Community Takeovers",
          "Latest community takeover listings on DexScreener across all chains. Use when screening tokens reported as community takeovers before a detailed review.",
          2.0)
async def dex_community_takeovers():
    data = await _ds("/community-takeovers/latest/v1")
    if _err(data):
        return data
    if not isinstance(data, list):
        return {"takeovers": []}
    return {"takeovers": [_trim_profile(p) for p in data[:30]
                          if isinstance(p, dict)]}


@endpoint("/dex/trending", "DEX Trending",
          "Trending DexScreener tokens combining the latest token profiles and the top boosted tokens. Use when screening currently promoted or active DEX listings before a detailed review.",
          2.0)
async def dex_trending():
    profiles = await _ds("/token-profiles/latest/v1")
    if _err(profiles):
        return profiles
    boosts = await _ds("/token-boosts/top/v1")
    if _err(boosts):
        return boosts
    prof = [_trim_profile(p) for p in profiles[:30]
            if isinstance(p, dict)] if isinstance(profiles, list) else []
    bst = [_trim_boost(b) for b in boosts[:30]
           if isinstance(b, dict)] if isinstance(boosts, list) else []
    return {"latest_profiles": prof, "top_boosts": bst}


@endpoint("/dex/new-pairs", "New Token Profiles",
          "Newest token profiles on DexScreener in API order, as a proxy feed for newly listed pairs. Use when screening new DEX pools or pairs before selecting one for a detailed review.",
          2.0)
async def dex_new_pairs():
    data = await _ds("/token-profiles/latest/v1")
    if _err(data):
        return data
    if not isinstance(data, list):
        return {"profiles": []}
    return {"profiles": [_trim_profile(p) for p in data[:30]
                         if isinstance(p, dict)],
            "note": "DexScreener token profiles carry no pair creation "
                    "timestamp; entries are returned in the API's latest-"
                    "first order and pairCreatedAt is included only where "
                    "the upstream profile provides it."}


# =====================================================================
# Cross-chain market data (20)
# =====================================================================

async def _simple_price(coin_id):
    return await _cg("/simple/price", params={
        "ids": coin_id, "vs_currencies": "usd,eur,btc,eth",
        "include_24hr_change": "true", "include_24hr_vol": "true",
        "include_market_cap": "true", "include_last_updated_at": "true"})


@endpoint("/btc/price", "Bitcoin Price",
          "Current Bitcoin price in USD, EUR, BTC and ETH with 24h change, volume and market cap from CoinGecko. Use when a current price is needed for valuation, comparison, or display.",
          1.2)
async def btc_price():
    return await _simple_price("bitcoin")


@endpoint("/eth/price", "Ethereum Price",
          "Current Ethereum price in USD, EUR, BTC and ETH with 24h change, volume and market cap from CoinGecko. Use when a current price is needed for valuation, comparison, or display.",
          1.2)
async def eth_price():
    return await _simple_price("ethereum")


@endpoint("/sol/price", "Solana Price",
          "Current Solana price in USD, EUR, BTC and ETH with 24h change, volume and market cap from CoinGecko. Use when a current price is needed for valuation, comparison, or display.",
          1.2)
async def sol_price():
    return await _simple_price("solana")


@endpoint("/xrp/price", "XRP Price",
          "Current XRP price in USD, EUR, BTC and ETH with 24h change, volume and market cap from CoinGecko. Use when a current price is needed for valuation, comparison, or display.",
          1.2)
async def xrp_price():
    return await _simple_price("ripple")


async def _gainers_losers(reverse):
    data = await _cg("/coins/markets", params={
        "vs_currency": "usd", "order": "market_cap_desc", "per_page": 100,
        "page": 1, "price_change_percentage": "24h,7d",
        "sparkline": "false"})
    if _err(data):
        return data
    rows = [r for r in data if isinstance(r, dict)
            and isinstance(r.get("price_change_percentage_24h"),
                           (int, float))] if isinstance(data, list) else []
    rows.sort(key=lambda x: x["price_change_percentage_24h"],
              reverse=reverse)
    return {"coins": [_pick(r, _MARKET_KEYS) for r in rows[:20]],
            "method": "Top 100 coins by market cap sorted by 24h "
                      "percentage price change; stablecoins are not "
                      "excluded, so pegged assets may appear when their "
                      "peg moves."}


@endpoint("/coins/gainers", "Top Gainers",
          "Top 20 gaining coins among the 100 largest by market cap over 24h, derived from CoinGecko data. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          2.0)
async def coins_gainers():
    return await _gainers_losers(reverse=True)


@endpoint("/coins/losers", "Top Losers",
          "Top 20 losing coins among the 100 largest by market cap over 24h, derived from CoinGecko data. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          2.0)
async def coins_losers():
    return await _gainers_losers(reverse=False)


@endpoint("/coins/market", "Coin Market Row",
          "CoinGecko market row for any coin by its CoinGecko id. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          1.2)
async def coins_market(id: str):
    data = await _cg("/coins/markets", params={
        "vs_currency": "usd", "ids": id,
        "price_change_percentage": "1h,24h,7d,30d", "sparkline": "true"})
    if _err(data):
        return data
    row = _first(data, {})
    if not isinstance(row, dict) or not row:
        return {"error": "coin not found upstream"}
    out = _pick(row, _MARKET_KEYS)
    if "sparkline_in_7d" in row:
        out["sparkline_in_7d"] = row["sparkline_in_7d"]
    return out


@endpoint("/coins/detail", "Coin Detail",
          "Detailed coin profile for any CoinGecko coin id with market, community and developer data. Use when building a detailed coin or exchange profile before a narrower market review.",
          2.0)
async def coins_detail(id: str):
    data = await _cg(f"/coins/{id}", params={
        "localization": "false", "tickers": "false", "market_data": "true",
        "community_data": "true", "developer_data": "true",
        "sparkline": "true"})
    return _trim_coin_detail(data)


@endpoint("/coins/history", "Coin Price History",
          "Price, market-cap and volume history for any CoinGecko coin id over a configurable number of days. Use when reviewing how price, market-cap and volume history for any CoinGecko coin id over a configurable number of days changed over time rather than relying on a current snapshot.",
          2.0)
async def coins_history(id: str, days: int = 30):
    data = await _cg(f"/coins/{id}/market_chart",
                     params={"vs_currency": "usd", "days": days})
    return _trim_chart(data)


@endpoint("/coins/ohlc", "Coin OHLC",
          "OHLC candlestick data for any CoinGecko coin id over a configurable number of days. Use when reviewing price candles over the stated window to assess trend and volatility rather than relying on a spot price.",
          2.0)
async def coins_ohlc(id: str, days: int = 30):
    data = await _cg(f"/coins/{id}/ohlc",
                     params={"vs_currency": "usd", "days": days})
    if _err(data):
        return data
    return {"ohlc": data if isinstance(data, list) else []}


@endpoint("/coins/compare", "Compare Two Coins",
          "Side-by-side CoinGecko market rows for two coins with computed price and market-cap ratios. Use when comparing two or more coins side by side before selecting one for a detailed review.",
          2.0)
async def coins_compare(a: str, b: str):
    data = await _cg("/coins/markets", params={
        "vs_currency": "usd", "ids": f"{a},{b}",
        "price_change_percentage": "24h,7d", "sparkline": "false"})
    if _err(data):
        return data
    rows = {}
    if isinstance(data, list):
        for r in data:
            if isinstance(r, dict) and r.get("id") in (a, b):
                row = _pick(r, _MARKET_KEYS)
                guard = _stablecoin_cg_guard_error(
                    r.get("id"), r.get("current_price"))
                if guard:
                    row["current_price"] = None
                    row["price_sanity"] = "rejected_out_of_band"
                    row["rejected_price_usd"] = guard["rejected_price_usd"]
                    row["sanity_band_usd"] = guard["sanity_band_usd"]
                rows[r["id"]] = row
    ra, rb = rows.get(a), rows.get(b)
    ratios = {}
    if ra and rb:
        pa, pb = ra.get("current_price"), rb.get("current_price")
        ma, mb = ra.get("market_cap"), rb.get("market_cap")
        if pa and pb:
            ratios["price_ratio_a_over_b"] = pa / pb
        if ma and mb:
            ratios["market_cap_ratio_a_over_b"] = ma / mb
    return {"a": ra, "b": rb, "ratios": ratios}


@endpoint("/coins/sparkline", "Coin 7d Sparkline",
          "Compact 7-day USD price sparkline for any CoinGecko coin id with first, last, minimum and maximum. Use when adding a compact price path to a coin summary or comparison.",
          1.2)
async def coins_sparkline(id: str):
    data = await _cg(f"/coins/{id}/market_chart",
                     params={"vs_currency": "usd", "days": 7})
    if _err(data):
        return data
    prices = data.get("prices") if isinstance(data, dict) else None
    if not isinstance(prices, list) or not prices:
        return {"error": "no price series upstream"}
    step = max(1, len(prices) // 100)
    sample = prices[::step]
    if sample[-1] != prices[-1]:
        sample.append(prices[-1])
    values = [p[1] for p in prices
              if isinstance(p, list) and len(p) > 1
              and isinstance(p[1], (int, float))]
    return {"id": id, "points": sample,
            "first": values[0] if values else None,
            "last": values[-1] if values else None,
            "min": min(values) if values else None,
            "max": max(values) if values else None}


@endpoint("/exchanges/detail", "Exchange Detail",
          "Detail for one exchange from CoinGecko including trust score, BTC volume and top tickers. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          2.0)
async def exchanges_detail(id: str):
    data = await _cg(f"/exchanges/{id}")
    if _err(data):
        return data
    if not isinstance(data, dict):
        return {"error": "unexpected upstream shape"}
    out = _pick(data, ("id", "name", "country", "year_established", "url",
                       "image", "trust_score", "trust_score_rank",
                       "trade_volume_24h_btc",
                       "trade_volume_24h_btc_normalized", "description"))
    tickers = []
    for t in (data.get("tickers") or [])[:10]:
        if not isinstance(t, dict):
            continue
        row = _pick(t, ("base", "target", "last", "volume", "trust_score"))
        mkt = t.get("market")
        if isinstance(mkt, dict):
            row["market"] = _pick(mkt, ("name", "identifier"))
        cl = t.get("converted_last")
        if isinstance(cl, dict):
            row["converted_last"] = {"usd": cl.get("usd"),
                                     "btc": cl.get("btc")}
        tickers.append(row)
    out["tickers"] = tickers
    return out


async def _gas(rpc_url):
    price = await _rpc(rpc_url, "eth_gasPrice", [])
    if _err(price):
        return price
    block = await _rpc(rpc_url, "eth_getBlockByNumber", ["latest", False])
    if _err(block):
        return block
    gas_wei = _hex_int(price) if isinstance(price, str) else None
    base_fee = None
    block_number = None
    if isinstance(block, dict):
        base_fee = _hex_int(block.get("baseFeePerGas"))
        block_number = _hex_int(block.get("number"))
    return {"gas_price_wei": gas_wei,
            "gas_price_gwei": (gas_wei / 1e9) if gas_wei is not None
            else None,
            "base_fee_wei": base_fee,
            "base_fee_gwei": (base_fee / 1e9) if base_fee is not None
            else None,
            "block_number": block_number}


@endpoint("/gas/ethereum", "Ethereum Gas Price",
          "Current Ethereum gas price and latest block base fee in gwei from a public Ethereum RPC. Use when checking current transaction fees before preparing or timing a transaction.",
          1.2)
async def gas_ethereum():
    return await _gas("https://ethereum-rpc.publicnode.com")


@endpoint("/gas/base", "Base Gas Price",
          "Current Base gas price and latest block base fee in gwei from the public Base RPC. Use when checking current transaction fees before preparing or timing a transaction.",
          1.2)
async def gas_base():
    return await _gas("https://mainnet.base.org")


async def _latest_block(rpc_url):
    block = await _rpc(rpc_url, "eth_getBlockByNumber", ["latest", False])
    if _err(block):
        return block
    if not isinstance(block, dict):
        return {"error": "unexpected upstream shape"}
    txs = block.get("transactions")
    return {"number": _hex_int(block.get("number")),
            "timestamp": _hex_int(block.get("timestamp")),
            "hash": block.get("hash"),
            "parent_hash": block.get("parentHash"),
            "tx_count": len(txs) if isinstance(txs, list) else None,
            "gas_used": _hex_int(block.get("gasUsed")),
            "gas_limit": _hex_int(block.get("gasLimit")),
            "base_fee_per_gas": _hex_int(block.get("baseFeePerGas")),
            "miner": block.get("miner")}


@endpoint("/block/ethereum", "Latest Ethereum Block",
          "Latest Ethereum block summary from a public Ethereum RPC. Use when inspecting chain timing, blocks, or ledgers before selecting a narrower lookup.",
          1.2)
async def block_ethereum():
    return await _latest_block("https://ethereum-rpc.publicnode.com")


@endpoint("/block/base", "Latest Base Block",
          "Latest Base block summary from the public Base RPC. Use when inspecting chain timing, blocks, or ledgers before selecting a narrower lookup.",
          1.2)
async def block_base():
    return await _latest_block("https://mainnet.base.org")


@endpoint("/solana/status", "Solana Status",
          "Solana mainnet health and current slot from the public Solana RPC. Use when checking Solana’s health and current slot from this service before using a Solana-dependent comparison.",
          1.2)
async def solana_status():
    health = await _rpc("https://api.mainnet-beta.solana.com",
                        "getHealth", [])
    if _err(health):
        return health
    slot = await _rpc("https://api.mainnet-beta.solana.com",
                      "getSlot", [])
    if _err(slot):
        return slot
    return {"health": health, "slot": slot}


@endpoint("/market/trending/nfts", "Trending NFTs",
          "Trending NFT collections from CoinGecko search data with native-currency floor prices. Use when you have a name, symbol, or partial identifier and need to find matching markets before a detailed lookup.",
          1.2)
async def market_trending_nfts():
    data = await _cg("/search/trending")
    if _err(data):
        return data
    nfts = []
    if isinstance(data, dict):
        for n in (data.get("nfts") or []):
            if isinstance(n, dict):
                row = _pick(n, ("id", "name", "symbol",
                                "floor_price_in_native_currency",
                                "floor_price_24h_percentage_change",
                                "native_currency_symbol", "thumb"))
                if isinstance(n.get("data"), dict):
                    row["data"] = n["data"]
                nfts.append(row)
    return {"nfts": nfts}


@endpoint("/market/derivatives", "Derivatives Contracts",
          "Top derivatives contracts from CoinGecko with funding rates, open interest and 24h volume. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          2.0)
async def market_derivatives():
    data = await _cg("/derivatives", params={"per_page": 50, "page": 1})
    if _err(data):
        return data
    if not isinstance(data, list):
        return {"derivatives": []}
    return {"derivatives": [
        _pick(d, ("market", "symbol", "index_id", "price",
                  "price_percentage_change_24h", "contract_type",
                  "index", "basis", "spread", "funding_rate",
                  "open_interest_usd", "volume_24h", "converted_volume",
                  "last_traded_at", "expired_at"))
        for d in data if isinstance(d, dict)]}
