"""
Manteclaw x402 — Polygon catalog B: DeFi and DEX data.

60 endpoints. Sources (all keyless, live-verified Dec 11, 2026):
DeFiLlama (chain=Polygon across TVL / protocols / DEX volume / fees /
yields / stablecoins), DexScreener (chainId=polygon) and
GeckoTerminal (network polygon_pos), plus two on-chain reads —
Aave V3's reserve list and QuickSwap/Uniswap pool lookups via Bor RPC.
"""
from polygon_lib import (
    endpoint, _rpc, _eth_call, _get_json, _first, _cap_list, _cached,
    _sel, _enc_addr, _dec_addr, _dec_uint, _hex_int,
    LLAMA_BASE, YIELDS_BASE, STABLES_BASE, DS_BASE, GT_BASE, CG_BASE,
    AAVE_V3_POOL, UNISWAP_V3_FACTORY, QUICKSWAP_V2_FACTORY,
    _sane_ds_pairs, _flag_pair_sanity, _stablecoin_guard_error,
    _flag_gt_pool_sanity, _gt_token_price,
)

_LLAMA_CHAIN = "Polygon"


async def _llama_protocols():
    return await _cached("llama_protocols", 600, lambda: _get_json(
        LLAMA_BASE + "/protocols"))


async def _polygon_protocols():
    data = await _llama_protocols()
    if not isinstance(data, list):
        return data
    out = []
    for p in data:
        tvl = (p.get("chainTvls") or {}).get(_LLAMA_CHAIN)
        if tvl:
            out.append({"name": p.get("name"), "slug": p.get("slug"),
                        "symbol": p.get("symbol"),
                        "category": p.get("category"),
                        "polygon_tvl_usd": tvl,
                        "total_tvl_usd": p.get("tvl"),
                        "change_1d": p.get("change_1d"),
                        "change_7d": p.get("change_7d")})
    out.sort(key=lambda x: x["polygon_tvl_usd"], reverse=True)
    return out


async def _chain_tvl_history():
    return await _cached("llama_tvl_polygon", 300, lambda: _get_json(
        LLAMA_BASE + "/v2/historicalChainTvl/Polygon"))


def _tvl_tail(hist, days):
    if not isinstance(hist, list) or not hist:
        return None
    return hist[-days:] if days else hist


# ===== defi (36) =====

@endpoint("/defi/tvl", "Polygon TVL",
          "Polygon's current total value locked from DeFiLlama, with 1d / 7d / 30d changes computed from the daily history. Use when reviewing how Polygon's current total value locked changed over time rather than relying on a current snapshot.",
          0.01, "defi")
async def defi_tvl():
    hist = await _chain_tvl_history()
    if not isinstance(hist, list) or not hist:
        return {"error": "TVL history unavailable"}
    cur = hist[-1]["tvl"]
    def chg(days):
        if len(hist) > days and hist[-1 - days]["tvl"]:
            return round(100 * (cur - hist[-1 - days]["tvl"]) / hist[-1 - days]["tvl"], 2)
        return None
    return {"chain": "Polygon", "tvl_usd": cur,
            "change_1d_pct": chg(1), "change_7d_pct": chg(7),
            "change_30d_pct": chg(30),
            "as_of": hist[-1].get("date")}


@endpoint("/defi/tvl/history", "Polygon TVL History",
          "Daily Polygon TVL history from DeFiLlama. Query: days (default 30, max 365). Use when reviewing how daily Polygon TVL history changed over time rather than relying on a current snapshot.",
          0.01, "defi")
async def defi_tvl_history(days: int = 30):
    days = max(1, min(int(days), 365))
    hist = await _chain_tvl_history()
    if not isinstance(hist, list):
        return hist
    return {"chain": "Polygon", "days": days,
            "history": _tvl_tail(hist, days)}


@endpoint("/defi/chains", "Chain TVL Rankings",
          "All-chain TVL table from DeFiLlama with Polygon's rank and share called out. Use when comparing DeFi value across chains before selecting one for a detailed review.",
          0.01, "defi")
async def defi_chains():
    data = await _cached("llama_chains", 300, lambda: _get_json(
        LLAMA_BASE + "/v2/chains"))
    if not isinstance(data, list):
        return data
    ranked = sorted(data, key=lambda c: c.get("tvl") or 0, reverse=True)
    total = sum(c.get("tvl") or 0 for c in ranked)
    poly_rank = next((i + 1 for i, c in enumerate(ranked)
                      if c.get("name") == "Polygon"), None)
    poly = next((c for c in ranked if c.get("name") == "Polygon"), None)
    return {"total_chains": len(ranked), "total_tvl_usd": round(total, 2),
            "polygon_rank": poly_rank,
            "polygon_tvl_usd": poly.get("tvl") if poly else None,
            "polygon_share_pct": round(100 * poly["tvl"] / total, 3) if poly and total else None,
            "top_10": [{"name": c.get("name"), "tvl_usd": c.get("tvl")}
                       for c in ranked[:10]]}


@endpoint("/defi/protocols", "Protocols on Polygon",
          "Protocols deployed on Polygon ranked by their Polygon TVL (DeFiLlama index). Query: count (default 50, max 100). Use when inspecting one DeFi protocol’s value, chains, or methodology before comparing it with peers.",
          0.02, "defi")
async def defi_protocols(count: int = 50):
    count = max(1, min(int(count), 100))
    rows = await _polygon_protocols()
    if isinstance(rows, dict):
        return rows
    return {"count": len(rows[:count]), "total_on_polygon": len(rows),
            "protocols": rows[:count]}


@endpoint("/defi/protocols/count", "Protocol Count on Polygon",
          "How many protocols in the DeFiLlama index hold TVL on Polygon, and their combined Polygon TVL. Use when inspecting one DeFi protocol’s value, chains, or methodology before comparing it with peers.",
          0.01, "defi")
async def defi_protocols_count():
    rows = await _polygon_protocols()
    if isinstance(rows, dict):
        return rows
    return {"protocols_on_polygon": len(rows),
            "combined_polygon_tvl_usd": round(
                sum(r["polygon_tvl_usd"] for r in rows), 2)}


@endpoint("/defi/protocol/{slug}", "Protocol Detail",
          "One protocol's DeFiLlama detail with the Polygon TVL section and recent Polygon history. Path: slug (e.g. aave-v3, quickswap, uniswap-v3). Use when reviewing how protocol's DeFiLlama detail with the Polygon TVL section and recent Polygon history changed over time rather than relying on a current snapshot.",
          0.02, "defi")
async def defi_protocol(slug: str):
    data = await _get_json(LLAMA_BASE + f"/protocol/{slug}")
    if not isinstance(data, dict) or "error" in data:
        return data
    ct = data.get("currentChainTvls") or {}
    hist = ((data.get("chainTvls") or {}).get("Polygon") or {}).get("tvl") or []
    return {"name": data.get("name"), "slug": slug,
            "description": data.get("description"),
            "url": data.get("url"), "category": data.get("category"),
            "polygon_tvl_usd": ct.get("Polygon"),
            "total_tvl_usd": ct.get("total"),
            "polygon_tvl_history_tail": hist[-14:],
            "chains": list(ct.keys())}


@endpoint("/defi/protocol/{slug}/tvl", "Protocol Polygon TVL",
          "One protocol's Polygon TVL only: current value plus the last 30 daily points. Path: slug. Use when comparing protocol or chain traction using total value locked rather than price alone.",
          0.01, "defi")
async def defi_protocol_tvl(slug: str):
    data = await _get_json(LLAMA_BASE + f"/protocol/{slug}")
    if not isinstance(data, dict) or "error" in data:
        return data
    ct = data.get("currentChainTvls") or {}
    hist = ((data.get("chainTvls") or {}).get("Polygon") or {}).get("tvl") or []
    return {"slug": slug, "name": data.get("name"),
            "polygon_tvl_usd": ct.get("Polygon"),
            "history_tail": hist[-30:]}


@endpoint("/defi/protocol/{slug}/chains", "Protocol Chains Breakdown",
          "Per-chain TVL breakdown for one protocol from DeFiLlama (current chainTvls), with the Polygon figure highlighted. Path: slug. Use when inspecting one DeFi protocol’s value, chains, or methodology before comparing it with peers.",
          0.02, "defi")
async def defi_protocol_chains(slug: str):
    data = await _get_json(LLAMA_BASE + f"/protocol/{slug}")
    if not isinstance(data, dict) or "error" in data:
        return data
    ct = data.get("currentChainTvls") or {}
    chains = [{"chain": k, "tvl_usd": v} for k, v in ct.items()
              if isinstance(v, (int, float))]
    chains.sort(key=lambda x: x["tvl_usd"], reverse=True)
    return {"slug": slug, "name": data.get("name"),
            "polygon_tvl_usd": ct.get("Polygon"),
            "total_tvl_usd": data.get("tvl"),
            "chains": chains[:25]}


async def _protocol_summary(slug, label):
    data = await _get_json(LLAMA_BASE + f"/protocol/{slug}")
    if not isinstance(data, dict) or "error" in data:
        return data
    ct = data.get("currentChainTvls") or {}
    return {"protocol": label, "slug": slug,
            "polygon_tvl_usd": ct.get("Polygon"),
            "total_tvl_usd": ct.get("total"),
            "description": data.get("description"),
            "url": data.get("url")}


@endpoint("/defi/aave", "Aave on Polygon",
          "Aave's deployment on Polygon (DeFiLlama aave-v3): Polygon TVL vs global TVL. Use when comparing Aave’s Polygon TVL with its global TVL before a protocol-level review.",
          0.01, "defi")
async def defi_aave():
    return await _protocol_summary("aave-v3", "Aave V3")


@endpoint("/defi/quickswap", "QuickSwap Overview",
          "QuickSwap on Polygon (DeFiLlama): Polygon TVL vs global TVL. Use when comparing QuickSwap’s Polygon TVL with its global TVL before a protocol-level review.",
          0.01, "defi")
async def defi_quickswap():
    return await _protocol_summary("quickswap", "QuickSwap")


@endpoint("/defi/uniswap", "Uniswap on Polygon",
          "Uniswap's deployment on Polygon (DeFiLlama uniswap-v3): Polygon TVL vs global TVL. Use when comparing Uniswap’s Polygon TVL with its global TVL before a protocol-level review.",
          0.01, "defi")
async def defi_uniswap():
    return await _protocol_summary("uniswap-v3", "Uniswap V3")


@endpoint("/defi/curve", "Curve on Polygon",
          "Curve's deployment on Polygon (DeFiLlama curve-dex): Polygon TVL vs global TVL. Use when comparing Curve’s Polygon TVL with its global TVL before a protocol-level review.",
          0.01, "defi")
async def defi_curve():
    return await _protocol_summary("curve-dex", "Curve")


@endpoint("/defi/balancer", "Balancer on Polygon",
          "Balancer's deployment on Polygon (DeFiLlama balancer-v2): Polygon TVL vs global TVL. Use when comparing Balancer’s Polygon TVL with its global TVL before a protocol-level review.",
          0.01, "defi")
async def defi_balancer():
    return await _protocol_summary("balancer-v2", "Balancer V2")


@endpoint("/defi/compound", "Compound on Polygon",
          "Compound's deployment on Polygon (DeFiLlama compound-v3): Polygon TVL vs global TVL. Use when comparing Compound’s Polygon TVL with its global TVL before a protocol-level review.",
          0.01, "defi")
async def defi_compound():
    return await _protocol_summary("compound-v3", "Compound V3")


@endpoint("/defi/polymarket", "Polymarket Overview",
          "Polymarket (DeFiLlama) — the prediction market that settles on Polygon: TVL and description. Use when checking Polymarket’s TVL and profile as the prediction market that settles on Polygon.",
          0.01, "defi")
async def defi_polymarket():
    return await _protocol_summary("polymarket", "Polymarket")


@endpoint("/defi/dexs/overview", "Polygon DEX Volume Overview",
          "Aggregate DEX volume on Polygon from DeFiLlama: 24h / 7d / 30d totals and changes. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          0.01, "defi")
async def defi_dexs_overview():
    data = await _cached("llama_dexs_polygon", 300, lambda: _get_json(
        LLAMA_BASE + "/overview/dexs/polygon",
        params={"excludeTotalDataChart": "true",
                "excludeTotalDataChartBreakdown": "true"}))
    if not isinstance(data, dict) or "error" in data:
        return data
    keep = ["total24h", "total48hto24h", "total7d", "total14dto7d",
            "total30d", "total60dto30d", "change_1d", "change_7d",
            "change_1m", "totalAllTime"]
    return {"chain": "Polygon", **{k: data.get(k) for k in keep}}


@endpoint("/defi/dexs/protocols", "Polygon DEX Volume by Protocol",
          "DEX volume breakdown on Polygon (DeFiLlama): the top protocols by 24h volume with 7d/30d context. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          0.01, "defi")
async def defi_dexs_protocols():
    data = await _cached("llama_dexs_polygon_bd", 300, lambda: _get_json(
        LLAMA_BASE + "/overview/dexs/polygon",
        params={"excludeTotalDataChart": "true"}))
    if not isinstance(data, dict) or "error" in data:
        return data
    bd = data.get("breakdown24h") or {}
    rows = []
    for name, per_chain in bd.items():
        if isinstance(per_chain, dict):
            vol = per_chain.get("Polygon")
            if vol:
                rows.append({"protocol": name, "volume_24h_usd": vol})
    rows.sort(key=lambda x: x["volume_24h_usd"], reverse=True)
    return {"chain": "Polygon", "protocols": len(rows),
            "top": rows[:25]}


@endpoint("/defi/dexs/{protocol}", "DEX Protocol Volume",
          "One DEX protocol's volume profile from DeFiLlama (all chains, with the Polygon figure where reported). Path: protocol slug. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          0.01, "defi")
async def defi_dexs_protocol(protocol: str):
    data = await _get_json(LLAMA_BASE + f"/summary/dexs/{protocol}")
    if not isinstance(data, dict) or "error" in data:
        return data
    keep = ["name", "total24h", "total7d", "total30d", "totalAllTime",
            "change_1d", "change_7d"]
    out = {k: data.get(k) for k in keep}
    ct = data.get("chainTvls") or {}
    poly = ct.get("Polygon") or {}
    if isinstance(poly, dict):
        out["polygon"] = {k: poly.get(k) for k in
                          ["total24h", "total7d", "total30d"] if k in poly}
    return out


@endpoint("/defi/fees/overview", "Polygon Fees Overview",
          "Aggregate protocol fees/revenue on Polygon from DeFiLlama: 24h / 7d / 30d totals and changes. Use when comparing protocols by fees or revenue rather than by locked value.",
          0.01, "defi")
async def defi_fees_overview():
    data = await _cached("llama_fees_polygon", 300, lambda: _get_json(
        LLAMA_BASE + "/overview/fees/polygon",
        params={"excludeTotalDataChart": "true",
                "excludeTotalDataChartBreakdown": "true"}))
    if not isinstance(data, dict) or "error" in data:
        return data
    keep = ["total24h", "total48hto24h", "total7d", "total30d",
            "change_1d", "change_7d", "change_1m", "totalAllTime"]
    return {"chain": "Polygon", **{k: data.get(k) for k in keep}}


@endpoint("/defi/fees/protocols", "Polygon Fees by Protocol",
          "Fee breakdown on Polygon (DeFiLlama): top fee-earning protocols by 24h fees. Use when comparing protocols by fees or revenue rather than by locked value.",
          0.01, "defi")
async def defi_fees_protocols():
    data = await _cached("llama_fees_polygon_bd", 300, lambda: _get_json(
        LLAMA_BASE + "/overview/fees/polygon",
        params={"excludeTotalDataChart": "true"}))
    if not isinstance(data, dict) or "error" in data:
        return data
    bd = data.get("breakdown24h") or {}
    rows = []
    for name, per_chain in bd.items():
        if isinstance(per_chain, dict):
            fees = per_chain.get("Polygon")
            if fees:
                rows.append({"protocol": name, "fees_24h_usd": fees})
    rows.sort(key=lambda x: x["fees_24h_usd"], reverse=True)
    return {"chain": "Polygon", "protocols": len(rows), "top": rows[:25]}


@endpoint("/defi/fees/{protocol}", "Protocol Fees",
          "One protocol's fees profile from DeFiLlama (all chains, Polygon figure where reported). Path: protocol slug. Use when comparing protocols by fees or revenue rather than by locked value.",
          0.01, "defi")
async def defi_fees_protocol(protocol: str):
    data = await _get_json(LLAMA_BASE + f"/summary/fees/{protocol}")
    if not isinstance(data, dict) or "error" in data:
        # fall back to the chain overview breakdown
        ov = await _cached("llama_fees_polygon_bd", 300, lambda: _get_json(
            LLAMA_BASE + "/overview/fees/polygon",
            params={"excludeTotalDataChart": "true"}))
        bd = (ov.get("breakdown24h") or {}) if isinstance(ov, dict) else {}
        for name, per_chain in bd.items():
            if name.lower().replace(" ", "-") == protocol.lower() \
                    and isinstance(per_chain, dict):
                return {"protocol": name,
                        "polygon_fees_24h_usd": per_chain.get("Polygon")}
        return {"error": "protocol fees not found", "protocol": protocol}
    keep = ["name", "total24h", "total7d", "total30d", "totalAllTime"]
    out = {k: data.get(k) for k in keep}
    ct = data.get("chainTvls") or {}
    poly = ct.get("Polygon") or {}
    if isinstance(poly, dict):
        out["polygon"] = {k: poly.get(k) for k in
                          ["total24h", "total7d", "total30d"] if k in poly}
    return out


async def _yields_pools():
    return await _cached("llama_yields", 600, lambda: _get_json(
        YIELDS_BASE + "/pools"))


@endpoint("/defi/yields/top", "Top Polygon Yields",
          "Highest-APY yield pools on Polygon with at least $10k TVL (DeFiLlama yields), top 25. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review.",
          0.02, "defi")
async def defi_yields_top():
    data = await _yields_pools()
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return {"error": "yields unavailable"}
    poly = [r for r in rows if r.get("chain") == "Polygon"
            and (r.get("tvlUsd") or 0) >= 10000
            and r.get("apy") is not None]
    poly.sort(key=lambda r: r.get("apy") or 0, reverse=True)
    keep = ["project", "symbol", "pool", "tvlUsd", "apy", "apyBase",
            "apyReward", "stablecoin", "ilRisk", "exposure"]
    return {"count": len(poly[:25]),
            "pools": [{k: r.get(k) for k in keep} for r in poly[:25]]}


@endpoint("/defi/yields/stablecoins", "Polygon Stablecoin Yields",
          "Stablecoin yield pools on Polygon (DeFiLlama yields), largest TVL first, top 25. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review.",
          0.01, "defi")
async def defi_yields_stables():
    data = await _yields_pools()
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return {"error": "yields unavailable"}
    poly = [r for r in rows if r.get("chain") == "Polygon"
            and r.get("stablecoin")]
    poly.sort(key=lambda r: r.get("tvlUsd") or 0, reverse=True)
    keep = ["project", "symbol", "pool", "tvlUsd", "apy", "apyBase",
            "apyReward"]
    return {"count": len(poly[:25]),
            "pools": [{k: r.get(k) for k in keep} for r in poly[:25]]}


@endpoint("/defi/yields/project/{project}", "Project Yields on Polygon",
          "Yield pools of one project on Polygon (DeFiLlama yields). Path: project (e.g. aave-v3, quickswap). Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review.",
          0.01, "defi")
async def defi_yields_project(project: str):
    data = await _yields_pools()
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return {"error": "yields unavailable"}
    poly = [r for r in rows if r.get("chain") == "Polygon"
            and (r.get("project") or "").lower() == project.lower()]
    poly.sort(key=lambda r: r.get("tvlUsd") or 0, reverse=True)
    keep = ["project", "symbol", "pool", "tvlUsd", "apy", "apyBase",
            "apyReward", "stablecoin"]
    return {"project": project, "count": len(poly),
            "pools": [{k: r.get(k) for k in keep} for r in poly[:25]]}


@endpoint("/defi/yields/pool/{pool_id}", "Yield Pool by ID",
          "One yield pool by its DeFiLlama pool ID (any chain; Polygon pools are this rail's focus). Path: pool_id. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review.",
          0.01, "defi")
async def defi_yields_pool(pool_id: str):
    data = await _yields_pools()
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return {"error": "yields unavailable"}
    row = next((r for r in rows if r.get("pool") == pool_id), None)
    if row is None:
        return {"error": "pool not found", "pool_id": pool_id}
    return row


async def _stablecoins_list():
    return await _cached("llama_stablecoins", 600, lambda: _get_json(
        STABLES_BASE + "/stablecoins", params={"includePrices": "true"}))


@endpoint("/defi/stablecoins", "Stablecoins on Polygon",
          "Stablecoins circulating on Polygon (DeFiLlama stablecoins): per-asset Polygon circulation, largest first. Use when comparing stablecoins circulating on Polygon by per-asset circulation before selecting one for a detailed review.",
          0.01, "defi")
async def defi_stablecoins():
    data = await _stablecoins_list()
    rows = data.get("peggedAssets") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return {"error": "stablecoins unavailable"}
    out = []
    for a in rows:
        circ = ((a.get("chainCirculating") or {}).get("Polygon") or {})
        usd = circ.get("current", {}).get("peggedUSD") if isinstance(circ.get("current"), dict) else None
        if usd:
            out.append({"id": a.get("id"), "name": a.get("name"),
                        "symbol": a.get("symbol"),
                        "polygon_circulating_usd": usd,
                        "price": a.get("price")})
    out.sort(key=lambda x: x["polygon_circulating_usd"], reverse=True)
    return {"count": len(out), "stablecoins": out[:30]}


@endpoint("/defi/stablecoins/total", "Total Stablecoin Circulation on Polygon",
          "Total stablecoin circulation on Polygon in USD (DeFiLlama stablecoin chains table). Use when checking the total stablecoin circulation on Polygon in USD.",
          0.01, "defi")
async def defi_stablecoins_total():
    data = await _cached("llama_stablecoinchains", 600, lambda: _get_json(
        STABLES_BASE + "/stablecoinchains"))
    if not isinstance(data, list):
        return data
    row = next((c for c in data if c.get("name") == "Polygon"), None)
    if row is None:
        return {"error": "Polygon not in stablecoin chains table"}
    total = row.get("totalCirculatingUSD") or {}
    return {"chain": "Polygon",
            "total_circulating_usd": total.get("peggedUSD"),
            "breakdown": total}


@endpoint("/defi/stablecoin/{stablecoin_id}", "Stablecoin on Polygon",
          "One stablecoin's Polygon circulation and price (DeFiLlama). Path: stablecoin_id (numeric DeFiLlama asset id). Use when checking one stablecoin’s Polygon circulation and price.",
          0.01, "defi")
async def defi_stablecoin(stablecoin_id: int):
    data = await _stablecoins_list()
    rows = data.get("peggedAssets") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return {"error": "stablecoins unavailable"}
    row = next((a for a in rows
                if str(a.get("id")) == str(stablecoin_id)), None)
    if row is None:
        return {"error": "stablecoin id not found", "id": stablecoin_id}
    circ = ((row.get("chainCirculating") or {}).get("Polygon") or {})
    return {"id": row.get("id"), "name": row.get("name"),
            "symbol": row.get("symbol"), "price": row.get("price"),
            "polygon_circulation": circ,
            "total_circulating": row.get("circulating")}


@endpoint("/defi/aave/reserves", "Aave V3 Reserves on Polygon",
          "Aave V3's reserve (listed asset) addresses on Polygon, read on-chain from the Pool contract's getReservesList. Use when listing the reserve asset addresses listed on Aave V3 on Polygon.",
          0.02, "defi")
async def defi_aave_reserves():
    raw = await _eth_call(AAVE_V3_POOL, _sel("getReservesList()"))
    if isinstance(raw, dict):
        return raw
    b = bytes.fromhex(raw[2:])
    if len(b) < 64:
        return {"error": "unexpected reserves response"}
    ln = int.from_bytes(b[32:64], "big")
    addrs = []
    for i in range(ln):
        chunk = b[64 + i * 32: 64 + (i + 1) * 32]
        addrs.append("0x" + chunk.hex()[-40:])
    return {"pool": AAVE_V3_POOL, "reserve_count": len(addrs),
            "reserves": addrs}


@endpoint("/defi/aave/reserve-tokens/{asset}", "Aave Reserve Token Addresses",
          "Aave V3 Polygon: the aToken and variable-debt-token addresses for a reserve asset, read on-chain. Path: asset address. Use when finding the aToken and variable-debt-token addresses for an Aave V3 reserve asset on Polygon.",
          0.01, "defi")
async def defi_aave_reserve_tokens(asset: str):
    # The Pool's getReserveATokenAddress getter reverts on this
    # deployment; decode getReserveData instead (Aave V3
    # ReserveData struct: word 8 = aTokenAddress, word 9 =
    # stableDebtTokenAddress, word 10 = variableDebtTokenAddress).
    raw = await _eth_call(AAVE_V3_POOL,
                          _sel("getReserveData(address)")
                          + _enc_addr(asset))
    if isinstance(raw, dict):
        return raw
    h = raw[2:] if isinstance(raw, str) else ""
    words = [h[i:i + 64] for i in range(0, len(h), 64)]
    if len(words) < 11:
        return {"error": "unexpected getReserveData payload"}
    a_tok = "0x" + words[8][-40:]
    v_tok = "0x" + words[10][-40:]
    if int(a_tok, 16) == 0:
        return {"error": "asset is not an Aave V3 Polygon reserve",
                "asset": asset}
    return {"asset": asset, "a_token": _dec_addr(a_tok),
            "variable_debt_token": _dec_addr(v_tok) if isinstance(v_tok, str) else None,
            "pool": AAVE_V3_POOL}


@endpoint("/defi/quickswap/pair", "QuickSwap Pair Lookup",
          "QuickSwap V2 pair address for two tokens on Polygon, from the factory's getPair, with live reserves from the pair contract. Query: token_a, token_b. Use when locating the QuickSwap V2 pair for two tokens on Polygon and checking its live reserves.",
          0.01, "defi")
async def defi_quickswap_pair(token_a: str, token_b: str):
    raw = await _eth_call(QUICKSWAP_V2_FACTORY,
                          _sel("getPair(address,address)")
                          + _enc_addr(token_a) + _enc_addr(token_b))
    if isinstance(raw, dict):
        return raw
    pair = _dec_addr(raw)
    zero = "0x0000000000000000000000000000000000000000"
    if pair.lower() == zero:
        return {"pair": None, "note": "no QuickSwap V2 pair for these tokens"}
    res = await _eth_call(pair, _sel("getReserves()"))
    out = {"pair": pair, "token_a": token_a, "token_b": token_b}
    if isinstance(res, str) and len(res) >= 130:
        b = bytes.fromhex(res[2:])
        out["reserve_a"] = str(int.from_bytes(b[0:32], "big"))
        out["reserve_b"] = str(int.from_bytes(b[32:64], "big"))
        out["block_timestamp_last"] = int.from_bytes(b[64:96], "big")
    return out


@endpoint("/defi/uniswap/pool", "Uniswap V3 Pool Lookup",
          "Uniswap V3 pool on Polygon for two tokens and a fee tier, from the factory's getPool, with the pool's slot0 (price + tick). Query: token_a, token_b, fee (default 3000). Use when locating the Uniswap V3 pool for two tokens and a fee tier on Polygon and reading its current price and tick.",
          0.01, "defi")
async def defi_uniswap_pool(token_a: str, token_b: str, fee: int = 3000):
    raw = await _eth_call(UNISWAP_V3_FACTORY,
                          _sel("getPool(address,address,uint24)")
                          + _enc_addr(token_a) + _enc_addr(token_b)
                          + format(int(fee), "064x"))
    if isinstance(raw, dict):
        return raw
    pool = _dec_addr(raw)
    zero = "0x0000000000000000000000000000000000000000"
    if pool.lower() == zero:
        return {"pool": None, "note": "no Uniswap V3 pool for these tokens/fee"}
    slot0 = await _eth_call(pool, _sel("slot0()"))
    out = {"pool": pool, "token_a": token_a, "token_b": token_b,
           "fee": int(fee)}
    if isinstance(slot0, str) and len(slot0) >= 66:
        b = bytes.fromhex(slot0[2:])
        sqrt_price = int.from_bytes(b[0:32], "big")
        tick = int.from_bytes(b[32:64], "big", signed=True)
        out["sqrt_price_x96"] = str(sqrt_price)
        out["tick"] = tick
        if sqrt_price:
            price = (sqrt_price / (2 ** 96)) ** 2
            out["price_token1_per_token0_raw"] = price
    liq = await _eth_call(pool, _sel("liquidity()"))
    if isinstance(liq, str):
        out["liquidity"] = str(_dec_uint(liq))
    return out


@endpoint("/defi/lending", "Lending Protocols on Polygon",
          "Lending protocols deployed on Polygon (DeFiLlama index, category=Lending), ranked by Polygon TVL. Use when reviewing lending-market protocols and rates before selecting a market.",
          0.01, "defi")
async def defi_lending():
    rows = await _polygon_protocols()
    if isinstance(rows, dict):
        return rows
    lending = [r for r in rows
               if (r.get("category") or "").lower() == "lending"]
    return {"count": len(lending), "protocols": lending[:25]}


@endpoint("/defi/categories", "DeFi Categories on Polygon",
          "Protocol counts and combined TVL by category for Polygon deployments (DeFiLlama index). Use when discovering which DeFi categories are represented before narrowing to a protocol.",
          0.01, "defi")
async def defi_categories():
    rows = await _polygon_protocols()
    if isinstance(rows, dict):
        return rows
    cats = {}
    for r in rows:
        c = r.get("category") or "Other"
        bucket = cats.setdefault(c, {"category": c, "protocols": 0,
                                     "polygon_tvl_usd": 0.0})
        bucket["protocols"] += 1
        bucket["polygon_tvl_usd"] += r["polygon_tvl_usd"]
    out = sorted(cats.values(), key=lambda x: x["polygon_tvl_usd"],
                 reverse=True)
    for b in out:
        b["polygon_tvl_usd"] = round(b["polygon_tvl_usd"], 2)
    return {"categories": out}


@endpoint("/defi/tvl/change", "Polygon TVL Changes",
          "Polygon TVL changes over 1 / 7 / 30 / 90 days in USD and percent (DeFiLlama history). Use when reviewing how Polygon TVL changes over 1 / 7 / 30 / 90 days in USD and percent (DeFiLlama history) changed over time rather than relying on a current snapshot.",
          0.01, "defi")
async def defi_tvl_change():
    hist = await _chain_tvl_history()
    if not isinstance(hist, list) or not hist:
        return {"error": "TVL history unavailable"}
    cur = hist[-1]["tvl"]
    out = {"chain": "Polygon", "tvl_usd": cur}
    for days in (1, 7, 30, 90):
        if len(hist) > days:
            prev = hist[-1 - days]["tvl"]
            out[f"change_{days}d_usd"] = round(cur - prev, 2)
            out[f"change_{days}d_pct"] = round(100 * (cur - prev) / prev, 2) if prev else None
    return out


@endpoint("/defi/summary", "Polygon DeFi Summary",
          "DeFi composite for Polygon: TVL + change, DEX volume 24h, fees 24h, stablecoin circulation, protocol count, top 5 protocols. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          0.05, "defi")
async def defi_summary():
    tvl = await defi_tvl()
    dexs = await defi_dexs_overview()
    fees = await defi_fees_overview()
    stables = await defi_stablecoins_total()
    rows = await _polygon_protocols()
    return {"tvl": tvl, "dex_volume": dexs, "fees": fees,
            "stablecoins": stables,
            "protocols_on_polygon": len(rows) if isinstance(rows, list) else None,
            "top_protocols": rows[:5] if isinstance(rows, list) else None}


# ===== dex (24) =====

def _trim_ds_pair(p):
    if not isinstance(p, dict):
        return p
    return _flag_pair_sanity({"chain_id": p.get("chainId"), "dex": p.get("dexId"),
            "pair_address": p.get("pairAddress"),
            "base_token": p.get("baseToken"),
            "quote_token": p.get("quoteToken"),
            "price_usd": p.get("priceUsd"),
            "price_native": p.get("priceNative"),
            "txns": p.get("txns"), "volume": p.get("volume"),
            "price_change": p.get("priceChange"),
            "liquidity": p.get("liquidity"),
            "fdv": p.get("fdv"), "market_cap": p.get("marketCap"),
            "pair_created_at": p.get("pairCreatedAt"),
            "url": p.get("url")}, p)


@endpoint("/dex/pair/{pair}", "DEX Pair (DexScreener)",
          "One trading pair on Polygon from DexScreener: price, volume, txns, liquidity, FDV. Path: pair address. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          0.01, "dex")
async def dex_pair(pair: str):
    data = await _get_json(DS_BASE + f"/latest/dex/pairs/polygon/{pair}")
    pairs = data.get("pairs") if isinstance(data, dict) else None
    if not pairs:
        return {"error": "pair not found on Polygon", "pair": pair}
    return _trim_ds_pair(pairs[0])


@endpoint("/dex/token/{token}/pairs", "Token Pairs (DexScreener)",
          "All DexScreener pairs for a token on Polygon (top 15 by liquidity). Path: token address. Use when checking how much liquidity supports an asset or pair before relying on its quoted price.",
          0.01, "dex")
async def dex_token_pairs(token: str):
    data = await _get_json(DS_BASE + f"/token-pairs/v1/polygon/{token}")
    if not isinstance(data, list):
        return data
    data = _sane_ds_pairs(data, token)
    if isinstance(data, dict):
        return data
    pairs = [_trim_ds_pair(p) for p in data]
    pairs.sort(key=lambda p: (p.get("liquidity") or {}).get("usd") or 0,
               reverse=True)
    return {"token": token, "pairs_found": len(pairs),
            "pairs": pairs[:15]}


@endpoint("/dex/token/{token}/pairs/top", "Token Top Pair",
          "The deepest-liquidity DexScreener pair for a token on Polygon, with its full market figures. Path: token address. Use when checking how much liquidity supports an asset or pair before relying on its quoted price.",
          0.01, "dex")
async def dex_token_pairs_top(token: str):
    data = await _get_json(DS_BASE + f"/token-pairs/v1/polygon/{token}")
    if not isinstance(data, list) or not data:
        return {"error": "no Polygon pairs for token", "token": token}
    data = _sane_ds_pairs(data, token)
    if isinstance(data, dict):
        return data
    pairs = sorted(data, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0,
                   reverse=True)
    return _trim_ds_pair(pairs[0])


@endpoint("/dex/search", "DEX Search (Polygon)",
          "DexScreener search filtered to Polygon pairs only. Query: q. Use when you have a name, symbol, or partial identifier and need to find matching DEX pairs before a detailed lookup.",
          0.01, "dex")
async def dex_search(q: str):
    data = await _get_json(DS_BASE + "/latest/dex/search", params={"q": q})
    pairs = data.get("pairs") if isinstance(data, dict) else None
    if not isinstance(pairs, list):
        return data
    poly = [_trim_ds_pair(p) for p in pairs if p.get("chainId") == "polygon"]
    return {"query": q, "polygon_pairs": len(poly), "pairs": poly[:20]}


@endpoint("/dex/profiles", "Token Profiles (Polygon)",
          "Latest DexScreener token profiles filtered to Polygon: newly profiled Polygon tokens with links and descriptions. Use when discovering newly listed token profiles before selecting one for a detailed review.",
          0.01, "dex")
async def dex_profiles():
    data = await _get_json(DS_BASE + "/token-profiles/latest/v1")
    if not isinstance(data, list):
        return data
    poly = [p for p in data if p.get("chainId") == "polygon"]
    return {"count": len(poly), "profiles": poly[:30]}


@endpoint("/dex/boosts/latest", "Latest Boosted Tokens (Polygon)",
          "Latest DexScreener token boosts filtered to Polygon. Use when screening promoted tokens or pairs before selecting one for a detailed review.",
          0.01, "dex")
async def dex_boosts_latest():
    data = await _get_json(DS_BASE + "/token-boosts/latest/v1")
    if not isinstance(data, list):
        return data
    poly = [p for p in data if p.get("chainId") == "polygon"]
    return {"count": len(poly), "boosts": poly[:30]}


@endpoint("/dex/boosts/top", "Top Boosted Tokens (Polygon)",
          "Top DexScreener token boosts by boost amount, filtered to Polygon. Use when screening promoted tokens or pairs before selecting one for a detailed review.",
          0.01, "dex")
async def dex_boosts_top():
    data = await _get_json(DS_BASE + "/token-boosts/top/v1")
    if not isinstance(data, list):
        return data
    poly = [p for p in data if p.get("chainId") == "polygon"]
    return {"count": len(poly), "boosts": poly[:30]}


@endpoint("/dex/price/{token}", "Token DEX Price",
          "Best DEX price for a token on Polygon: the deepest pair's USD price, 24h change, volume and liquidity (DexScreener). Path: token address. Use when a current price is needed for valuation, comparison, or display.",
          0.01, "dex")
async def dex_price(token: str):
    data = await _get_json(DS_BASE + f"/token-pairs/v1/polygon/{token}")
    if not isinstance(data, list) or not data:
        gt = await _gt_token_price(token)
        return gt if gt else {"error": "no Polygon pairs for token",
                              "token": token}
    data = _sane_ds_pairs(data, token)
    if isinstance(data, dict):
        if data.get("error_code") == "no_base_token_pairs":
            gt = await _gt_token_price(token)
            if gt:
                return gt
        return data
    pairs = sorted(data, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0,
                   reverse=True)
    best = pairs[0]
    return {"token": token, "symbol": (best.get("baseToken") or {}).get("symbol"),
            "price_usd": best.get("priceUsd"),
            "price_change_24h": (best.get("priceChange") or {}).get("h24"),
            "volume_24h_usd": (best.get("volume") or {}).get("h24"),
            "liquidity_usd": (best.get("liquidity") or {}).get("usd"),
            "pair_address": best.get("pairAddress"),
            "dex": best.get("dexId"), "pairs_found": len(pairs)}


@endpoint("/dex/volume/{token}", "Token DEX Volume Aggregate",
          "Aggregated DexScreener volume across all of a token's Polygon pairs: 24h / 6h / 1h volume and txns. Path: token address. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          0.01, "dex")
async def dex_volume(token: str):
    data = await _get_json(DS_BASE + f"/token-pairs/v1/polygon/{token}")
    if not isinstance(data, list) or not data:
        return {"error": "no Polygon pairs for token", "token": token}
    # Base-token pairs only: buys/sells are base-relative, so
    # quote-side pairs would invert the direction for this token.
    data = _sane_ds_pairs(data, token)
    if isinstance(data, dict):
        return data
    def agg(field, key):
        return round(sum((p.get(field) or {}).get(key) or 0 for p in data), 2)
    buys = sum((p.get("txns") or {}).get("h24", {}).get("buys") or 0 for p in data)
    sells = sum((p.get("txns") or {}).get("h24", {}).get("sells") or 0 for p in data)
    return {"token": token, "pairs": len(data),
            "volume_24h_usd": agg("volume", "h24"),
            "volume_6h_usd": agg("volume", "h6"),
            "volume_1h_usd": agg("volume", "h1"),
            "buys_24h": buys, "sells_24h": sells,
            "total_liquidity_usd": agg("liquidity", "usd")}


def _trim_gt_pool(p):
    a = (p or {}).get("attributes") or {}
    return _flag_gt_pool_sanity({"pool": a.get("address"), "name": a.get("name"),
            "base_token_price_usd": a.get("base_token_price_usd"),
            "quote_token_price_usd": a.get("quote_token_price_usd"),
            "reserve_usd": a.get("reserve_in_usd"),
            "volume_24h_usd": (a.get("volume_usd") or {}).get("h24"),
            "txns_24h": (a.get("transactions") or {}).get("h24"),
            "price_change_24h_pct": (a.get("price_change_percentage") or {}).get("h24"),
            "pool_created_at": a.get("pool_created_at")}, p)


@endpoint("/dex/gt/pools/trending", "Trending Pools (GeckoTerminal)",
          "Trending pools on Polygon PoS from GeckoTerminal, in the feed's trending order. Use when screening pools by reported activity before selecting one for a detailed review.",
          0.01, "dex")
async def dex_gt_trending():
    data = await _get_json(GT_BASE + "/networks/polygon_pos/trending_pools")
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return data
    return {"count": len(rows), "pools": [_trim_gt_pool(p) for p in rows[:20]]}


@endpoint("/dex/gt/pools/top", "Top Pools (GeckoTerminal)",
          "Top pools on Polygon PoS from GeckoTerminal (default ranking). Query: page (default 1). Use when screening pools by reported activity before selecting one for a detailed review.",
          0.01, "dex")
async def dex_gt_top(page: int = 1):
    data = await _get_json(GT_BASE + "/networks/polygon_pos/pools",
                           params={"page": page})
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return data
    return {"page": page, "count": len(rows),
            "pools": [_trim_gt_pool(p) for p in rows[:20]]}


@endpoint("/dex/gt/pools/new", "New Pools (GeckoTerminal)",
          "Newest pools created on Polygon PoS from GeckoTerminal. Use when screening newly created pools before selecting one for a detailed review.",
          0.01, "dex")
async def dex_gt_new():
    data = await _get_json(GT_BASE + "/networks/polygon_pos/new_pools")
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return data
    return {"count": len(rows), "pools": [_trim_gt_pool(p) for p in rows[:20]]}


@endpoint("/dex/gt/pool/{pool}", "Pool Detail (GeckoTerminal)",
          "One Polygon PoS pool from GeckoTerminal: prices, reserves, 24h volume and transactions. Path: pool address. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          0.01, "dex")
async def dex_gt_pool(pool: str):
    data = await _get_json(GT_BASE + f"/networks/polygon_pos/pools/{pool}")
    row = data.get("data") if isinstance(data, dict) else None
    if not isinstance(row, dict):
        return data
    return _trim_gt_pool(row)


@endpoint("/dex/gt/pool/{pool}/trades", "Pool Trades (GeckoTerminal)",
          "Recent trades in one Polygon PoS pool from GeckoTerminal. Path: pool address. Use when gauging buying and selling activity around an asset or pool over the stated windows.",
          0.01, "dex")
async def dex_gt_pool_trades(pool: str):
    data = await _get_json(GT_BASE + f"/networks/polygon_pos/pools/{pool}/trades")
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return data
    out = []
    for t in rows[:30]:
        a = t.get("attributes") or {}
        out.append({"kind": a.get("kind"),
                    "tx_hash": a.get("tx_hash"),
                    "timestamp": a.get("block_timestamp"),
                    "from_token_amount": a.get("from_token_amount"),
                    "to_token_amount": a.get("to_token_amount"),
                    "price_from_in_usd": a.get("price_from_in_currency_token"),
                    "price_to_in_usd": a.get("price_to_in_currency_token"),
                    "volume_usd": a.get("volume_in_usd"),
                    "trader": a.get("tx_from_address")})
    return {"pool": pool, "trades": out}


@endpoint("/dex/gt/token/{token}", "Token Info (GeckoTerminal)",
          "Token info on Polygon PoS from GeckoTerminal: name, symbol, decimals, price, market cap, total supply. Path: token address. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          0.01, "dex")
async def dex_gt_token(token: str):
    data = await _get_json(GT_BASE + f"/networks/polygon_pos/tokens/{token}")
    row = data.get("data") if isinstance(data, dict) else None
    if not isinstance(row, dict):
        return data
    a = row.get("attributes") or {}
    keep = ["address", "name", "symbol", "decimals", "image_url",
            "total_supply", "normalized_total_supply", "price_usd",
            "fdv_usd", "total_reserve_in_usd", "volume_usd",
            "market_cap_usd"]
    guard = _stablecoin_guard_error(token, a.get("price_usd"))
    if guard:
        return guard
    return {k: a.get(k) for k in keep}


@endpoint("/dex/gt/token/{token}/pools", "Token Pools (GeckoTerminal)",
          "Pools for a token on Polygon PoS from GeckoTerminal, top 20. Path: token address. Use when inspecting a trading pair or pool’s price, liquidity, and activity before relying on its quote.",
          0.01, "dex")
async def dex_gt_token_pools(token: str):
    data = await _get_json(GT_BASE + f"/networks/polygon_pos/tokens/{token}/pools")
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return data
    return {"token": token, "count": len(rows),
            "pools": [_trim_gt_pool(p) for p in rows[:20]]}


@endpoint("/dex/gt/dexes", "DEXes on Polygon (GeckoTerminal)",
          "DEXes operating on Polygon PoS listed by GeckoTerminal. Use when discovering which DEX venues are covered before selecting one for a detailed review.",
          0.01, "dex")
async def dex_gt_dexes():
    data = await _get_json(GT_BASE + "/networks/polygon_pos/dexes")
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return data
    return {"count": len(rows),
            "dexes": [{"id": d.get("id"),
                       "name": (d.get("attributes") or {}).get("name")}
                      for d in rows[:50]]}


@endpoint("/dex/gt/dex/{dex}/pools", "DEX Pools (GeckoTerminal)",
          "Top pools of one DEX on Polygon PoS from GeckoTerminal. Path: dex id (e.g. quickswap, uniswap-v3-polygon-pos). Use when inspecting a trading pair or pool’s price, liquidity, and activity before relying on its quote.",
          0.01, "dex")
async def dex_gt_dex_pools(dex: str):
    data = await _get_json(GT_BASE + f"/networks/polygon_pos/dexes/{dex}/pools")
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return data
    return {"dex": dex, "count": len(rows),
            "pools": [_trim_gt_pool(p) for p in rows[:20]]}


@endpoint("/dex/gt/pools/multi", "Multi Pool Lookup (GeckoTerminal)",
          "Several Polygon PoS pools at once from GeckoTerminal. Query: addresses (comma-separated, max 10). Use when inspecting a trading pair or pool’s price, liquidity, and activity before relying on its quote.",
          0.01, "dex")
async def dex_gt_pools_multi(addresses: str):
    addrs = ",".join(a.strip() for a in addresses.split(",") if a.strip())[:600]
    data = await _get_json(GT_BASE + f"/networks/polygon_pos/pools/multi/{addrs}")
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return data
    return {"count": len(rows), "pools": [_trim_gt_pool(p) for p in rows]}


@endpoint("/dex/gt/tokens/multi", "Multi Token Lookup (GeckoTerminal)",
          "Several Polygon PoS tokens at once from GeckoTerminal: price, FDV, reserve per token. Query: addresses (comma-separated, max 10). Use when inspecting DEX pair or pool data before relying on a price, liquidity figure, or trading-activity view.",
          0.01, "dex")
async def dex_gt_tokens_multi(addresses: str):
    addrs = ",".join(a.strip() for a in addresses.split(",") if a.strip())[:600]
    data = await _get_json(GT_BASE + f"/networks/polygon_pos/tokens/multi/{addrs}")
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return data
    out = []
    for row in rows:
        a = row.get("attributes") or {}
        entry = {"address": a.get("address"), "name": a.get("name"),
                 "symbol": a.get("symbol"),
                 "price_usd": a.get("price_usd"),
                 "fdv_usd": a.get("fdv_usd"),
                 "volume_24h_usd": (a.get("volume_usd") or {}).get("h24")}
        guard = _stablecoin_guard_error(a.get("address"), a.get("price_usd"))
        if guard:
            entry["price_usd"] = None
            entry["price_sanity"] = "rejected_out_of_band"
            entry["rejected_price_usd"] = guard["rejected_price_usd"]
            entry["sanity_band_usd"] = guard["sanity_band_usd"]
        out.append(entry)
    return {"count": len(out), "tokens": out}


@endpoint("/dex/gt/pool/{pool}/ohlcv", "Pool OHLCV (GeckoTerminal)",
          "Hourly OHLCV candles for a Polygon PoS pool from GeckoTerminal (last 24 hours). Path: pool address. Use when reviewing price candles over the stated window to assess trend and volatility rather than relying on a spot price.",
          0.02, "dex")
async def dex_gt_ohlcv(pool: str):
    data = await _get_json(
        GT_BASE + f"/networks/polygon_pos/pools/{pool}/ohlcv/hour",
        params={"aggregate": 1, "limit": 24})
    attrs = ((data.get("data") or {}).get("attributes") or {}) \
        if isinstance(data, dict) else {}
    candles = attrs.get("ohlcv_list")
    if not isinstance(candles, list):
        return data
    return {"pool": pool, "timeframe": "hour",
            "candles": [{"ts": c[0], "open": c[1], "high": c[2],
                         "low": c[3], "close": c[4], "volume": c[5]}
                        for c in candles]}


@endpoint("/dex/gt/price/{token}", "Simple Token Price (GeckoTerminal)",
          "Spot USD price for one Polygon PoS token from GeckoTerminal's simple price endpoint. (GT's /search endpoint was retired upstream — it 404s; this replaces it.) Path: token address. Use when a current price is needed for valuation, comparison, or display.",
          0.01, "dex")
async def dex_gt_price(token: str):
    data = await _get_json(
        GT_BASE + f"/simple/networks/polygon_pos/token_price/{token}")
    attrs = ((data.get("data") or {}).get("attributes") or {}) \
        if isinstance(data, dict) else {}
    prices = attrs.get("token_prices") or {}
    price = next(iter(prices.values()), None)
    if price is None:
        return {"error": "no GeckoTerminal price for this token",
                "token": token}
    guard = _stablecoin_guard_error(token, price)
    if guard:
        return guard
    return {"chain": "polygon", "token": token.lower(),
            "price_usd": price}


@endpoint("/dex/pools/trending", "Trending Pools (GeckoTerminal)",
          "Trending liquidity pools on Polygon PoS from GeckoTerminal. Use when screening trending Polygon pools before selecting one for a detailed review.",
          0.01, "dex")
async def dex_pools_trending():
    d = await _get_json(
        "https://api.geckoterminal.com/api/v2/networks/polygon_pos/trending_pools")
    pools = [_flag_gt_pool_sanity(
                 {"id": p.get("id"),
                  "name": (p.get("attributes") or {}).get("name"),
                  "baseTokenPriceUsd": (p.get("attributes") or {}).get("base_token_price_usd"),
                  "volumeUsd24h": ((p.get("attributes") or {}).get("volume_usd") or {}).get("h24"),
                  "reserveUsd": (p.get("attributes") or {}).get("reserve_in_usd")},
                 p, base_key="baseTokenPriceUsd", quote_key=None)
             for p in (d.get("data") or [])[:20]]
    return {"chain": "polygon", "count": len(pools), "pools": pools}


@endpoint("/dex/pools/new", "New Pools (GeckoTerminal)",
          "The newest liquidity pools created on Polygon PoS, from GeckoTerminal. Use when screening newly created Polygon pools before selecting one for a detailed review.",
          0.01, "dex")
async def dex_pools_new():
    d = await _get_json(
        "https://api.geckoterminal.com/api/v2/networks/polygon_pos/new_pools")
    pools = [_trim_gt_pool(p) for p in (d.get("data") or [])[:20]] \
        if isinstance(d, dict) else []
    return {"chain": "polygon", "count": len(pools), "pools": pools}
