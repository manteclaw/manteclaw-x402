"""
Manteclaw x402 service — Cardano settlement variant (catalog C).

Premium composites & deep analytics: composite reports under /premium/*,
deep analytics, and local utilities. Handlers are thin async adapters over
keyless public APIs (Koios, CoinGecko, DeFiLlama, DexScreener); composite
handlers fetch parts concurrently and include a per-section error object
instead of failing wholesale when one source fails.
"""
import asyncio
import hashlib
import time
from datetime import datetime, timezone

from cardano_lib import (endpoint, _get_json, _post_json, _koios_get,
                         _safe_err,
                         _koios_post, _cg, _llama, _yields, _stables,
                         _bridges, _ds, _rpc, _first, USDM_ASSET,
                         USDM_POLICY_ID, refresh_ada_price,
                         ada_price_usd_sync,
                         _stablecoin_cg_guard_error)

MAX_SUPPLY_ADA = 45_000_000_000
USDM_NAME_HEX = USDM_ASSET.split(".", 1)[1] if "." in USDM_ASSET else ""


def _now():
    return int(time.time())


def _norm(value):
    """Normalize a gathered result: exceptions become error dicts."""
    if isinstance(value, Exception):
        return {"error": str(value)[:200]}
    return value


def _is_err(value):
    return isinstance(value, dict) and "error" in value


def _num(value, default=None):
    try:
        if value is None:
            return default
        return float(value)
    except Exception:
        return default


def _int(value, default=None):
    n = _num(value, None)
    return int(n) if n is not None else default


def _rows(data):
    """Return a list from a list-shaped or data-wrapped response."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("data", "results", "rows"):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def _lovelace_to_ada(value):
    n = _num(value, None)
    return n / 1_000_000 if n is not None else None


async def _gather(*coros):
    results = await asyncio.gather(*coros, return_exceptions=True)
    return [_norm(r) for r in results]


def _supply_from_totals(row):
    """Derive the ADA supply schedule from a Koios /totals row."""
    if not isinstance(row, dict):
        return {"error": "totals row unavailable"}
    reserves = _num(row.get("reserves"), None)
    treasury = _num(row.get("treasury"), None)
    rewards = _num(row.get("rewards"), None)
    deposits = _num(row.get("deposits_stake"), None)
    deposits_prop = _num(row.get("deposits_drep"), None)
    if deposits is None:
        deposits = _num(row.get("deposits"), None)
    total_supply = _num(row.get("total_supply"), None)
    if total_supply is None:
        total_supply = _num(row.get("supply"), None)
    issued = None
    pct_issued = None
    if reserves is not None:
        reserves_ada = reserves / 1_000_000
        issued = MAX_SUPPLY_ADA - reserves_ada
        pct_issued = round(issued / MAX_SUPPLY_ADA * 100, 4)
    circulation = None
    if total_supply is not None:
        circulation = total_supply / 1_000_000
    elif issued is not None:
        circulation = issued
        if treasury is not None:
            circulation -= treasury / 1_000_000
        if rewards is not None:
            circulation -= rewards / 1_000_000
    return {
        "epoch_no": row.get("epoch_no"),
        "max_supply_ada": MAX_SUPPLY_ADA,
        "reserves_ada": reserves / 1_000_000 if reserves is not None else None,
        "issued_ada": issued,
        "pct_issued": pct_issued,
        "treasury_ada": treasury / 1_000_000 if treasury is not None else None,
        "rewards_ada": rewards / 1_000_000 if rewards is not None else None,
        "deposits_stake_ada": deposits / 1_000_000 if deposits is not None else None,
        "deposits_proposal_ada": deposits_prop / 1_000_000 if deposits_prop is not None else None,
        "circulation_estimate_ada": circulation,
        "total_supply_lovelace": total_supply,
    }


def _cardano_chain_row(chains):
    if isinstance(chains, list):
        for row in chains:
            if isinstance(row, dict) and str(row.get("name", "")).lower() == "cardano":
                return row
        return {"error": "Cardano row not found in chains list"}
    return chains


def _yields_data(data):
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        return data["data"]
    if isinstance(data, list):
        return data
    return []


def _stable_assets(data):
    if isinstance(data, dict) and isinstance(data.get("peggedAssets"), list):
        return data["peggedAssets"]
    if isinstance(data, list):
        return data
    return []


def _circ_value(asset, field):
    """Read a circulating-style field that may be a number or a peg dict."""
    v = asset.get(field) if isinstance(asset, dict) else None
    if isinstance(v, dict):
        n = _num(v.get("peggedUSD"), None)
        if n is not None:
            return n
        total = 0.0
        seen = False
        for x in v.values():
            n = _num(x, None)
            if n is not None:
                total += n
                seen = True
        return total if seen else None
    return _num(v, None)


# ===== Composite reports /premium/* (20) =====

@endpoint("/premium/cardano-network-report", "Cardano Network Report",
          "Composite Cardano network report combining tip, epoch, totals, protocol parameters, ADA price and Cardano TVL. Use when a complete Cardano network report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_cardano_network_report():
    tip, epoch, totals, params, price, chains = await _gather(
        _koios_get("/tip"),
        _koios_get("/epoch_info"),
        _koios_get("/totals"),
        _koios_get("/epoch_params"),
        _cg("/simple/price", params={"ids": "cardano", "vs_currencies": "usd",
                                     "include_24hr_change": "true"}),
        _llama("/v2/chains"),
    )
    return {"report": "Cardano Network Report", "generated_at": _now(),
            "tip": _first(tip) if isinstance(tip, list) else tip,
            "epoch_info": _first(epoch),
            "totals": _first(totals),
            "epoch_params": _first(params),
            "ada_price": price,
            "cardano_tvl": _cardano_chain_row(chains)}


@endpoint("/premium/ada-market-report", "ADA Market Report",
          "Composite ADA market report with coin detail, 30-day price statistics, top tickers and global market data. Use when a complete ADA market report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_ada_market_report():
    detail, chart, tickers, glob = await _gather(
        _cg("/coins/cardano", params={"localization": "false", "tickers": "false",
                                      "market_data": "true", "community_data": "false",
                                      "developer_data": "false"}),
        _cg("/coins/cardano/market_chart", params={"vs_currency": "usd", "days": 30}),
        _cg("/coins/cardano/tickers"),
        _cg("/global"),
    )
    stats = {"error": "market chart unavailable"}
    if isinstance(chart, dict) and isinstance(chart.get("prices"), list) and chart["prices"]:
        prices = [p[1] for p in chart["prices"] if isinstance(p, list) and len(p) > 1]
        if prices:
            stats = {"days": 30, "points": len(prices), "first": prices[0],
                     "last": prices[-1], "min": min(prices), "max": max(prices),
                     "change_pct": round((prices[-1] - prices[0]) / prices[0] * 100, 4) if prices[0] else None}
    elif _is_err(chart):
        stats = chart
    top_tickers = tickers
    if isinstance(tickers, dict) and isinstance(tickers.get("tickers"), list):
        top_tickers = {"tickers": tickers["tickers"][:5]}
    market_data = detail.get("market_data") if isinstance(detail, dict) else detail
    return {"report": "ADA Market Report", "generated_at": _now(),
            "market_data": market_data, "chart_30d_stats": stats,
            "top_tickers": top_tickers, "global": glob}


@endpoint("/premium/cardano-defi-report", "Cardano DeFi Report",
          "Composite Cardano DeFi report with chain TVL, top protocols, top yields and DEX volume totals. Use when a complete Cardano DeFi report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_cardano_defi_report():
    chains, protocols, yields_data, dexs = await _gather(
        _llama("/v2/chains"),
        _llama("/protocols"),
        _yields("/pools"),
        _llama("/overview/dexs/Cardano"),
    )
    cardano_protocols = protocols
    if isinstance(protocols, list):
        filtered = [p for p in protocols if isinstance(p, dict)
                    and ("Cardano" in (p.get("chains") or []) or p.get("chain") == "Cardano")]
        filtered.sort(key=lambda p: _num(p.get("tvl"), 0) or 0, reverse=True)
        cardano_protocols = filtered[:10]
    pools = _yields_data(yields_data)
    cardano_yields = yields_data
    if pools:
        cy = [p for p in pools if isinstance(p, dict) and p.get("chain") == "Cardano"]
        cy.sort(key=lambda p: _num(p.get("tvlUsd"), 0) or 0, reverse=True)
        cardano_yields = cy[:10]
    dex_totals = dexs
    if isinstance(dexs, dict):
        dex_totals = {k: dexs.get(k) for k in
                      ("total24h", "total48hto24h", "total7d", "total30d",
                       "totalAllTime", "change_1d", "change_7d", "change_1m")
                      if k in dexs}
        if _is_err(dexs):
            dex_totals = dexs
    return {"report": "Cardano DeFi Report", "generated_at": _now(),
            "cardano_chain": _cardano_chain_row(chains),
            "top_protocols": cardano_protocols,
            "top_yields": cardano_yields, "dex_totals": dex_totals}


@endpoint("/premium/pool-report", "Stake Pool Report",
          "Composite stake pool report with pool info, recent history, recent blocks and delegator summary. Use when a complete stake pool report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_pool_report(pool: str):
    info, history, blocks, delegators = await _gather(
        _koios_post("/pool_info", {"_pool_bech32_ids": [pool]}),
        _koios_get("/pool_history", params={"_pool_bech32": pool}),
        _koios_get("/pool_blocks", params={"_pool_bech32": pool}),
        _koios_get("/pool_delegators_list", params={"_pool_bech32": pool}),
    )
    hist = history[:10] if isinstance(history, list) else history
    blks = blocks[:10] if isinstance(blocks, list) else blocks
    deleg_section = delegators
    if isinstance(delegators, list):
        def _stake(d):
            if isinstance(d, dict):
                return _num(d.get("live_stake"), None) or _num(d.get("amount"), 0) or 0
            return 0
        ordered = sorted(delegators, key=_stake, reverse=True)
        deleg_section = {"count": len(delegators), "top_delegators": ordered[:10]}
    return {"report": "Stake Pool Report", "generated_at": _now(), "pool": pool,
            "pool_info": _first(info), "history_last_10": hist,
            "blocks_last_10": blks, "delegators": deleg_section}


@endpoint("/premium/address-report", "Address Report",
          "Composite address report with address info and, when a stake address is present, account info and recent rewards. Use when a complete address report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_address_report(address: str):
    info = await _koios_post("/address_info", {"_addresses": [address]})
    result = {"report": "Address Report", "generated_at": _now(),
              "address": address, "address_info": _first(info)}
    row = _first(info) if isinstance(info, list) else info
    stake = row.get("stake_address") if isinstance(row, dict) else None
    if stake:
        account, rewards = await _gather(
            _koios_post("/account_info", {"_stake_addresses": [stake]}),
            _koios_post("/account_rewards", {"_stake_addresses": [stake]}),
        )
        result["stake_address"] = stake
        result["account_info"] = _first(account)
        result["account_rewards_last_10"] = rewards[-10:] if isinstance(rewards, list) else rewards
    return result


@endpoint("/premium/asset-report", "Native Asset Report",
          "Composite native asset report with asset info, summary, recent history and holder summary. Use when a complete native asset report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_asset_report(policy: str, name: str = ""):
    params = {"_asset_policy": policy, "_asset_name": name}
    info, summary, history, holders = await _gather(
        _koios_get("/asset_info", params=params),
        _koios_post("/asset_summary", params),
        _koios_get("/asset_history", params=params),
        _koios_get("/asset_addresses", params=params),
    )
    hist = history[-15:] if isinstance(history, list) else history
    holder_section = holders
    if isinstance(holders, list):
        def _qty(h):
            return _num(h.get("quantity"), 0) or 0 if isinstance(h, dict) else 0
        ordered = sorted(holders, key=_qty, reverse=True)
        holder_section = {"holder_count_seen": len(holders), "top_holders": ordered[:10]}
    return {"report": "Native Asset Report", "generated_at": _now(),
            "policy": policy, "name": name, "unit": policy + name,
            "asset_info": _first(info), "asset_summary": _first(summary),
            "history_last_15": hist, "holders": holder_section}


@endpoint("/premium/tx-report", "Transaction Report",
          "Composite transaction report combining transaction info, UTxOs and confirmation status for one hash. Use when a complete transaction report is needed in one response instead of assembling the component data from separate endpoints.", 2.0)
async def premium_tx_report(tx: str):
    info, utxos, status = await _gather(
        _koios_post("/tx_info", {"_tx_hashes": [tx]}),
        _koios_post("/tx_utxos", {"_tx_hashes": [tx], "_inputs": True}),
        _koios_post("/tx_status", {"_tx_hashes": [tx]}),
    )
    return {"report": "Transaction Report", "generated_at": _now(), "tx": tx,
            "tx_info": _first(info), "tx_utxos": _first(utxos),
            "tx_status": _first(status)}


@endpoint("/premium/gov-report", "Governance Report",
          "Composite Cardano governance report with proposal counts by status and type, committee info and DRep totals. Use when a complete governance report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_gov_report():
    proposals, committee, dreps = await _gather(
        _koios_get("/proposal_list"),
        _koios_get("/committee_info"),
        _koios_get("/drep_list"),
    )
    prop_section = proposals
    if isinstance(proposals, list):
        by_status, by_type = {}, {}
        for p in proposals:
            if not isinstance(p, dict):
                continue
            s = p.get("proposal_status") or p.get("status") or "unknown"
            t = p.get("proposal_type") or p.get("gov_action_type") or p.get("type") or "unknown"
            by_status[str(s)] = by_status.get(str(s), 0) + 1
            by_type[str(t)] = by_type.get(str(t), 0) + 1
        prop_section = {"count": len(proposals), "by_status": by_status, "by_type": by_type}
    drep_section = dreps
    if isinstance(dreps, list):
        total_power = 0.0
        seen_power = False
        for d in dreps:
            if isinstance(d, dict):
                v = _num(d.get("amount"), None)
                if v is None:
                    v = _num(d.get("voting_power"), None)
                if v is not None:
                    total_power += v
                    seen_power = True
        drep_section = {"count": len(dreps),
                        "total_voting_power": total_power if seen_power else None}
    return {"report": "Governance Report", "generated_at": _now(),
            "proposals": prop_section, "committee": _first(committee),
            "dreps": drep_section}


@endpoint("/premium/epoch-report", "Epoch Report",
          "Composite epoch report with epoch info, protocol parameters, block protocol distribution and epoch totals. Use when a complete epoch report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_epoch_report(epoch: int | None = None):
    params = {} if epoch is None else {"_epoch_no": epoch}
    info, eparams, block_proto, totals = await _gather(
        _koios_get("/epoch_info", params=params),
        _koios_get("/epoch_params", params=params),
        _koios_get("/epoch_block_protocols"),
        _koios_get("/totals", params=params),
    )
    info_row = _first(info)
    epoch_no = epoch
    if epoch_no is None and isinstance(info_row, dict):
        epoch_no = _int(info_row.get("epoch_no"), None)
    bp = block_proto
    if isinstance(block_proto, list) and epoch_no is not None:
        bp = [r for r in block_proto if isinstance(r, dict)
              and _int(r.get("epoch_no"), None) == epoch_no]
    return {"report": "Epoch Report", "generated_at": _now(),
            "epoch_no": epoch_no, "epoch_info": info_row,
            "epoch_params": _first(eparams), "epoch_block_protocol": bp,
            "totals": _first(totals)}


@endpoint("/premium/token-diligence", "Token Diligence Report",
          "Composite token diligence report aggregating DexScreener pairs, liquidity, volume and pair age for a token on any chain. Use when a complete token diligence report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_token_diligence(chain: str, token: str):
    tokens, pairs_data = await _gather(
        _ds(f"/tokens/v1/{chain}/{token}"),
        _ds(f"/token-pairs/v1/{chain}/{token}"),
    )
    pairs = []
    if isinstance(pairs_data, list):
        pairs = pairs_data
    elif isinstance(tokens, list):
        pairs = tokens
    total_liq = 0.0
    total_vol = 0.0
    oldest = None
    top_pair = None
    top_liq = -1.0
    for p in pairs:
        if not isinstance(p, dict):
            continue
        liq = _num((p.get("liquidity") or {}).get("usd"), 0) or 0 if isinstance(p.get("liquidity"), dict) else 0
        vol = _num((p.get("volume") or {}).get("h24"), 0) or 0 if isinstance(p.get("volume"), dict) else 0
        total_liq += liq
        total_vol += vol
        created = _num(p.get("pairCreatedAt"), None)
        if created is not None and (oldest is None or created < oldest):
            oldest = created
        if liq > top_liq:
            top_liq = liq
            top_pair = p
    age_days = None
    if oldest is not None:
        age_days = round((_now() * 1000 - oldest) / 86400000, 2)
    return {"report": "Token Diligence Report", "generated_at": _now(),
            "chain": chain, "token": token,
            "token_pairs_response": tokens if _is_err(tokens) else {"pair_count": len(pairs) if isinstance(tokens, list) else None},
            "pair_count": len(pairs), "total_liquidity_usd": total_liq,
            "total_volume_24h_usd": total_vol,
            "oldest_pair_created_at": oldest, "oldest_pair_age_days": age_days,
            "top_pair": top_pair}


@endpoint("/premium/market-overview", "Market Overview Report",
          "Composite market overview with global totals, trending coins, the fear and greed index and the top ten coins. Use when a complete market overview report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_market_overview():
    glob, trending, fng, markets = await _gather(
        _cg("/global"),
        _cg("/search/trending"),
        _get_json("https://api.alternative.me/fng/", params={"limit": 1}),
        _cg("/coins/markets", params={"vs_currency": "usd", "order": "market_cap_desc",
                                       "per_page": 10, "page": 1}),
    )
    trend_section = trending
    if isinstance(trending, dict) and isinstance(trending.get("coins"), list):
        trend_section = {"coins": trending["coins"][:7]}
    fng_section = fng
    if isinstance(fng, dict) and isinstance(fng.get("data"), list) and fng["data"]:
        fng_section = fng["data"][0]
    return {"report": "Market Overview Report", "generated_at": _now(),
            "global": glob, "trending_top_7": trend_section,
            "fear_greed_latest": fng_section, "top_10_markets": markets}


@endpoint("/premium/stablecoin-report", "Stablecoin Report",
          "Composite stablecoin report with the top stablecoins by circulating supply and on-chain USDM supply data. Use when a complete stablecoin report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_stablecoin_report():
    stables, summary, info = await _gather(
        _stables("/stablecoins"),
        _koios_post("/asset_summary", {"_asset_policy": USDM_POLICY_ID,
                                             "_asset_name": USDM_NAME_HEX}),
        _koios_get("/asset_info", params={"_asset_policy": USDM_POLICY_ID,
                                          "_asset_name": USDM_NAME_HEX}),
    )
    assets = _stable_assets(stables)
    top = stables
    if assets:
        ordered = sorted(assets, key=lambda a: _circ_value(a, "circulating") or 0, reverse=True)
        top = [{"name": a.get("name"), "symbol": a.get("symbol"),
                "pegType": a.get("pegType"), "price": a.get("price"),
                "circulating": a.get("circulating")} for a in ordered[:15]]
    info_row = _first(info)
    usdm_supply = {}
    if isinstance(info_row, dict):
        usdm_supply = {"total_supply": info_row.get("total_supply"),
                       "decimals": info_row.get("decimals"),
                       "mint_cnt": info_row.get("mint_cnt")}
    return {"report": "Stablecoin Report", "generated_at": _now(),
            "top_15_stablecoins": top, "usdm_asset_summary": _first(summary),
            "usdm_supply_fields": usdm_supply, "usdm_asset": USDM_ASSET}


@endpoint("/premium/yields-report", "Yields Report",
          "Composite yields report with the highest-APY global pools above one million dollars TVL and the top Cardano pools. Use when a complete yield report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_yields_report():
    data = await _yields("/pools")
    if _is_err(data):
        return {"report": "Yields Report", "generated_at": _now(),
                "global_top_10": data, "cardano_top_10": data}
    pools = _yields_data(data)
    big = [p for p in pools if isinstance(p, dict) and (_num(p.get("tvlUsd"), 0) or 0) >= 1_000_000]
    big.sort(key=lambda p: _num(p.get("apy"), 0) or 0, reverse=True)
    cardano = [p for p in pools if isinstance(p, dict) and p.get("chain") == "Cardano"]
    cardano.sort(key=lambda p: _num(p.get("apy"), 0) or 0, reverse=True)
    return {"report": "Yields Report", "generated_at": _now(),
            "global_top_10": big[:10], "cardano_top_10": cardano[:10]}


@endpoint("/premium/dex-report", "DEX Report",
          "Composite DEX report with the latest DexScreener token profiles, top boosts and latest community takeovers. Use when a complete DEX report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_dex_report():
    profiles, boosts, takeovers = await _gather(
        _ds("/token-profiles/latest/v1"),
        _ds("/token-boosts/top/v1"),
        _ds("/community-takeovers/latest/v1"),
    )
    def _cap(v):
        return v[:10] if isinstance(v, list) else v
    return {"report": "DEX Report", "generated_at": _now(),
            "token_profiles_latest_10": _cap(profiles),
            "boosts_top_10": _cap(boosts),
            "community_takeovers_latest_10": _cap(takeovers)}


@endpoint("/premium/staking-report", "Staking Report",
          "Composite staking report with latest epoch stake figures, reward and treasury totals and a stake pool list sample. Use when a complete staking report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_staking_report():
    epoch, totals, pools = await _gather(
        _koios_get("/epoch_info"),
        _koios_get("/totals"),
        _koios_get("/pool_list"),
    )
    epoch_row = _first(epoch)
    totals_row = _first(totals)
    stake_section = epoch_row
    if isinstance(epoch_row, dict):
        stake_section = {k: epoch_row.get(k) for k in
                         ("epoch_no", "active_stake", "total_stakes", "pool_count",
                          "nonce", "first_block_time", "last_block_time")
                         if k in epoch_row}
    totals_section = totals_row
    if isinstance(totals_row, dict):
        totals_section = {k: totals_row.get(k) for k in
                          ("epoch_no", "treasury", "rewards", "reserves",
                           "circulation", "supply") if k in totals_row}
    pool_section = pools
    if isinstance(pools, list):
        pool_section = {"sample_count": len(pools), "sample": pools[:10]}
    return {"report": "Staking Report", "generated_at": _now(),
            "epoch_stake": stake_section, "totals": totals_section,
            "pool_list_sample": pool_section}


@endpoint("/premium/ada-supply-report", "ADA Supply Report",
          "Composite ADA supply report deriving issued supply from Koios totals with a CoinGecko price and market cap cross-check. Use when a complete ADA supply report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_ada_supply_report():
    totals, markets = await _gather(
        _koios_get("/totals"),
        _cg("/coins/markets", params={"vs_currency": "usd", "ids": "cardano"}),
    )
    derived = _supply_from_totals(_first(totals))
    cg_row = markets[0] if isinstance(markets, list) and markets else markets
    cross = cg_row
    if isinstance(cg_row, dict):
        cross = {"current_price": cg_row.get("current_price"),
                 "market_cap": cg_row.get("market_cap"),
                 "circulating_supply": cg_row.get("circulating_supply"),
                 "total_supply": cg_row.get("total_supply"),
                 "max_supply": cg_row.get("max_supply")}
    return {"report": "ADA Supply Report", "generated_at": _now(),
            "supply": derived, "coingecko_cross_check": cross}


@endpoint("/premium/chains-comparison", "Chains Comparison Report",
          "Composite chains comparison ranking the top chains by TVL, highlighting Cardano, with prices for ADA, ETH, SOL, BTC and XRP. Use when a complete cross-chain comparison report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_chains_comparison():
    chains, prices = await _gather(
        _llama("/v2/chains"),
        _cg("/simple/price", params={"ids": "cardano,ethereum,solana,bitcoin,ripple",
                                     "vs_currencies": "usd",
                                     "include_24hr_change": "true"}),
    )
    top = chains
    if isinstance(chains, list):
        ordered = sorted([c for c in chains if isinstance(c, dict)],
                         key=lambda c: _num(c.get("tvl"), 0) or 0, reverse=True)
        top = ordered[:10]
    return {"report": "Chains Comparison Report", "generated_at": _now(),
            "top_10_chains_by_tvl": top,
            "cardano": _cardano_chain_row(chains), "prices": prices}


@endpoint("/premium/drep-report", "DRep Report",
          "Composite DRep report with DRep info, recent votes and the total registered DRep count for context. Use when a complete DRep report is needed in one response instead of assembling the component data from separate endpoints.", 4.0)
async def premium_drep_report(drep: str):
    info, votes, drep_list = await _gather(
        _koios_post("/drep_info", {"_drep_ids": [drep]}),
        _koios_get("/vote_list", params={"voter_id": f"eq.{drep}"}),
        _koios_get("/drep_list"),
    )
    recent = votes[-15:] if isinstance(votes, list) else votes
    count_section = {"drep_count": len(drep_list)} if isinstance(drep_list, list) else drep_list
    return {"report": "DRep Report", "generated_at": _now(), "drep": drep,
            "drep_info": _first(info), "votes_last_15": recent,
            "drep_list_context": count_section}


@endpoint("/premium/epoch-digest", "Epoch Digest",
          "Derived digest of the latest epoch with transaction count, block count, total fees in ADA and active stake. Use when a complete epoch digest is needed in one response instead of assembling the component data from separate endpoints.", 2.0)
async def premium_epoch_digest():
    data = await _koios_get("/epoch_info")
    if _is_err(data):
        return data
    row = _first(data)
    if not isinstance(row, dict):
        return {"error": "epoch_info row unavailable"}
    fees = _num(row.get("fees"), None)
    return {"report": "Epoch Digest", "generated_at": _now(),
            "epoch_no": row.get("epoch_no"), "tx_count": row.get("tx_count"),
            "block_count": row.get("blk_count") if "blk_count" in row else row.get("block_count"),
            "total_fees_lovelace": row.get("fees"),
            "total_fees_ada": fees / 1_000_000 if fees is not None else None,
            "active_stake": row.get("active_stake"),
            "first_block_time": row.get("first_block_time"),
            "last_block_time": row.get("last_block_time")}


@endpoint("/premium/everything-cardano", "Everything Cardano Report",
          "Flagship composite report combining trimmed Cardano network, ADA market, DeFi and governance sections in one response. Use when a single combined Cardano report is needed instead of assembling separate network, market, DeFi, staking, and governance calls.", 8.0)
async def premium_everything_cardano():
    (tip, epoch, totals, params, price, chains, detail, protocols,
     yields_data, dexs, proposals, committee, dreps) = await _gather(
        _koios_get("/tip"), _koios_get("/epoch_info"), _koios_get("/totals"),
        _koios_get("/epoch_params"),
        _cg("/simple/price", params={"ids": "cardano", "vs_currencies": "usd"}),
        _llama("/v2/chains"),
        _cg("/coins/cardano", params={"localization": "false", "tickers": "false",
                                      "market_data": "true", "community_data": "false",
                                      "developer_data": "false"}),
        _llama("/protocols"), _yields("/pools"), _llama("/overview/dexs/Cardano"),
        _koios_get("/proposal_list"), _koios_get("/committee_info"),
        _koios_get("/drep_list"),
    )
    cardano_protocols = protocols
    if isinstance(protocols, list):
        filtered = [p for p in protocols if isinstance(p, dict)
                    and ("Cardano" in (p.get("chains") or []) or p.get("chain") == "Cardano")]
        filtered.sort(key=lambda p: _num(p.get("tvl"), 0) or 0, reverse=True)
        cardano_protocols = filtered[:10]
    pools = _yields_data(yields_data)
    cardano_yields = yields_data
    if pools:
        cy = [p for p in pools if isinstance(p, dict) and p.get("chain") == "Cardano"]
        cy.sort(key=lambda p: _num(p.get("tvlUsd"), 0) or 0, reverse=True)
        cardano_yields = cy[:10]
    gov = {"proposals": ({"count": len(proposals)} if isinstance(proposals, list) else proposals),
           "committee": _first(committee),
           "dreps": ({"count": len(dreps)} if isinstance(dreps, list) else dreps)}
    market_data = detail.get("market_data") if isinstance(detail, dict) else detail
    dex_totals = dexs
    if isinstance(dexs, dict) and not _is_err(dexs):
        dex_totals = {k: dexs.get(k) for k in ("total24h", "total7d", "total30d") if k in dexs}
    return {"report": "Everything Cardano Report", "generated_at": _now(),
            "network": {"tip": _first(tip) if isinstance(tip, list) else tip,
                        "epoch_info": _first(epoch), "totals": _first(totals),
                        "epoch_params": _first(params), "ada_price": price,
                        "cardano_tvl": _cardano_chain_row(chains)},
            "market": {"market_data": market_data},
            "defi": {"cardano_chain": _cardano_chain_row(chains),
                     "top_protocols": cardano_protocols,
                     "top_yields": cardano_yields, "dex_totals": dex_totals},
            "governance": gov}


# ===== Deep analytics & utilities (32) =====

@endpoint("/analytics/pair", "DEX Pair Analytics",
          "DexScreener pair detail with computed liquidity to volume ratio, buy to sell ratio and price change summary. Use when checking how a price moved across the stated time windows before describing its momentum.", 2.0)
async def analytics_pair(chain: str, pair: str):
    data = await _ds(f"/latest/dex/pairs/{chain}/{pair}")
    if _is_err(data):
        return data
    pairs = data.get("pairs") if isinstance(data, dict) else data
    if not isinstance(pairs, list) or not pairs:
        return {"chain": chain, "pair": pair, "pair_detail": None,
                "error": "pair not found in DexScreener response"}
    p = pairs[0]
    liq = _num((p.get("liquidity") or {}).get("usd"), None) if isinstance(p.get("liquidity"), dict) else None
    vol = _num((p.get("volume") or {}).get("h24"), None) if isinstance(p.get("volume"), dict) else None
    txns = p.get("txns") if isinstance(p.get("txns"), dict) else {}
    h24 = txns.get("h24") if isinstance(txns, dict) else {}
    buys = _num((h24 or {}).get("buys"), None) if isinstance(h24, dict) else None
    sells = _num((h24 or {}).get("sells"), None) if isinstance(h24, dict) else None
    return {"chain": chain, "pair": pair, "pair_detail": p,
            "liquidity_usd": liq, "volume_24h_usd": vol,
            "liquidity_volume24_ratio": round(liq / vol, 4) if liq is not None and vol else None,
            "buys_24h": buys, "sells_24h": sells,
            "buys_sells_ratio": round(buys / sells, 4) if buys is not None and sells else None,
            "price_change": p.get("priceChange")}


@endpoint("/analytics/token-holders", "Token Holder Analytics",
          "Holder concentration analytics for a Cardano native asset with the top 25 holders and top-ten share of observed supply. Use when reviewing a token’s holder base before assessing distribution or concentration.", 4.0)
async def analytics_token_holders(policy: str, name: str = ""):
    data = await _koios_get("/asset_addresses",
                            params={"_asset_policy": policy, "_asset_name": name})
    if _is_err(data):
        return data
    holders = data if isinstance(data, list) else []
    def _qty(h):
        return _num(h.get("quantity"), 0) or 0 if isinstance(h, dict) else 0
    ordered = sorted(holders, key=_qty, reverse=True)
    total_seen = sum(_qty(h) for h in ordered)
    top10 = sum(_qty(h) for h in ordered[:10])
    return {"policy": policy, "name": name, "unit": policy + name,
            "holder_count_seen": len(ordered), "top_25": ordered[:25],
            "total_quantity_seen": total_seen,
            "top_10_share_pct": round(top10 / total_seen * 100, 4) if total_seen else None,
            "note": "Share is computed over the quantities returned in this response."}


@endpoint("/analytics/token-security", "Token Policy Profile",
          "On-chain policy profile for a Cardano native asset covering mint count, creation, minting transaction and supply; this is not a security audit. Use when reviewing a Cardano native asset’s on-chain policy profile — mint count, creation, minting transaction, and supply; this is not a security audit.", 2.0)
async def analytics_token_security(policy: str, name: str = ""):
    data = await _koios_get("/asset_info",
                            params={"_asset_policy": policy, "_asset_name": name})
    if _is_err(data):
        return data
    row = _first(data)
    if not isinstance(row, dict):
        return {"error": "asset_info row unavailable"}
    return {"policy": policy, "name": name, "unit": policy + name,
            "profile_type": "on-chain policy profile (not a security audit)",
            "mint_cnt": row.get("mint_cnt"),
            "creation_time": row.get("creation_time"),
            "minting_tx": row.get("minting_tx") or row.get("minting_tx_hash"),
            "policy_script": row.get("policy_script"),
            "minting_policy": row.get("minting_policy"),
            "token_registry_metadata": row.get("token_registry_metadata"),
            "total_supply": row.get("total_supply"),
            "decimals": row.get("decimals"),
            "fingerprint": row.get("fingerprint"),
            "fields_present": sorted([k for k in row.keys()])}


@endpoint("/analytics/ath", "All-Time High Analytics",
          "All-time high and low analytics for a CoinGecko coin including distance from the all-time high and market cap rank. Use when comparing a current price with an asset’s historical extremes.", 2.0)
async def analytics_ath(id: str = "cardano"):
    data = await _cg(f"/coins/{id}", params={"localization": "false", "tickers": "false",
                                             "market_data": "true", "community_data": "false",
                                             "developer_data": "false"})
    if _is_err(data):
        return data
    md = data.get("market_data") if isinstance(data, dict) else {}
    if not isinstance(md, dict):
        return {"error": "market_data unavailable"}
    def _usd(field):
        v = md.get(field)
        return v.get("usd") if isinstance(v, dict) else v
    current = _usd("current_price")
    guard = _stablecoin_cg_guard_error(id, current)
    if guard:
        return guard
    ath = _usd("ath")
    distance = None
    if current is not None and ath:
        distance = round((current - ath) / ath * 100, 4)
    return {"id": id, "ath": ath, "ath_date": _usd("ath_date") if False else (md.get("ath_date") or {}).get("usd") if isinstance(md.get("ath_date"), dict) else md.get("ath_date"),
            "ath_change_percentage": (md.get("ath_change_percentage") or {}).get("usd") if isinstance(md.get("ath_change_percentage"), dict) else md.get("ath_change_percentage"),
            "atl": _usd("atl"), "atl_date": (md.get("atl_date") or {}).get("usd") if isinstance(md.get("atl_date"), dict) else md.get("atl_date"),
            "current_price": current, "distance_from_ath_pct": distance,
            "market_cap_rank": data.get("market_cap_rank") if isinstance(data, dict) else None}


@endpoint("/analytics/supply-history", "Supply History Analytics",
          "Market cap history for a CoinGecko coin over a chosen window with first, last and change statistics. Use when reviewing how market cap history for a CoinGecko coin over a chosen window with first, last and change statistics changed over time rather than relying on a current snapshot.", 2.0)
async def analytics_supply_history(id: str = "cardano", days: int = 365):
    data = await _cg(f"/coins/{id}/market_chart",
                     params={"vs_currency": "usd", "days": days})
    if _is_err(data):
        return data
    caps = data.get("market_caps") if isinstance(data, dict) else None
    if not isinstance(caps, list) or not caps:
        return {"error": "market_caps series unavailable"}
    series = caps[:400]
    values = [c[1] for c in series if isinstance(c, list) and len(c) > 1]
    change = None
    if values and values[0]:
        change = round((values[-1] - values[0]) / values[0] * 100, 4)
    return {"id": id, "days": days, "market_caps": series,
            "points": len(series), "first": values[0] if values else None,
            "last": values[-1] if values else None, "change_pct": change}


@endpoint("/analytics/protocol-revenue", "Protocol Revenue Analytics",
          "DeFiLlama fee and revenue overview for a protocol with 24-hour, 7-day and 30-day totals and the recent daily chart. Use when comparing a protocol’s fees and revenue across 24-hour, 7-day, and 30-day windows.", 2.0)
async def analytics_protocol_revenue(protocol: str):
    data = await _llama(f"/overview/fees/{protocol}")
    if _is_err(data):
        return data
    if not isinstance(data, dict):
        return {"protocol": protocol, "data": data}
    chart = data.get("totalDataChart")
    return {"protocol": protocol,
            "total24h": data.get("total24h"), "total7d": data.get("total7d"),
            "total30d": data.get("total30d"), "total60d": data.get("total60d"),
            "totalAllTime": data.get("totalAllTime"),
            "change_1d": data.get("change_1d"), "change_7d": data.get("change_7d"),
            "change_1m": data.get("change_1m"),
            "chart_last_30": chart[-30:] if isinstance(chart, list) else chart}


@endpoint("/analytics/yield-history", "Yield History Analytics",
          "Full yield history for a DeFiLlama yield pool with maximum, average and current APY statistics. Use when reviewing how full yield history for a DeFiLlama yield pool with maximum, average and current APY statistics changed over time rather than relying on a current snapshot.", 2.0)
async def analytics_yield_history(pool: str):
    data = await _yields(f"/chart/{pool}")
    if _is_err(data):
        return data
    series = data.get("data") if isinstance(data, dict) else data
    if not isinstance(series, list):
        return {"pool": pool, "data": data}
    series = series[:730]
    apys = [_num(r.get("apy"), None) for r in series if isinstance(r, dict)]
    apys = [a for a in apys if a is not None]
    return {"pool": pool, "series": series, "points": len(series),
            "max_apy": max(apys) if apys else None,
            "avg_apy": round(sum(apys) / len(apys), 4) if apys else None,
            "current_apy": apys[-1] if apys else None}


@endpoint("/analytics/stablecoin-chains", "Stablecoin Chains Analytics",
          "Stablecoin circulating supply broken down by chain from DeFiLlama, trimmed to one hundred rows. Use when comparing stablecoin supply across chains or within one chain.", 2.0)
async def analytics_stablecoin_chains():
    data = await _stables("/stablecoinchains")
    if _is_err(data):
        return data
    rows = data if isinstance(data, list) else _rows(data)
    return {"chains": rows[:100], "count": len(rows[:100])}


@endpoint("/analytics/ada-dominance", "ADA Dominance Analytics",
          "ADA share of total crypto market capitalization derived from CoinGecko global and market data. Use when measuring an asset’s share of total crypto market value.", 2.0)
async def analytics_ada_dominance():
    glob, markets = await _gather(
        _cg("/global"),
        _cg("/coins/markets", params={"vs_currency": "usd", "ids": "cardano"}),
    )
    gdata = glob.get("data") if isinstance(glob, dict) else None
    pct = None
    method = None
    if isinstance(gdata, dict):
        pct_map = gdata.get("market_cap_percentage")
        if isinstance(pct_map, dict) and pct_map.get("ada") is not None:
            pct = pct_map.get("ada")
            method = "CoinGecko global market_cap_percentage.ada"
    total_mcap = None
    if isinstance(gdata, dict) and isinstance(gdata.get("total_market_cap"), dict):
        total_mcap = gdata["total_market_cap"].get("usd")
    ada_mcap = None
    if isinstance(markets, list) and markets and isinstance(markets[0], dict):
        ada_mcap = markets[0].get("market_cap")
    if pct is None and ada_mcap and total_mcap:
        pct = round(ada_mcap / total_mcap * 100, 4)
        method = "ADA market cap divided by CoinGecko global total market cap"
    return {"ada_dominance_pct": pct, "method": method,
            "ada_market_cap_usd": ada_mcap, "total_market_cap_usd": total_mcap,
            "global": glob if _is_err(glob) else None}


@endpoint("/analytics/ada-exchange-volume", "ADA Exchange Volume Analytics",
          "ADA trading volume aggregated by exchange from CoinGecko tickers, ranked with the top fifteen markets. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.", 2.0)
async def analytics_ada_exchange_volume():
    data = await _cg("/coins/cardano/tickers")
    if _is_err(data):
        return data
    tickers = data.get("tickers") if isinstance(data, dict) else None
    if not isinstance(tickers, list):
        return {"error": "tickers unavailable"}
    by_market = {}
    for t in tickers:
        if not isinstance(t, dict):
            continue
        name = (t.get("market") or {}).get("name") if isinstance(t.get("market"), dict) else None
        if not name:
            continue
        vol = _num((t.get("converted_volume") or {}).get("usd"), 0) or 0 if isinstance(t.get("converted_volume"), dict) else 0
        entry = by_market.setdefault(name, {"market": name, "volume_usd": 0.0, "ticker_count": 0})
        entry["volume_usd"] += vol
        entry["ticker_count"] += 1
    ranked = sorted(by_market.values(), key=lambda x: x["volume_usd"], reverse=True)
    return {"exchanges_top_15": ranked[:15], "exchange_count": len(ranked),
            "total_volume_usd": sum(x["volume_usd"] for x in ranked)}


@endpoint("/analytics/category-performance", "Category Performance Analytics",
          "CoinGecko coin categories ranked by 24-hour market cap change with the top and bottom ten. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.", 2.0)
async def analytics_category_performance():
    data = await _cg("/coins/categories")
    if _is_err(data):
        return data
    rows = data if isinstance(data, list) else []
    valid = [r for r in rows if isinstance(r, dict) and _num(r.get("market_cap_change_24h"), None) is not None]
    ordered = sorted(valid, key=lambda r: _num(r.get("market_cap_change_24h"), 0) or 0, reverse=True)
    return {"top_10": ordered[:10], "bottom_10": list(reversed(ordered[-10:])) if ordered else [],
            "category_count": len(rows)}


@endpoint("/analytics/staking-ratio", "Staking Ratio Analytics",
          "Share of circulating ADA supply that is actively staked, derived from Koios epoch and totals data with inputs stated. Use when reviewing validator or staking state before selecting a pool, validator, or checkpoint for a detailed lookup.", 2.0)
async def analytics_staking_ratio():
    epoch, totals = await _gather(_koios_get("/epoch_info"), _koios_get("/totals"))
    epoch_row = _first(epoch)
    totals_row = _first(totals)
    active = _num(epoch_row.get("active_stake"), None) if isinstance(epoch_row, dict) else None
    if active is None and isinstance(totals_row, dict):
        active = _num(totals_row.get("active_stake"), None)
    supply = _supply_from_totals(totals_row)
    circ_lovelace = None
    if isinstance(totals_row, dict):
        circ_lovelace = _num(totals_row.get("circulation"), None) or _num(totals_row.get("total_supply"), None) or _num(totals_row.get("supply"), None)
    ratio = None
    if active is not None and circ_lovelace:
        ratio = round(active / circ_lovelace * 100, 4)
    return {"active_stake_lovelace": active,
            "active_stake_ada": active / 1_000_000 if active is not None else None,
            "circulating_input_lovelace": circ_lovelace,
            "staking_ratio_pct": ratio,
            "inputs_used": "active_stake from latest /epoch_info; circulating input from latest /totals circulation/total_supply/supply field as present",
            "supply_derived": supply,
            "epoch_error": epoch if _is_err(epoch) else None,
            "totals_error": totals if _is_err(totals) else None}


@endpoint("/analytics/epoch-rewards", "Epoch Rewards Analytics",
          "Change in the rewards and treasury pots between the latest two Koios totals epochs, where both epochs are fetchable. Use when inspecting chain timing, blocks, or ledgers before selecting a narrower lookup.", 4.0)
async def analytics_epoch_rewards():
    latest_data = await _koios_get("/totals")
    if _is_err(latest_data):
        return latest_data
    latest = _first(latest_data)
    if not isinstance(latest, dict):
        return {"error": "totals row unavailable"}
    epoch_no = _int(latest.get("epoch_no"), None)
    result = {"latest": latest, "epoch_no": epoch_no}
    if epoch_no is None or epoch_no < 1:
        result["note"] = "Previous epoch could not be determined; single-epoch fields only."
        return result
    prev_data = await _koios_get("/totals", params={"_epoch_no": epoch_no - 1})
    prev = _first(prev_data) if not _is_err(prev_data) else None
    if not isinstance(prev, dict):
        result["previous"] = prev_data
        result["note"] = "Previous epoch totals unavailable; single-epoch fields only."
        return result
    def _delta(field):
        a, b = _num(latest.get(field), None), _num(prev.get(field), None)
        return (a - b) if a is not None and b is not None else None
    result["previous_epoch_no"] = epoch_no - 1
    result["previous"] = prev
    result["rewards_delta_lovelace"] = _delta("rewards")
    result["rewards_delta_ada"] = _lovelace_to_ada(_delta("rewards"))
    result["treasury_delta_lovelace"] = _delta("treasury")
    result["treasury_delta_ada"] = _lovelace_to_ada(_delta("treasury"))
    result["reserves_delta_lovelace"] = _delta("reserves")
    return result


@endpoint("/analytics/gov-participation", "Governance Participation Analytics",
          "Governance participation proxies from proposal, recent vote and registered DRep counts with the method stated. Use when measuring how a pool or group participated across the available governance proposals.", 4.0)
async def analytics_gov_participation():
    proposals, votes, dreps = await _gather(
        _koios_get("/proposal_list"), _koios_get("/vote_list"), _koios_get("/drep_list"))
    return {"proposal_count": len(proposals) if isinstance(proposals, list) else proposals,
            "recent_votes_page_count": len(votes) if isinstance(votes, list) else votes,
            "drep_count": len(dreps) if isinstance(dreps, list) else dreps,
            "method_note": "Proxies only: total rows returned by /proposal_list, rows in the latest /vote_list page, and total rows in /drep_list; these are counts, not unique-voter participation rates."}


@endpoint("/analytics/pool-epoch-rewards", "Pool Epoch Rewards Analytics",
          "Single-epoch stake pool history row with fees, delegator count, active stake and reward fields as reported by Koios. Use when reviewing one epoch of a Cardano stake pool’s fees, delegator count, active stake, and rewards.", 2.0)
async def analytics_pool_epoch_rewards(pool: str, epoch: int):
    data = await _koios_get("/pool_history",
                            params={"_pool_bech32": pool, "_epoch_no": epoch})
    if _is_err(data):
        return data
    row = _first(data)
    if not isinstance(row, dict):
        return {"pool": pool, "epoch_no": epoch, "row": row}
    return {"pool": pool, "epoch_no": epoch,
            "fees": row.get("fees"), "delegator_cnt": row.get("delegator_cnt"),
            "active_stake": row.get("active_stake"),
            "pool_reward": row.get("pool_reward"),
            "member_reward": row.get("member_reward"),
            "epoch_summary": row.get("epoch_summary"), "row": row}


@endpoint("/analytics/yields-cardano-top", "Cardano Yield Pools Analytics",
          "Top Cardano yield pools from DeFiLlama ranked by total value locked, limited to ten pools. Use when screening the top Cardano yield pools by TVL before selecting one for a detailed review.", 2.0)
async def analytics_yields_cardano_top():
    data = await _yields("/pools")
    if _is_err(data):
        return data
    pools = [p for p in _yields_data(data) if isinstance(p, dict) and p.get("chain") == "Cardano"]
    pools.sort(key=lambda p: _num(p.get("tvlUsd"), 0) or 0, reverse=True)
    return {"pools": pools[:10], "cardano_pool_count_seen": len(pools)}


@endpoint("/analytics/stablecoin-flows", "Stablecoin Flow Analytics",
          "Aggregate stablecoin circulating supply changes over one day, seven days and thirty days with the top movers. Use when reviewing stablecoin supply movements across chains or over time.", 2.0)
async def analytics_stablecoin_flows():
    data = await _stables("/stablecoins")
    if _is_err(data):
        return data
    assets = _stable_assets(data)
    def _change(field_now, field_prev):
        total_now, total_prev = 0.0, 0.0
        seen = False
        for a in assets:
            n, p = _circ_value(a, field_now), _circ_value(a, field_prev)
            if n is not None and p is not None:
                total_now += n
                total_prev += p
                seen = True
        return (total_now - total_prev) if seen else None
    movers = []
    for a in assets:
        now, prev = _circ_value(a, "circulating"), _circ_value(a, "circulatingPrevDay")
        if now is not None and prev is not None:
            movers.append({"name": a.get("name"), "symbol": a.get("symbol"),
                           "change_1d_usd": now - prev})
    movers.sort(key=lambda m: abs(m["change_1d_usd"]), reverse=True)
    return {"change_1d_usd": _change("circulating", "circulatingPrevDay"),
            "change_7d_usd": _change("circulating", "circulatingPrevWeek"),
            "change_30d_usd": _change("circulating", "circulatingPrevMonth"),
            "asset_count": len(assets), "top_movers_1d": movers[:10],
            "note": "Changes use circulatingPrevDay, circulatingPrevWeek and circulatingPrevMonth fields where present."}


@endpoint("/analytics/dex-rankings-cardano", "Cardano DEX Rankings Analytics",
          "Cardano DEX protocols ranked by 24-hour volume from the DeFiLlama DEX overview for Cardano. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.", 2.0)
async def analytics_dex_rankings_cardano():
    data = await _llama("/overview/dexs/Cardano")
    if _is_err(data):
        return data
    protocols = []
    if isinstance(data, dict):
        if isinstance(data.get("protocols"), list):
            protocols = data["protocols"]
        elif isinstance(data.get("breakdown24h"), dict):
            protocols = [{"name": k, "total24h": v} for k, v in data["breakdown24h"].items()]
    protocols = [p for p in protocols if isinstance(p, dict)]
    protocols.sort(key=lambda p: _num(p.get("total24h"), 0) or 0, reverse=True)
    return {"protocols_ranked": protocols, "protocol_count": len(protocols),
            "total24h": data.get("total24h") if isinstance(data, dict) else None,
            "total7d": data.get("total7d") if isinstance(data, dict) else None}


@endpoint("/util/convert", "Currency Converter",
          "Convert between ADA, USD and USDM at the live ADA price, with USDM treated as one US dollar. Use when a value is in ADA, USD and a workflow needs it expressed in uSDM.", 1.2)
async def util_convert(amount: float, from_ccy: str = "ADA", to_ccy: str = "USD"):
    await refresh_ada_price()
    price = ada_price_usd_sync()
    src, dst = from_ccy.upper(), to_ccy.upper()
    supported = {("ADA", "USD"), ("USD", "ADA"), ("ADA", "USDM"), ("USDM", "ADA"),
                 ("USD", "USDM"), ("USDM", "USD"), ("ADA", "ADA"), ("USD", "USD")}
    if (src, dst) not in supported:
        return {"error": f"unsupported conversion {src}->{dst}",
                "supported": sorted([f"{a}->{b}" for a, b in supported])}
    if src == dst:
        result, rate = amount, 1.0
    elif src == "ADA" and dst in ("USD", "USDM"):
        result, rate = amount * price, price
    elif src in ("USD", "USDM") and dst == "ADA":
        result, rate = amount / price if price else None, (1 / price if price else None)
    else:
        result, rate = amount, 1.0
    return {"amount": amount, "from": src, "to": dst, "result": result,
            "rate": rate, "ada_usd_price": price, "price_source_ts": _now(),
            "note": "USDM conversions use 1 USDM = 1 USD."}


@endpoint("/util/slot-time", "Slot Time Converter",
          "Convert a Cardano mainnet slot number to its UTC time using genesis parameters with a tip cross-check. Use when converting a Cardano slot number to its corresponding UTC time for reporting or scheduling.", 1.2)
async def util_slot_time(slot: int):
    genesis, tip = await _gather(_koios_get("/genesis"), _koios_get("/tip"))
    gen = _first(genesis)
    tip_row = _first(tip)
    start = None
    slot_length = 1
    if isinstance(gen, dict):
        start = _int(gen.get("systemStart"), None)
        if start is None:
            start = _int(gen.get("system_start"), None)
        sl = _num(gen.get("slotLength"), None)
        if sl is None:
            sl = _num(gen.get("slot_length"), None)
        if sl:
            slot_length = sl
    unix_ts = None
    method = None
    if start is not None:
        unix_ts = int(start + slot * slot_length)
        method = "genesis systemStart + slot * slotLength"
    elif isinstance(tip_row, dict):
        tip_slot = _int(tip_row.get("abs_slot"), None)
        tip_time = _int(tip_row.get("block_time"), None)
        if tip_slot is not None and tip_time is not None:
            unix_ts = tip_time - (tip_slot - slot)
            method = "derived from tip block_time and abs_slot at 1 second per slot"
    if unix_ts is None:
        return {"slot": slot, "genesis": gen, "tip": tip_row,
                "error": "could not derive slot time from genesis or tip"}
    return {"slot": slot, "unix": unix_ts,
            "iso_utc": datetime.fromtimestamp(unix_ts, tz=timezone.utc).isoformat(),
            "method": method, "slot_length_seconds": slot_length,
            "genesis_system_start": start,
            "tip_cross_check": tip_row}


@endpoint("/util/epoch-countdown", "Epoch Countdown",
          "Time remaining in the current Cardano epoch from the Koios tip, with slots remaining and estimated end time. Use when timing work around the end of the current epoch.", 1.2)
async def util_epoch_countdown():
    data = await _koios_get("/tip")
    if _is_err(data):
        return data
    tip = _first(data)
    if not isinstance(tip, dict):
        return {"error": "tip row unavailable"}
    epoch_slot = _int(tip.get("epoch_slot"), None)
    remaining = 432000 - epoch_slot if epoch_slot is not None else None
    now_ts = _now()
    return {"epoch_no": tip.get("epoch_no"), "epoch_slot": epoch_slot,
            "slots_remaining": remaining,
            "est_seconds_remaining": remaining,
            "est_end_unix": now_ts + remaining if remaining is not None else None,
            "est_end_utc": datetime.fromtimestamp(now_ts + remaining, tz=timezone.utc).isoformat() if remaining is not None else None,
            "epoch_progress_pct": round(epoch_slot / 432000 * 100, 4) if epoch_slot is not None else None,
            "tip": tip}


_BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _bech32_polymod(values):
    chk = 1
    gen = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3]
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1ffffff) << 5 ^ v
        for i in range(5):
            if (top >> i) & 1:
                chk ^= gen[i]
    return chk


def _bech32_hrp_expand(hrp):
    return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]


def _bech32_decode(bech):
    """Pure-python BIP-173 bech32 decode; returns (hrp, data5) or (None, None)."""
    if not isinstance(bech, str) or not bech or len(bech) > 90:
        return None, None
    if bech.lower() != bech and bech.upper() != bech:
        return None, None
    bech = bech.lower()
    pos = bech.rfind("1")
    if pos < 1 or pos + 7 > len(bech):
        return None, None
    hrp = bech[:pos]
    try:
        data = [_BECH32_CHARSET.index(c) for c in bech[pos + 1:]]
    except ValueError:
        return None, None
    if _bech32_polymod(_bech32_hrp_expand(hrp) + data) != 1:
        return None, None
    return hrp, data[:-6]


def _convertbits(data, frombits, tobits, pad=True):
    acc, bits, ret = 0, 0, []
    maxv = (1 << tobits) - 1
    for value in data:
        if value < 0 or value >> frombits:
            return None
        acc = (acc << frombits) | value
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if pad:
        if bits:
            ret.append((acc << (tobits - bits)) & maxv)
    elif bits >= frombits or ((acc << (tobits - bits)) & maxv):
        return None
    return ret


@endpoint("/util/address-validate", "Address Validator",
          "Validate a Cardano bech32 address locally and report its network and address type guess without any network call. Use when checking an address or identifier’s format before using it in a lookup or workflow.", 1.2)
async def util_address_validate(address: str):
    result = {"address": address, "valid": False, "network": None, "type_guess": None}
    try:
        try:
            from pycardano import Address as _PCAddress
            parsed = _PCAddress.from_primitive(address)
            result["valid"] = True
            result["decoder"] = "pycardano"
            result["network"] = "mainnet" if str(getattr(parsed, "network", "")).lower().find("main") >= 0 else "testnet"
        except Exception:
            hrp, data5 = _bech32_decode(address.strip())
            if hrp is None or data5 is None:
                result["decoder"] = "pure-python bech32"
                return result
            payload = _convertbits(data5, 5, 8, pad=False)
            if payload is None:
                result["decoder"] = "pure-python bech32"
                return result
            result["valid"] = True
            result["decoder"] = "pure-python bech32"
            result["hrp"] = hrp
            result["payload_bytes"] = len(payload)
            if hrp.startswith("addr_test"):
                result["network"] = "testnet"
            elif hrp.startswith("addr"):
                result["network"] = "mainnet"
            elif hrp.startswith("stake_test"):
                result["network"] = "testnet"
            elif hrp.startswith("stake"):
                result["network"] = "mainnet"
            if hrp.startswith("stake"):
                result["type_guess"] = "stake/reward address"
            elif hrp.startswith("addr"):
                result["type_guess"] = "payment address"
            else:
                result["type_guess"] = "unknown hrp"
            return result
        # pycardano succeeded: refine guesses from the string form.
        low = address.strip().lower()
        if low.startswith("addr_test"):
            result["network"] = "testnet"
            result["type_guess"] = "payment address"
        elif low.startswith("addr"):
            result["network"] = "mainnet"
            result["type_guess"] = "payment address"
        elif low.startswith("stake"):
            result["network"] = "testnet" if low.startswith("stake_test") else "mainnet"
            result["type_guess"] = "stake/reward address"
        return result
    except Exception as e:
        result["valid"] = False
        result["error"] = _safe_err(e)
        return result


@endpoint("/util/policy-id", "Policy ID Calculator",
          "Compute a Cardano native script policy ID from script CBOR hex by hashing the type byte prefix plus script bytes with blake2b-224. Use when deriving a Cardano policy ID from a native script before using that ID in an asset or policy lookup.", 2.0)
async def util_policy_id(script_cbor: str):
    try:
        raw = bytes.fromhex(script_cbor.strip())
    except Exception:
        return {"error": "script_cbor is not valid hex"}
    digest = hashlib.blake2b(b"\x00" + raw, digest_size=28).hexdigest()
    return {"policy_id": digest, "script_byte_length": len(raw),
            "method": "blake2b-224 of 0x00 type byte prefix + script CBOR bytes"}


@endpoint("/util/unit-decode", "Asset Unit Decoder",
          "Decode a Cardano asset unit into its policy ID, asset name hex, UTF-8 name and CIP-67 label candidate. Use when breaking a Cardano asset unit into its policy and asset-name parts before an asset lookup.", 1.2)
async def util_unit_decode(unit: str):
    unit = unit.strip()
    policy = unit[:56]
    name_hex = unit[56:]
    result = {"unit": unit, "policy_id": policy, "asset_name_hex": name_hex}
    if name_hex:
        if len(name_hex) % 2 != 0:
            result["name_utf8"] = None
            result["error"] = "asset name hex has odd length"
        else:
            try:
                raw = bytes.fromhex(name_hex)
                result["asset_name_utf8"] = raw.decode("utf-8", "replace")
                result["asset_name_bytes"] = len(raw)
                if len(raw) >= 4:
                    result["label_candidate_hex"] = raw[:4].hex()
                    if name_hex.lower().startswith("0014df10"):
                        result["cip67_note"] = "CIP-67 label 420 (fungible token reference)"
            except Exception as e:
                result["error"] = _safe_err(e)
    else:
        result["asset_name_utf8"] = ""
        result["asset_name_bytes"] = 0
    return result


@endpoint("/util/tx-size", "Transaction Size Estimator",
          "Estimate the minimum fee for a Cardano transaction from its CBOR hex size using current protocol fee parameters. Use when estimating the minimum fee for a Cardano transaction from its encoded size before finalising its inputs.", 2.0)
async def util_tx_size(tx_cbor: str):
    try:
        raw = bytes.fromhex(tx_cbor.strip())
    except Exception:
        return {"error": "tx_cbor is not valid hex"}
    size = len(raw)
    min_fee = 155381 + 44 * size
    return {"size_bytes": size, "min_fee_lovelace": min_fee,
            "min_fee_ada": min_fee / 1_000_000,
            "params": {"minFeeA": 44, "minFeeB": 155381},
            "formula": "min_fee = 155381 + 44 * size_bytes"}


@endpoint("/cardano/epoch/countdown", "Epoch Countdown (Chain View)",
          "Current Cardano epoch countdown framed as chain data with epoch, slot and block height from the Koios tip. Use when timing work around the end of the current epoch.", 1.2)
async def cardano_epoch_countdown():
    data = await _koios_get("/tip")
    if _is_err(data):
        return data
    tip = _first(data)
    if not isinstance(tip, dict):
        return {"error": "tip row unavailable"}
    epoch_slot = _int(tip.get("epoch_slot"), None)
    remaining = 432000 - epoch_slot if epoch_slot is not None else None
    now_ts = _now()
    return {"epoch_no": tip.get("epoch_no"), "epoch_slot": epoch_slot,
            "abs_slot": tip.get("abs_slot"), "block_height": tip.get("block_no"),
            "block_hash": tip.get("hash"), "slots_remaining": remaining,
            "est_seconds_remaining": remaining,
            "est_end_unix": now_ts + remaining if remaining is not None else None,
            "est_end_utc": datetime.fromtimestamp(now_ts + remaining, tz=timezone.utc).isoformat() if remaining is not None else None,
            "epoch_progress_pct": round(epoch_slot / 432000 * 100, 4) if epoch_slot is not None else None}


@endpoint("/cardano/blocks/stats", "Block Statistics",
          "Statistics over the latest Koios blocks page including transaction totals, size totals and average transactions per block. Use when reviewing the most recent blocks before selecting one for a detailed lookup.", 2.0)
async def cardano_blocks_stats():
    data = await _koios_get("/blocks")
    if _is_err(data):
        return data
    blocks = data if isinstance(data, list) else []
    total_tx = 0
    total_size = 0
    times = []
    for b in blocks:
        if not isinstance(b, dict):
            continue
        total_tx += _int(b.get("tx_count"), None) or _int(b.get("num_tx"), 0) or 0
        total_size += _int(b.get("size"), None) or _int(b.get("block_size"), 0) or 0
        t = b.get("block_time")
        if t is not None:
            times.append(t)
    count = len(blocks)
    return {"block_count": count, "total_tx_count": total_tx,
            "total_size_bytes": total_size,
            "avg_tx_per_block": round(total_tx / count, 4) if count else None,
            "avg_size_bytes": round(total_size / count, 2) if count else None,
            "earliest_block_time": min(times) if times else None,
            "latest_block_time": max(times) if times else None}


@endpoint("/ada/supply-schedule", "ADA Supply Schedule",
          "ADA issuance schedule derived from Koios totals with maximum supply, reserves, treasury, rewards, deposits and circulation estimates. Use when reviewing ADA’s issuance schedule and circulation estimates derived from current chain totals.", 4.0)
async def ada_supply_schedule():
    totals, markets = await _gather(
        _koios_get("/totals"),
        _cg("/coins/markets", params={"vs_currency": "usd", "ids": "cardano"}),
    )
    row = _first(totals)
    derived = _supply_from_totals(row)
    if derived.get("circulation_estimate_ada") is None and isinstance(markets, list) and markets:
        cg_circ = _num(markets[0].get("circulating_supply"), None) if isinstance(markets[0], dict) else None
        if cg_circ is not None:
            derived["circulation_estimate_ada"] = cg_circ
            derived["circulation_source"] = "CoinGecko circulating_supply fallback"
    issued = derived.get("issued_ada")
    derived["remaining_to_issue_ada"] = (MAX_SUPPLY_ADA - issued) if issued is not None else None
    if isinstance(row, dict):
        derived["deposits_total_ada"] = None
        dep = _num(row.get("deposits_stake"), None)
        dep2 = _num(row.get("deposits_drep"), None)
        parts = [x for x in (dep, dep2) if x is not None]
        if parts:
            derived["deposits_total_ada"] = sum(parts) / 1_000_000
    derived["totals_error"] = totals if _is_err(totals) else None
    return derived


@endpoint("/defi/cardano/stablecoin-tvl", "Cardano Stablecoin TVL",
          "Stablecoins with a Cardano balance presence from DeFiLlama, with per-asset Cardano circulating amounts and the total. Use when comparing protocol or chain traction using total value locked rather than price alone.", 2.0)
async def defi_cardano_stablecoin_tvl():
    data = await _stables("/stablecoins")
    if _is_err(data):
        return data
    assets = _stable_assets(data)
    found = []
    total = 0.0
    for a in assets:
        if not isinstance(a, dict):
            continue
        balances = a.get("chainBalances")
        cardano_value = None
        if isinstance(balances, dict) and "Cardano" in balances:
            entry = balances.get("Cardano")
            if isinstance(entry, dict):
                current = entry.get("current")
                if isinstance(current, dict):
                    cardano_value = _circ_value({"x": current}, "x")
                elif current is not None:
                    cardano_value = _num(current, None)
                if cardano_value is None:
                    cardano_value = _num(entry.get("circulating"), None)
            else:
                cardano_value = _num(entry, None)
        if cardano_value is not None:
            found.append({"name": a.get("name"), "symbol": a.get("symbol"),
                          "cardano_circulating": cardano_value})
            total += cardano_value
    found.sort(key=lambda x: x["cardano_circulating"], reverse=True)
    return {"assets_with_cardano_presence": found, "asset_count": len(found),
            "total_cardano_circulating_usd": total}


@endpoint("/market/coin/mcap-history", "Coin Market Cap History",
          "Market cap history for any CoinGecko coin over a chosen window with first, last and change statistics. Use when reviewing how market cap history for any CoinGecko coin over a chosen window with first, last and change statistics changed over time rather than relying on a current snapshot.", 2.0)
async def market_coin_mcap_history(id: str, days: int = 90):
    data = await _cg(f"/coins/{id}/market_chart",
                     params={"vs_currency": "usd", "days": days})
    if _is_err(data):
        return data
    caps = data.get("market_caps") if isinstance(data, dict) else None
    if not isinstance(caps, list) or not caps:
        return {"error": "market_caps series unavailable"}
    series = caps[:400]
    values = [c[1] for c in series if isinstance(c, list) and len(c) > 1]
    change = None
    if values and values[0]:
        change = round((values[-1] - values[0]) / values[0] * 100, 4)
    return {"id": id, "days": days, "market_caps": series,
            "points": len(series), "first": values[0] if values else None,
            "last": values[-1] if values else None, "change_pct": change}


@endpoint("/premium/whale-pools", "Whale Pools Report",
          "Report ranking the first twenty-five pools from the Koios pool list sample by live stake with fees and saturation context. Use when a complete whale pools report is needed in one response instead of assembling the component data from separate endpoints.", 8.0)
async def premium_whale_pools():
    pool_list, epoch = await _gather(_koios_get("/pool_list"), _koios_get("/epoch_info"))
    if _is_err(pool_list):
        return {"report": "Whale Pools Report", "generated_at": _now(),
                "pool_list": pool_list}
    rows = pool_list if isinstance(pool_list, list) else []
    sample = rows[:25]
    ids = []
    for r in sample:
        if isinstance(r, dict):
            pid = r.get("pool_id_bech32") or r.get("pool_id") or r.get("pool_bech32")
            if pid:
                ids.append(pid)
    infos = await _koios_post("/pool_info", {"_pool_bech32_ids": ids[:25]}) if ids else {"error": "no pool ids in sampled page"}
    info_rows = infos if isinstance(infos, list) else []
    epoch_row = _first(epoch)
    active_stake = _num(epoch_row.get("active_stake"), None) if isinstance(epoch_row, dict) else None
    ranked = []
    for r in info_rows:
        if not isinstance(r, dict):
            continue
        live = _num(r.get("live_stake"), None)
        meta = r.get("meta_json") if isinstance(r.get("meta_json"), dict) else {}
        ranked.append({
            "pool_id_bech32": r.get("pool_id_bech32"),
            "ticker": (meta or {}).get("ticker") or r.get("ticker"),
            "name": (meta or {}).get("name") or r.get("name"),
            "live_stake_lovelace": live,
            "live_stake_ada": live / 1_000_000 if live is not None else None,
            "live_delegators": r.get("live_delegators"),
            "margin": r.get("margin"),
            "fixed_cost": r.get("fixed_cost"),
            "saturation_pct": round(live / active_stake * 100, 4) if live is not None and active_stake else None,
        })
    ranked.sort(key=lambda x: _num(x.get("live_stake_lovelace"), 0) or 0, reverse=True)
    return {"report": "Whale Pools Report (sampled pool_list page only)",
            "generated_at": _now(),
            "note": "Ranking covers only the first 25 entries of the Koios /pool_list first page, not all registered pools.",
            "sampled_count": len(sample), "info_count": len(info_rows),
            "epoch_active_stake_lovelace": active_stake,
            "top_15_by_live_stake": ranked[:15]}


@endpoint("/premium/full-audit-token", "Full Token Audit Report",
          "Combined factual audit-style report for a Cardano native asset covering supply, mint history, holder concentration, market presence and registry metadata. Use when a complete full token audit report is needed in one response instead of assembling the component data from separate endpoints.", 8.0)
async def premium_full_audit_token(policy: str, name: str = ""):
    unit = policy + name
    params = {"_asset_policy": policy, "_asset_name": name}
    info, summary, history, holders, ds_pairs, registry = await _gather(
        _koios_get("/asset_info", params=params),
        _koios_post("/asset_summary", params),
        _koios_get("/asset_history", params=params),
        _koios_get("/asset_addresses", params=params),
        _ds(f"/tokens/v1/cardano/{unit}"),
        _get_json(f"https://tokens.cardano.org/metadata/{unit}"),
    )
    info_row = _first(info)
    hist = history if isinstance(history, list) else []
    mint_events = [h for h in hist if isinstance(h, dict)
                   and ((_num(h.get("quantity"), 0) or 0) > 0)]
    holder_section = holders
    top1_pct = None
    top10_pct = None
    if isinstance(holders, list):
        def _qty(h):
            return _num(h.get("quantity"), 0) or 0 if isinstance(h, dict) else 0
        ordered = sorted(holders, key=_qty, reverse=True)
        total_seen = sum(_qty(h) for h in ordered)
        if total_seen:
            top1_pct = round(_qty(ordered[0]) / total_seen * 100, 4) if ordered else None
            top10_pct = round(sum(_qty(h) for h in ordered[:10]) / total_seen * 100, 4)
        holder_section = {"holder_count_seen": len(ordered), "top_holders": ordered[:10],
                          "total_quantity_seen": total_seen}
    pairs = ds_pairs if isinstance(ds_pairs, list) else []
    total_liq = 0.0
    for p in pairs:
        if isinstance(p, dict) and isinstance(p.get("liquidity"), dict):
            total_liq += _num(p["liquidity"].get("usd"), 0) or 0
    registry_section = registry
    if isinstance(registry, dict) and not _is_err(registry):
        registry_section = {"present": True, "subject": registry.get("subject"),
                            "name": registry.get("name"), "ticker": registry.get("ticker"),
                            "decimals": registry.get("decimals"),
                            "policy": registry.get("policy")}
    elif _is_err(registry):
        registry_section = {"present": False, "lookup": registry}
    checks = [
        {"check": "total_supply_reported", "value": info_row.get("total_supply") if isinstance(info_row, dict) else None},
        {"check": "mint_event_count_in_history", "value": len(mint_events)},
        {"check": "history_record_count", "value": len(hist)},
        {"check": "holder_count_seen", "value": holder_section.get("holder_count_seen") if isinstance(holder_section, dict) else None},
        {"check": "top_1_holder_share_pct_of_seen", "value": top1_pct},
        {"check": "top_10_holder_share_pct_of_seen", "value": top10_pct},
        {"check": "dex_pair_count_cardano", "value": len(pairs)},
        {"check": "dex_total_liquidity_usd", "value": total_liq},
        {"check": "token_registry_metadata_present", "value": registry_section.get("present") if isinstance(registry_section, dict) else None},
        {"check": "mint_cnt_reported", "value": info_row.get("mint_cnt") if isinstance(info_row, dict) else None},
    ]
    return {"report": "Full Token Audit Report", "generated_at": _now(),
            "policy": policy, "name": name, "unit": unit,
            "asset_info": info_row, "asset_summary": _first(summary),
            "mint_history": {"record_count": len(hist), "mint_event_count": len(mint_events),
                             "events": hist[:50]},
            "holder_concentration": holder_section,
            "market_presence": {"pair_count": len(pairs), "total_liquidity_usd": total_liq,
                                "pairs": pairs[:10],
                                "source_error": ds_pairs if _is_err(ds_pairs) else None},
            "token_registry_metadata": registry_section,
            "checks": checks}
