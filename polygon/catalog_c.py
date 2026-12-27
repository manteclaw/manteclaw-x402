"""
Manteclaw x402 — Polygon catalog C: tokens, NFTs, wallets, the POL
market category, and premium composites.

73 endpoints. Sources (all keyless, live-verified Dec 11, 2026):
Bor RPC eth_call / eth_getLogs reads, CoinGecko (POL + ecosystem),
DexScreener and GeckoTerminal for market context, and Aave V3's
on-chain user account data for wallet DeFi positions.
"""
from polygon_lib import (
    endpoint, _rpc, _eth_call, _get_json, _fetch_public_json, _first, _cap_list, _cached,
    _sel, _enc_addr, _enc_uint, _dec_uint, _dec_addr, _dec_str, _hex_int,
    _token_meta, _erc20_uint, _pol_price_usd, _checksum,
    CG_BASE, DS_BASE, GT_BASE, AAVE_V3_POOL, USDC,
    CURATED_TOKENS, CURATED_BY_SYMBOL,
    _sane_ds_pairs, _stablecoin_guard_error, _stablecoin_cg_guard_error,
    _gt_token_price,
)

_TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
_APPROVAL_TOPIC = "0x8c5be1e5ebec7d5bd14f71427d1e84f3dd0314c0f7b2291e5b200ac8c7c3b925"
_ZERO_TOPIC = "0x" + "0" * 64


def _addr_topic(address: str) -> str:
    return "0x" + "0" * 24 + address.lower().replace("0x", "")


async def _latest_block_number():
    n = await _rpc("eth_blockNumber")
    return _hex_int(n) if isinstance(n, str) else None


# ===== tokens (24) =====

@endpoint("/tokens/{address}/info", "Token Info (On-Chain)",
          "ERC20 metadata read on-chain on Polygon: name, symbol, decimals, total supply. Path: token address. Use when checking supply as part of a token’s market or contract profile.",
          0.01, "tokens")
async def token_info(address: str):
    return await _token_meta(address)


@endpoint("/tokens/{address}/price", "Token DEX Price",
          "Best DEX price for a Polygon token: deepest DexScreener pair's USD price, 24h change, volume, liquidity. Path: token address. Use when a current price is needed for valuation, comparison, or display.",
          0.01, "tokens")
async def token_price(address: str):
    data = await _get_json(DS_BASE + f"/token-pairs/v1/polygon/{address}")
    if not isinstance(data, list) or not data:
        gt = await _gt_token_price(address)
        return gt if gt else {"error": "no Polygon pairs for token",
                              "token": address}
    data = _sane_ds_pairs(data, address)
    if isinstance(data, dict):
        if data.get("error_code") == "no_base_token_pairs":
            gt = await _gt_token_price(address)
            if gt:
                return gt
        return data
    pairs = sorted(data, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0,
                   reverse=True)
    best = pairs[0]
    return {"token": address,
            "symbol": (best.get("baseToken") or {}).get("symbol"),
            "price_usd": best.get("priceUsd"),
            "price_change": best.get("priceChange"),
            "volume_24h_usd": (best.get("volume") or {}).get("h24"),
            "liquidity_usd": (best.get("liquidity") or {}).get("usd"),
            "fdv": best.get("fdv"), "market_cap": best.get("marketCap"),
            "pair_address": best.get("pairAddress"),
            "dex": best.get("dexId")}


@endpoint("/tokens/{address}/market", "Token Market Aggregate",
          "Aggregated market view of a Polygon token across its DexScreener pairs: total liquidity, 24h volume, buys/sells, pair count. Path: token address. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          0.01, "tokens")
async def token_market(address: str):
    data = await _get_json(DS_BASE + f"/token-pairs/v1/polygon/{address}")
    if not isinstance(data, list) or not data:
        return {"error": "no Polygon pairs for token", "token": address}
    data = _sane_ds_pairs(data, address)
    if isinstance(data, dict):
        return data
    liq = sum((p.get("liquidity") or {}).get("usd") or 0 for p in data)
    vol = sum((p.get("volume") or {}).get("h24") or 0 for p in data)
    buys = sum((p.get("txns") or {}).get("h24", {}).get("buys") or 0 for p in data)
    sells = sum((p.get("txns") or {}).get("h24", {}).get("sells") or 0 for p in data)
    best = max(data, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0)
    return {"token": address,
            "symbol": (best.get("baseToken") or {}).get("symbol"),
            "pairs": len(data),
            "total_liquidity_usd": round(liq, 2),
            "volume_24h_usd": round(vol, 2),
            "buys_24h": buys, "sells_24h": sells,
            "best_pair_price_usd": best.get("priceUsd")}


@endpoint("/tokens/{address}/pairs", "Token Pairs",
          "DexScreener pairs for a Polygon token (top 10 by liquidity), trimmed. Path: token address. Use when checking how much liquidity supports an asset or pair before relying on its quoted price.",
          0.01, "tokens")
async def token_pairs(address: str):
    data = await _get_json(DS_BASE + f"/token-pairs/v1/polygon/{address}")
    if not isinstance(data, list):
        return data
    data = _sane_ds_pairs(data, address)
    if isinstance(data, dict):
        return data
    pairs = sorted(data, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0,
                   reverse=True)
    out = [{"pair_address": p.get("pairAddress"), "dex": p.get("dexId"),
            "quote_symbol": (p.get("quoteToken") or {}).get("symbol"),
            "price_usd": p.get("priceUsd"),
            "liquidity_usd": (p.get("liquidity") or {}).get("usd"),
            "volume_24h_usd": (p.get("volume") or {}).get("h24")}
           for p in pairs[:10]]
    return {"token": address, "pairs_found": len(pairs), "pairs": out}


@endpoint("/tokens/{address}/balance/{wallet}", "Token Balance",
          "ERC20 balance of a wallet for a Polygon token, decoded with the token's decimals. Path: token address, wallet. Use when verifying the amount held by a wallet before preparing a balance-dependent report or workflow.",
          0.01, "tokens")
async def token_balance(address: str, wallet: str):
    meta = await _token_meta(address)
    if isinstance(meta, dict) and "error" in meta:
        return meta
    raw = await _erc20_uint(address, "balanceOf(address)", _enc_addr(wallet))
    if isinstance(raw, dict):
        return raw
    dec = meta.get("decimals", 18)
    return {"token": address, "symbol": meta.get("symbol"),
            "wallet": wallet, "balance_raw": str(raw),
            "balance": raw / (10 ** dec) if dec else raw}


@endpoint("/tokens/{address}/allowance", "Token Allowance",
          "ERC20 allowance a Polygon wallet has granted a spender for a token. Query: owner, spender. Use when reviewing the token permissions a wallet has granted before assessing its approval exposure.",
          0.01, "tokens")
async def token_allowance(address: str, owner: str, spender: str):
    raw = await _eth_call(address, _sel("allowance(address,address)")
                          + _enc_addr(owner) + _enc_addr(spender))
    if isinstance(raw, dict):
        return raw
    return {"token": address, "owner": owner, "spender": spender,
            "allowance_raw": str(_dec_uint(raw))}


@endpoint("/tokens/{address}/supply", "Token Total Supply",
          "Total supply of an ERC20 on Polygon, raw and decimal-adjusted. Path: token address. Use when checking supply as part of a token’s market or contract profile.",
          0.01, "tokens")
async def token_supply(address: str):
    meta = await _token_meta(address)
    if isinstance(meta, dict) and "error" in meta:
        return meta
    return {"token": address, "symbol": meta.get("symbol"),
            "decimals": meta.get("decimals"),
            "total_supply_raw": meta.get("total_supply_raw"),
            "total_supply": meta.get("total_supply")}


@endpoint("/tokens/{address}/transfers", "Token Transfers (Recent)",
          "Recent Transfer events of a Polygon token from eth_getLogs. Query: blocks (default 50, max 100). Path: token address. Use when tracing recent asset transfers connected to an address, token, or collection.",
          0.01, "tokens")
async def token_transfers(address: str, blocks: int = 50):
    blocks = max(1, min(int(blocks), 100))
    latest = await _latest_block_number()
    if latest is None:
        return {"error": "could not read latest block"}
    logs = await _rpc("eth_getLogs", [{
        "fromBlock": hex(latest - blocks), "toBlock": hex(latest),
        "address": address, "topics": [_TRANSFER_TOPIC]}])
    if isinstance(logs, dict):
        return logs
    items = [{"block_number": _hex_int(l.get("blockNumber")),
              "tx_hash": l.get("transactionHash"),
              "from": "0x" + l["topics"][1][-40:] if len(l.get("topics") or []) > 1 else None,
              "to": "0x" + l["topics"][2][-40:] if len(l.get("topics") or []) > 2 else None,
              "value_raw": str(_hex_int(l.get("data")) or 0)}
             for l in logs[:50]]
    return {"token": address, "from_block": latest - blocks,
            "to_block": latest, "transfer_count": len(logs),
            "transfers": items, "truncated": len(logs) > 50}


@endpoint("/tokens/{address}/txns", "Token Transaction Counts",
          "Buy/sell transaction counts for a Polygon token aggregated across its DexScreener pairs (5m / 1h / 6h / 24h). Path: token address. Use when gauging buying and selling activity around an asset or pool over the stated windows.",
          0.01, "tokens")
async def token_txns(address: str):
    data = await _get_json(DS_BASE + f"/token-pairs/v1/polygon/{address}")
    if not isinstance(data, list) or not data:
        return {"error": "no Polygon pairs for token", "token": address}
    data = _sane_ds_pairs(data, address)
    if isinstance(data, dict):
        return data
    out = {"token": address, "pairs": len(data)}
    for window in ("m5", "h1", "h6", "h24"):
        buys = sum((p.get("txns") or {}).get(window, {}).get("buys") or 0 for p in data)
        sells = sum((p.get("txns") or {}).get(window, {}).get("sells") or 0 for p in data)
        out[window] = {"buys": buys, "sells": sells}
    return out


async def _curated_composite(symbol):
    t = CURATED_BY_SYMBOL[symbol]
    meta = await _token_meta(t["address"])
    price = await token_price(t["address"])
    out = {"curated": t}
    if isinstance(meta, dict) and "error" not in meta:
        out["onchain"] = meta
    if isinstance(price, dict) and "error" not in price:
        out["market"] = price
    return out


@endpoint("/tokens/usdc", "USDC on Polygon (Composite)",
          "Native USDC on Polygon: on-chain metadata plus live DEX market data in one call. Use when checking on-chain metadata and live DEX market data for native USDC on Polygon in one call.",
          0.01, "tokens")
async def token_usdc():
    return await _curated_composite("USDC")


@endpoint("/tokens/usdt", "USDT on Polygon (Composite)",
          "PoS-bridged USDT on Polygon: on-chain metadata plus live DEX market data in one call. Use when checking on-chain metadata and live DEX market data for PoS-bridged USDT on Polygon in one call.",
          0.01, "tokens")
async def token_usdt():
    return await _curated_composite("USDT")


@endpoint("/tokens/weth", "WETH on Polygon (Composite)",
          "PoS-bridged WETH on Polygon: on-chain metadata plus live DEX market data in one call. Use when checking on-chain metadata and live DEX market data for PoS-bridged WETH on Polygon in one call.",
          0.01, "tokens")
async def token_weth():
    return await _curated_composite("WETH")


@endpoint("/tokens/wpol", "WPOL (Composite)",
          "Wrapped POL on Polygon: on-chain metadata plus live DEX market data in one call. Use when checking on-chain metadata and live DEX market data for wrapped POL on Polygon in one call.",
          0.01, "tokens")
async def token_wpol():
    return await _curated_composite("WPOL")


@endpoint("/tokens/dai", "DAI on Polygon (Composite)",
          "PoS-bridged DAI on Polygon: on-chain metadata plus live DEX market data in one call. Use when checking on-chain metadata and live DEX market data for PoS-bridged DAI on Polygon in one call.",
          0.01, "tokens")
async def token_dai():
    return await _curated_composite("DAI")


@endpoint("/tokens/wbtc", "WBTC on Polygon (Composite)",
          "PoS-bridged WBTC on Polygon: on-chain metadata plus live DEX market data in one call. Use when checking on-chain metadata and live DEX market data for PoS-bridged WBTC on Polygon in one call.",
          0.01, "tokens")
async def token_wbtc():
    return await _curated_composite("WBTC")


@endpoint("/tokens/aave-token", "AAVE Token on Polygon (Composite)",
          "AAVE (PoS) on Polygon: on-chain metadata plus live DEX market data in one call. Use when checking on-chain metadata and live DEX market data for AAVE (PoS) on Polygon in one call.",
          0.01, "tokens")
async def token_aave():
    return await _curated_composite("AAVE")


@endpoint("/tokens/link", "LINK on Polygon (Composite)",
          "ChainLink token (PoS) on Polygon: on-chain metadata plus live DEX market data in one call. Use when checking on-chain metadata and live DEX market data for the Chainlink token (PoS) on Polygon in one call.",
          0.01, "tokens")
async def token_link():
    return await _curated_composite("LINK")


@endpoint("/tokens/uni", "UNI on Polygon (Composite)",
          "Uniswap token (PoS) on Polygon: on-chain metadata plus live DEX market data in one call. Use when checking on-chain metadata and live DEX market data for the Uniswap token (PoS) on Polygon in one call.",
          0.01, "tokens")
async def token_uni():
    return await _curated_composite("UNI")


@endpoint("/tokens/crv", "CRV on Polygon (Composite)",
          "Curve DAO token (PoS) on Polygon: on-chain metadata plus live DEX market data in one call. Use when checking on-chain metadata and live DEX market data for the Curve DAO token (PoS) on Polygon in one call.",
          0.01, "tokens")
async def token_crv():
    return await _curated_composite("CRV")


@endpoint("/tokens/list/top", "Top Polygon Ecosystem Tokens",
          "Top tokens of the Polygon ecosystem by market cap (CoinGecko category polygon-ecosystem), top 25 with prices and 24h changes. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          0.02, "tokens")
async def tokens_list_top():
    data = await _cached("cg_ecosystem_markets", 120, lambda: _get_json(
        CG_BASE + "/coins/markets",
        params={"vs_currency": "usd", "category": "polygon-ecosystem",
                "order": "market_cap_desc", "per_page": 25, "page": 1,
                "price_change_percentage": "24h,7d"}))
    if not isinstance(data, list):
        return data
    keep = ["id", "symbol", "name", "current_price", "market_cap",
            "market_cap_rank", "total_volume", "price_change_percentage_24h",
            "price_change_percentage_7d_in_currency", "circulating_supply"]
    rows = []
    for tok in data:
        row = {k: tok.get(k) for k in keep}
        guard = _stablecoin_cg_guard_error(tok.get("id"),
                                           tok.get("current_price"))
        if guard:
            row["current_price"] = None
            row["price_sanity"] = "rejected_out_of_band"
            row["rejected_price_usd"] = guard["rejected_price_usd"]
            row["sanity_band_usd"] = guard["sanity_band_usd"]
        if tok.get("id") == "matic-network":
            # Stale legacy id (frozen ~$0.126, zero mcap): never
            # serve its price as live; POL is the same asset.
            row["rejected_price_usd"] = row["current_price"]
            row["current_price"] = None
            row["price_sanity"] = "stale_legacy_id"
            row["migrated_to"] = "polygon-ecosystem-token"
        rows.append(row)
    return {"count": len(data), "tokens": rows}


@endpoint("/tokens/trending", "Trending Tokens on Polygon",
          "Tokens behind the trending GeckoTerminal pools on Polygon PoS right now — the ecosystem's live trending set. Use when screening the tokens behind the currently trending GeckoTerminal pools on Polygon PoS.",
          0.01, "tokens")
async def tokens_trending():
    data = await _get_json(GT_BASE + "/networks/polygon_pos/trending_pools")
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return data
    seen, out = set(), []
    rels = (data.get("included") or [])
    names = {}
    for inc in rels:
        if inc.get("type") == "token":
            a = inc.get("attributes") or {}
            names[inc.get("id")] = {"address": a.get("address"),
                                    "name": a.get("name"),
                                    "symbol": a.get("symbol")}
    for p in rows:
        rel = ((p.get("relationships") or {}).get("base_token") or {}).get("data") or {}
        tid = rel.get("id")
        if tid and tid not in seen:
            seen.add(tid)
            info = names.get(tid) or {}
            a = p.get("attributes") or {}
            row = {**info,
                   "price_usd": a.get("base_token_price_usd"),
                   "pool": a.get("address")}
            guard = _stablecoin_guard_error(
                info.get("address"), a.get("base_token_price_usd"))
            if guard:
                row["price_usd"] = None
                row["price_sanity"] = "rejected_out_of_band"
                row["rejected_price_usd"] = guard["rejected_price_usd"]
                row["sanity_band_usd"] = guard["sanity_band_usd"]
            out.append(row)
    return {"count": len(out), "tokens": out[:20]}


@endpoint("/tokens/search", "Token Search (Polygon)",
          "Search tokens trading on Polygon via DexScreener (Polygon pairs only, tokens deduplicated). Query: q. Use when you have a name, symbol, or partial identifier and need to find matching tokens before a detailed lookup.",
          0.01, "tokens")
async def tokens_search(q: str):
    data = await _get_json(DS_BASE + "/latest/dex/search", params={"q": q})
    pairs = data.get("pairs") if isinstance(data, dict) else None
    if not isinstance(pairs, list):
        return data
    seen, out = set(), []
    for p in pairs:
        if p.get("chainId") != "polygon":
            continue
        bt = p.get("baseToken") or {}
        addr = (bt.get("address") or "").lower()
        if addr and addr not in seen:
            seen.add(addr)
            row = {"address": bt.get("address"),
                   "name": bt.get("name"), "symbol": bt.get("symbol"),
                   "price_usd": p.get("priceUsd"),
                   "liquidity_usd": (p.get("liquidity") or {}).get("usd")}
            guard = _stablecoin_guard_error(addr, p.get("priceUsd"))
            if guard:
                row["price_usd"] = None
                row["price_sanity"] = "rejected_out_of_band"
                row["rejected_price_usd"] = guard["rejected_price_usd"]
                row["sanity_band_usd"] = guard["sanity_band_usd"]
            out.append(row)
    return {"query": q, "count": len(out), "tokens": out[:25]}


@endpoint("/tokens/by-id/{coin_id}", "Token Market by CoinGecko ID",
          "Full CoinGecko market trim for any coin id (price, market cap, changes, ATH, supply) — works for Polygon ecosystem tokens and any other listed asset. Path: coin_id. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          0.01, "tokens")
async def token_by_id(coin_id: str):
    if str(coin_id).lower() == "matic-network":
        return await pol_matic()
    return _cg_market_trim(await _cg_coin(coin_id))


@endpoint("/tokens/gt/{address}", "Token Info (GeckoTerminal)",
          "GeckoTerminal token info for a Polygon PoS token: price, FDV, market cap, total supply, 24h volume. Path: token address. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          0.01, "tokens")
async def token_gt(address: str):
    data = await _get_json(GT_BASE + f"/networks/polygon_pos/tokens/{address}")
    row = data.get("data") if isinstance(data, dict) else None
    if not isinstance(row, dict):
        return data
    a = row.get("attributes") or {}
    keep = ["address", "name", "symbol", "decimals", "price_usd",
            "fdv_usd", "market_cap_usd", "total_supply",
            "normalized_total_supply", "total_reserve_in_usd"]
    guard = _stablecoin_guard_error(address, a.get("price_usd"))
    if guard:
        return guard
    out = {k: a.get(k) for k in keep}
    out["volume_24h_usd"] = (a.get("volume_usd") or {}).get("h24")
    return out


# ===== nfts (10) =====

@endpoint("/nfts/{collection}/info", "NFT Collection Info",
          "ERC721 collection metadata read on-chain on Polygon: name, symbol, total supply where the contract exposes it. Path: collection address. Use when reviewing an NFT collection’s profile or statistics before selecting an item for a detailed lookup.",
          0.01, "nfts")
async def nft_info(collection: str):
    from polygon_lib import _erc20_str
    name = await _erc20_str(collection, "name()")
    if isinstance(name, dict):
        return name
    symbol = await _erc20_str(collection, "symbol()")
    supply = await _erc20_uint(collection, "totalSupply()")
    return {"collection": collection, "name": name, "symbol": symbol,
            "total_supply": supply if isinstance(supply, int) else None}


@endpoint("/nfts/{collection}/owner/{token_id}", "NFT Owner",
          "Owner of one ERC721 token on Polygon (ownerOf). Path: collection, token_id. Use when verifying the current owner of an NFT before updating a record or contacting a holder.",
          0.01, "nfts")
async def nft_owner(collection: str, token_id: int):
    raw = await _eth_call(collection, _sel("ownerOf(uint256)")
                          + _enc_uint(int(token_id)))
    if isinstance(raw, dict):
        return raw
    return {"collection": collection, "token_id": int(token_id),
            "owner": _dec_addr(raw)}


@endpoint("/nfts/{collection}/balance/{wallet}", "NFT Balance",
          "How many NFTs of a collection a wallet holds on Polygon (ERC721 balanceOf). Path: collection, wallet. Use when verifying how many NFTs from a collection a wallet holds.",
          0.01, "nfts")
async def nft_balance(collection: str, wallet: str):
    raw = await _erc20_uint(collection, "balanceOf(address)", _enc_addr(wallet))
    if isinstance(raw, dict):
        return raw
    return {"collection": collection, "wallet": wallet, "balance": raw}


@endpoint("/nfts/{collection}/uri/{token_id}", "NFT Token URI + Metadata",
          "tokenURI of one NFT on Polygon, with the metadata JSON fetched and trimmed when the URI is an HTTP(S) JSON document. Path: collection, token_id. Use when retrieving an NFT’s metadata location before displaying or cataloguing it.",
          0.01, "nfts")
async def nft_uri(collection: str, token_id: int):
    from polygon_lib import _erc20_str
    raw = await _eth_call(collection, _sel("tokenURI(uint256)")
                          + _enc_uint(int(token_id)))
    if isinstance(raw, dict):
        return raw
    uri = _dec_str(raw)
    out = {"collection": collection, "token_id": int(token_id), "uri": uri}
    if uri.startswith(("http://", "https://")):
        meta = await _fetch_public_json(uri)
        if isinstance(meta, dict) and "error" not in meta:
            out["metadata"] = {k: meta.get(k) for k in
                               ["name", "description", "image",
                                "external_url", "attributes"]
                               if k in meta}
    return out


@endpoint("/nfts/{collection}/approved/{token_id}", "NFT Approved Address",
          "The approved address for one ERC721 token on Polygon (getApproved) — zero address when none. Path: collection, token_id. Use when checking which address is approved to transfer a specific NFT.",
          0.01, "nfts")
async def nft_approved(collection: str, token_id: int):
    raw = await _eth_call(collection, _sel("getApproved(uint256)")
                          + _enc_uint(int(token_id)))
    if isinstance(raw, dict):
        return raw
    return {"collection": collection, "token_id": int(token_id),
            "approved": _dec_addr(raw)}


@endpoint("/nfts/{collection}/interfaces", "NFT Interface Support",
          "Interface support of a Polygon NFT contract (supportsInterface): ERC721, ERC721Metadata, ERC1155, ERC2981 royalties, ERC165. Path: collection. Use when checking which token interfaces a collection contract supports before integrating with it.",
          0.01, "nfts")
async def nft_interfaces(collection: str):
    async def sup(iid):
        raw = await _eth_call(collection, _sel("supportsInterface(bytes4)")
                              + iid.replace("0x", "").ljust(64, "0"))
        return _dec_uint(raw) != 0 if isinstance(raw, str) else None
    return {"collection": collection,
            "erc165": await sup("0x01ffc9a7"),
            "erc721": await sup("0x80ac58cd"),
            "erc721_metadata": await sup("0x5b5e139f"),
            "erc1155": await sup("0xd9b67a26"),
            "erc2981_royalties": await sup("0x2a55205a")}


@endpoint("/nfts/{collection}/transfers", "NFT Collection Transfers",
          "Recent Transfer events of an NFT collection on Polygon (eth_getLogs). Query: blocks (default 50, max 100). Path: collection. Use when tracing recent asset transfers connected to an address, token, or collection.",
          0.01, "nfts")
async def nft_transfers(collection: str, blocks: int = 50):
    blocks = max(1, min(int(blocks), 100))
    latest = await _latest_block_number()
    if latest is None:
        return {"error": "could not read latest block"}
    logs = await _rpc("eth_getLogs", [{
        "fromBlock": hex(latest - blocks), "toBlock": hex(latest),
        "address": collection, "topics": [_TRANSFER_TOPIC]}])
    if isinstance(logs, dict):
        return logs
    items = []
    for l in logs[:50]:
        topics = l.get("topics") or []
        items.append({
            "block_number": _hex_int(l.get("blockNumber")),
            "tx_hash": l.get("transactionHash"),
            "from": "0x" + topics[1][-40:] if len(topics) > 1 else None,
            "to": "0x" + topics[2][-40:] if len(topics) > 2 else None,
            "token_id": _hex_int(topics[3]) if len(topics) > 3 else None})
    return {"collection": collection, "from_block": latest - blocks,
            "to_block": latest, "transfer_count": len(logs),
            "transfers": items, "truncated": len(logs) > 50}


@endpoint("/nfts/{collection}/supply", "NFT Collection Supply",
          "Total supply of an NFT collection on Polygon (totalSupply), where the contract exposes it. Path: collection. Use when checking supply as part of a token’s market or contract profile.",
          0.01, "nfts")
async def nft_supply(collection: str):
    raw = await _erc20_uint(collection, "totalSupply()")
    if isinstance(raw, dict):
        return raw
    return {"collection": collection, "total_supply": raw}


@endpoint("/nfts/{collection}/royalty/{token_id}", "NFT Royalty Info",
          "ERC2981 royalty info for one NFT on Polygon: receiver and royalty amount for a 10,000-unit sale price. Path: collection, token_id. Use when checking the royalty receiver and amount for an NFT before calculating a sale payout.",
          0.01, "nfts")
async def nft_royalty(collection: str, token_id: int):
    raw = await _eth_call(collection,
                          _sel("royaltyInfo(uint256,uint256)")
                          + _enc_uint(int(token_id)) + _enc_uint(10000))
    if isinstance(raw, dict):
        return raw
    b = bytes.fromhex(raw[2:])
    if len(b) < 64:
        return {"error": "royaltyInfo not supported by this contract"}
    receiver = "0x" + b[0:32].hex()[-40:]
    amount = int.from_bytes(b[32:64], "big")
    return {"collection": collection, "token_id": int(token_id),
            "receiver": receiver, "royalty_amount_per_10000": amount,
            "royalty_pct": amount / 100}


@endpoint("/nfts/{collection}/exists/{token_id}", "NFT Existence Check",
          "Whether an ERC721 token exists on Polygon (ownerOf succeeds) and who owns it. Path: collection, token_id. Use when verifying that an NFT token ID exists before a detailed lookup.",
          0.01, "nfts")
async def nft_exists(collection: str, token_id: int):
    raw = await _eth_call(collection, _sel("ownerOf(uint256)")
                          + _enc_uint(int(token_id)))
    if isinstance(raw, dict):
        return {"collection": collection, "token_id": int(token_id),
                "exists": False}
    return {"collection": collection, "token_id": int(token_id),
            "exists": True, "owner": _dec_addr(raw)}


# ===== wallets (12) =====

@endpoint("/wallets/{address}/balance", "Wallet POL Balance",
          "POL balance of a Polygon address (eth_getBalance), in POL and USD at the live CoinGecko rate. Path: address. Use when verifying the amount held by a wallet before preparing a balance-dependent report or workflow.",
          0.01, "wallets")
async def wallet_balance(address: str):
    raw = await _rpc("eth_getBalance", [address, "latest"])
    if isinstance(raw, dict):
        return raw
    wei = _hex_int(raw) or 0
    pol = await _pol_price_usd()
    usd = pol.get("usd") if isinstance(pol, dict) else None
    bal = wei / 1e18
    return {"address": address, "balance_wei": str(wei),
            "balance_pol": bal,
            "balance_usd": round(bal * usd, 4) if usd else None,
            "pol_usd": usd}


@endpoint("/wallets/{address}/nonce", "Wallet Nonce",
          "Transaction count (nonce) of a Polygon address, including the pending count. Path: address. Use when checking an address’s transaction count before preparing or diagnosing a transaction.",
          0.01, "wallets")
async def wallet_nonce(address: str):
    latest = await _rpc("eth_getTransactionCount", [address, "latest"])
    pending = await _rpc("eth_getTransactionCount", [address, "pending"])
    if isinstance(latest, dict):
        return latest
    return {"address": address, "nonce": _hex_int(latest),
            "nonce_pending": _hex_int(pending)}


@endpoint("/wallets/{address}/code", "Wallet Contract Check",
          "Whether a Polygon address is a contract, with bytecode size (eth_getCode). Path: address. Use when checking whether an address contains contract code and what that code’s size or hash is.",
          0.01, "wallets")
async def wallet_code(address: str):
    code = await _rpc("eth_getCode", [address, "latest"])
    if isinstance(code, dict):
        return code
    size = (len(code) - 2) // 2 if code and code != "0x" else 0
    return {"address": address, "is_contract": size > 0,
            "code_size_bytes": size}


@endpoint("/wallets/{address}/tokens", "Wallet Token Balances",
          "Balances of the curated Polygon token set (USDC, USDC.e, USDT, DAI, WETH, WPOL, WBTC, AAVE, LINK, UNI, CRV) for one wallet, read on-chain. Path: address. Use when inventorying the token balances held by a wallet before valuing or analysing them.",
          0.01, "wallets")
async def wallet_tokens(address: str):
    out = []
    for t in CURATED_TOKENS:
        raw = await _erc20_uint(t["address"], "balanceOf(address)",
                                _enc_addr(address))
        if isinstance(raw, int):
            out.append({"symbol": t["symbol"], "token": t["address"],
                        "balance_raw": str(raw),
                        "balance": raw / (10 ** t["decimals"])})
    return {"address": address, "tokens": out}


@endpoint("/wallets/{address}/portfolio", "Wallet Portfolio Value",
          "USD portfolio value of a Polygon wallet: POL plus the curated token set, priced from DexScreener best pairs and CoinGecko. Path: address. Use when building a current wallet or account profile before analysing its holdings or activity.",
          0.02, "wallets")
async def wallet_portfolio(address: str):
    bal = await wallet_balance(address)
    tokens = await wallet_tokens(address)
    pol_usd = bal.get("balance_usd") if isinstance(bal, dict) else None
    rows, total = [], pol_usd or 0.0
    for t in (tokens.get("tokens") or []):
        if not t["balance"]:
            rows.append({**t, "price_usd": None, "value_usd": 0.0})
            continue
        price = await token_price(t["token"])
        p = None
        if isinstance(price, dict) and price.get("price_usd"):
            p = float(price["price_usd"])
        value = round(t["balance"] * p, 4) if p else None
        if value:
            total += value
        rows.append({**t, "price_usd": p, "value_usd": value})
    return {"address": address,
            "pol_balance": bal.get("balance_pol") if isinstance(bal, dict) else None,
            "pol_value_usd": pol_usd,
            "tokens": rows,
            "total_value_usd": round(total, 4)}


@endpoint("/wallets/{address}/token/{token}", "Wallet Token Balance",
          "Balance of one arbitrary ERC20 for a Polygon wallet, decimal-decoded. Path: address, token. Use when verifying the amount held by a wallet before preparing a balance-dependent report or workflow.",
          0.01, "wallets")
async def wallet_token(address: str, token: str):
    return await token_balance(token, address)


@endpoint("/wallets/{address}/usdc", "Wallet USDC Balance",
          "Native USDC balance of a Polygon wallet (the asset this service settles in). Path: address. Use when verifying the amount held by a wallet before preparing a balance-dependent report or workflow.",
          0.01, "wallets")
async def wallet_usdc(address: str):
    raw = await _erc20_uint(USDC, "balanceOf(address)", _enc_addr(address))
    if isinstance(raw, dict):
        return raw
    return {"address": address, "token": USDC, "symbol": "USDC",
            "balance_raw": str(raw), "balance": raw / 1e6}


@endpoint("/wallets/{address}/transfers", "Wallet ERC20 Transfers",
          "Recent ERC20 transfers to and from a Polygon wallet (eth_getLogs, both directions). Query: blocks (default 50, max 100). Path: address. Use when tracing recent asset transfers connected to an address, token, or collection.",
          0.02, "wallets")
async def wallet_transfers(address: str, blocks: int = 50):
    blocks = max(1, min(int(blocks), 100))
    latest = await _latest_block_number()
    if latest is None:
        return {"error": "could not read latest block"}
    topic_addr = _addr_topic(address)
    incoming = await _rpc("eth_getLogs", [{
        "fromBlock": hex(latest - blocks), "toBlock": hex(latest),
        "topics": [_TRANSFER_TOPIC, None, topic_addr]}])
    outgoing = await _rpc("eth_getLogs", [{
        "fromBlock": hex(latest - blocks), "toBlock": hex(latest),
        "topics": [_TRANSFER_TOPIC, topic_addr]}])
    def shape(logs, direction):
        if not isinstance(logs, list):
            return []
        return [{"direction": direction,
                 "token": l.get("address"),
                 "block_number": _hex_int(l.get("blockNumber")),
                 "tx_hash": l.get("transactionHash"),
                 "value_raw": str(_hex_int(l.get("data")) or 0)}
                for l in logs[:40]]
    ins = shape(incoming, "in")
    outs = shape(outgoing, "out")
    return {"address": address, "from_block": latest - blocks,
            "to_block": latest,
            "incoming_count": len(incoming) if isinstance(incoming, list) else None,
            "outgoing_count": len(outgoing) if isinstance(outgoing, list) else None,
            "transfers": (ins + outs)[:60]}


@endpoint("/wallets/{address}/approvals", "Wallet Token Approvals",
          "Recent ERC20 Approval events granted by a Polygon wallet (eth_getLogs) — what the wallet has authorized spenders to move. Query: blocks (default 100, max 100). Path: address. Use when reviewing the token permissions a wallet has granted before assessing its approval exposure.",
          0.01, "wallets")
async def wallet_approvals(address: str, blocks: int = 100):
    blocks = max(1, min(int(blocks), 100))
    latest = await _latest_block_number()
    if latest is None:
        return {"error": "could not read latest block"}
    # Public RPCs cap eth_getLogs ranges (~50 blocks on publicnode):
    # walk the window in 50-block chunks.
    logs = []
    start = latest - blocks
    while start <= latest:
        end = min(start + 49, latest)
        chunk = await _rpc("eth_getLogs", [{
            "fromBlock": hex(start), "toBlock": hex(end),
            "topics": [_APPROVAL_TOPIC, _addr_topic(address)]}])
        if isinstance(chunk, dict):
            return chunk
        logs.extend(chunk or [])
        start = end + 1
    items = [{"token": l.get("address"),
              "block_number": _hex_int(l.get("blockNumber")),
              "tx_hash": l.get("transactionHash"),
              "spender": "0x" + l["topics"][2][-40:] if len(l.get("topics") or []) > 2 else None,
              "value_raw": str(_hex_int(l.get("data")) or 0)}
             for l in logs[:50]]
    return {"address": address, "from_block": latest - blocks,
            "to_block": latest, "approval_count": len(logs),
            "approvals": items, "truncated": len(logs) > 50}


@endpoint("/wallets/{address}/defi", "Wallet Aave Position",
          "A Polygon wallet's Aave V3 position, read on-chain (getUserAccountData): total collateral, debt, available borrows, liquidation threshold, LTV, health factor (USD base currency, 8dp). Path: address. Use when checking service or network health before relying on time-sensitive reads.",
          0.02, "wallets")
async def wallet_defi(address: str):
    raw = await _eth_call(AAVE_V3_POOL,
                          _sel("getUserAccountData(address)")
                          + _enc_addr(address))
    if isinstance(raw, dict):
        return raw
    b = bytes.fromhex(raw[2:])
    if len(b) < 192:
        return {"error": "unexpected Aave response"}
    vals = [int.from_bytes(b[i * 32:(i + 1) * 32], "big") for i in range(6)]
    return {"address": address, "pool": AAVE_V3_POOL,
            "total_collateral_usd": vals[0] / 1e8,
            "total_debt_usd": vals[1] / 1e8,
            "available_borrows_usd": vals[2] / 1e8,
            "liquidation_threshold_pct": vals[3] / 100,
            "ltv_pct": vals[4] / 100,
            "health_factor": (vals[5] / 1e18) if vals[5] < 2 ** 255 else None}


@endpoint("/wallets/{address}/summary", "Wallet Summary",
          "Composite Polygon wallet summary: POL balance + USD, nonce, contract check, non-zero curated token balances. Path: address. Use when building a current wallet or account profile before analysing its holdings or activity.",
          0.01, "wallets")
async def wallet_summary(address: str):
    bal = await wallet_balance(address)
    nonce = await wallet_nonce(address)
    code = await wallet_code(address)
    tokens = await wallet_tokens(address)
    nonzero = [t for t in (tokens.get("tokens") or []) if t["balance"] > 0]
    return {"address": address, "balance": bal, "nonce": nonce,
            "code": code, "nonzero_tokens": nonzero,
            "nonzero_token_count": len(nonzero)}


@endpoint("/wallets/{address}/nft-balance/{collection}", "Wallet NFT Balance",
          "Balance of one NFT collection for a Polygon wallet (ERC721 balanceOf). Path: address, collection. Use when verifying how many NFTs from a collection a wallet holds.",
          0.01, "wallets")
async def wallet_nft_balance(address: str, collection: str):
    return await nft_balance(collection, address)


# ===== pol market (19) =====

_CG_POL = "polygon-ecosystem-token"
# CoinGecko's legacy matic-network id is STALE since the MATIC->POL
# migration: frozen ~$0.126 price, zero market cap/volume, null
# changes (verified Dec 24, 2026, vs live POL ~$0.057). Never serve
# it as a live price; the MATIC surfaces below alias to POL (the
# same asset post-migration) with the legacy id annotated.
_CG_MATIC = "matic-network"
_MATIC_NOTE = ("MATIC migrated to POL; CoinGecko's matic-network id "
               "is stale (frozen price, zero market cap), so this "
               "is live POL market data for the same asset")


async def _cg_coin(coin_id, market=True):
    return await _cached(f"cg_coin_{coin_id}", 120, lambda: _get_json(
        CG_BASE + f"/coins/{coin_id}",
        params={"localization": "false", "tickers": "false",
                "market_data": "true" if market else "false",
                "community_data": "false", "developer_data": "false"}))


def _cg_market_trim(data):
    md = data.get("market_data") if isinstance(data, dict) else None
    if not isinstance(md, dict):
        return data
    guard = _stablecoin_cg_guard_error(
        data.get("id"),
        ((md.get("current_price") or {}).get("usd")
         if isinstance(md.get("current_price"), dict) else None))
    if guard:
        return guard
    def usd(field):
        v = md.get(field) or {}
        return v.get("usd") if isinstance(v, dict) else None
    return {"id": data.get("id"), "symbol": data.get("symbol"),
            "name": data.get("name"),
            "price_usd": usd("current_price"),
            "market_cap_usd": usd("market_cap"),
            "fully_diluted_valuation_usd": usd("fully_diluted_valuation"),
            "total_volume_usd": usd("total_volume"),
            "high_24h_usd": usd("high_24h"), "low_24h_usd": usd("low_24h"),
            "price_change_24h_pct": md.get("price_change_percentage_24h"),
            "price_change_7d_pct": md.get("price_change_percentage_7d"),
            "price_change_30d_pct": md.get("price_change_percentage_30d"),
            "ath_usd": usd("ath"), "ath_change_pct": md.get("ath_change_percentage", {}).get("usd") if isinstance(md.get("ath_change_percentage"), dict) else None,
            "ath_date": (md.get("ath_date") or {}).get("usd"),
            "atl_usd": usd("atl"),
            "circulating_supply": md.get("circulating_supply"),
            "total_supply": md.get("total_supply"),
            "max_supply": md.get("max_supply"),
            "market_cap_rank": md.get("market_cap_rank"),
            "last_updated": data.get("last_updated")}


@endpoint("/pol/price", "POL Price & Market",
          "POL (ex-MATIC) full market data from CoinGecko: price, market cap, FDV, volume, 24h/7d/30d changes, ATH, supply. Use when a current price is needed for valuation, comparison, or display.",
          0.01, "pol")
async def pol_price():
    return _cg_market_trim(await _cg_coin(_CG_POL))


@endpoint("/pol/matic", "Legacy MATIC Market",
          "Legacy MATIC market data: MATIC migrated to POL (same asset), and CoinGecko's matic-network id is stale, so this returns live POL price, market cap and changes with the legacy id annotated. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          0.01, "pol")
async def pol_matic():
    data = _cg_market_trim(await _cg_coin(_CG_POL))
    if isinstance(data, dict) and "error" not in data:
        data = {**data, "legacy_id": _CG_MATIC,
                "legacy_symbol": "matic", "migrated_to": _CG_POL,
                "note": _MATIC_NOTE}
    return data


@endpoint("/pol/simple", "POL Simple Price",
          "POL and MATIC simple prices from CoinGecko: USD price, 24h change, 24h volume, market cap in one light call. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          0.01, "pol")
async def pol_simple():
    data = await _get_json(CG_BASE + "/simple/price", params={
        "ids": _CG_POL, "vs_currencies": "usd",
        "include_market_cap": "true", "include_24hr_vol": "true",
        "include_24hr_change": "true"})
    if isinstance(data, dict) and isinstance(data.get(_CG_POL), dict):
        data[_CG_MATIC] = {**data[_CG_POL], "migrated_to": _CG_POL,
                           "note": _MATIC_NOTE}
    return data


@endpoint("/pol/ohlc", "POL OHLC Candles",
          "POL OHLC candles from CoinGecko. Query: days (1, 7, 14, 30, 90; default 7). Use when reviewing price candles over the stated window to assess trend and volatility rather than relying on a spot price.",
          0.01, "pol")
async def pol_ohlc(days: int = 7):
    data = await _get_json(CG_BASE + f"/coins/{_CG_POL}/ohlc",
                           params={"vs_currency": "usd", "days": days})
    if not isinstance(data, list):
        return data
    return {"days": days, "candles": [
        {"ts": c[0], "open": c[1], "high": c[2], "low": c[3], "close": c[4]}
        for c in data]}


@endpoint("/pol/chart/24h", "POL Price Chart 24h",
          "POL price + volume chart points for the last 24 hours (CoinGecko market_chart, tail-trimmed). Use when reviewing how POL price + volume chart points for the last 24 hours (CoinGecko market_chart, tail-trimmed) changed over time rather than relying on a current snapshot.",
          0.01, "pol")
async def pol_chart_24h():
    data = await _get_json(CG_BASE + f"/coins/{_CG_POL}/market_chart",
                           params={"vs_currency": "usd", "days": 1})
    if not isinstance(data, dict) or "error" in data:
        return data
    return {"prices": (data.get("prices") or [])[-48:],
            "volumes": (data.get("total_volumes") or [])[-48:]}


@endpoint("/pol/chart/7d", "POL Price Chart 7d",
          "POL price + volume chart points for the last 7 days (CoinGecko market_chart, tail-trimmed). Use when reviewing how POL price + volume chart points for the last 7 days (CoinGecko market_chart, tail-trimmed) changed over time rather than relying on a current snapshot.",
          0.01, "pol")
async def pol_chart_7d():
    data = await _get_json(CG_BASE + f"/coins/{_CG_POL}/market_chart",
                           params={"vs_currency": "usd", "days": 7})
    if not isinstance(data, dict) or "error" in data:
        return data
    return {"prices": (data.get("prices") or [])[-56:],
            "volumes": (data.get("total_volumes") or [])[-56:]}


@endpoint("/pol/chart/30d", "POL Price Chart 30d",
          "POL price + volume chart points for the last 30 days (CoinGecko market_chart, tail-trimmed). Use when reviewing how POL price + volume chart points for the last 30 days (CoinGecko market_chart, tail-trimmed) changed over time rather than relying on a current snapshot.",
          0.01, "pol")
async def pol_chart_30d():
    data = await _get_json(CG_BASE + f"/coins/{_CG_POL}/market_chart",
                           params={"vs_currency": "usd", "days": 30})
    if not isinstance(data, dict) or "error" in data:
        return data
    return {"prices": (data.get("prices") or [])[-60:],
            "volumes": (data.get("total_volumes") or [])[-60:]}


@endpoint("/pol/history", "POL Price on Date",
          "POL market snapshot on a past date (CoinGecko history). Query: date (dd-mm-yyyy). Use when reviewing how POL market snapshot on a past date (CoinGecko history) changed over time rather than relying on a current snapshot.",
          0.01, "pol")
async def pol_history(date: str):
    data = await _get_json(CG_BASE + f"/coins/{_CG_POL}/history",
                           params={"date": date})
    if not isinstance(data, dict) or "error" in data:
        return data
    md = data.get("market_data") or {}
    return {"date": date,
            "price_usd": (md.get("current_price") or {}).get("usd"),
            "market_cap_usd": (md.get("market_cap") or {}).get("usd"),
            "total_volume_usd": (md.get("total_volume") or {}).get("usd")}


@endpoint("/pol/markets", "POL Markets Row",
          "CoinGecko markets-table rows for POL and MATIC: price, market cap rank, volume, sparkline-free summary. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          0.01, "pol")
async def pol_markets():
    data = await _get_json(CG_BASE + "/coins/markets", params={
        "vs_currency": "usd", "ids": _CG_POL,
        "price_change_percentage": "1h,24h,7d"})
    if not isinstance(data, list):
        return data
    keep = ["id", "symbol", "name", "current_price", "market_cap",
            "market_cap_rank", "total_volume",
            "price_change_percentage_1h_in_currency",
            "price_change_percentage_24h",
            "price_change_percentage_7d_in_currency"]
    rows = [{k: t.get(k) for k in keep} for t in data]
    if rows:
        rows.append({**rows[0], "id": _CG_MATIC, "symbol": "matic",
                     "name": "MATIC (migrated to POL)",
                     "migrated_to": _CG_POL, "note": _MATIC_NOTE})
    return {"markets": rows}


@endpoint("/pol/global", "Crypto Global Stats",
          "Global crypto market stats from CoinGecko (total market cap, volume, BTC/ETH dominance) with POL's share computed. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          0.01, "pol")
async def pol_global():
    data = await _cached("cg_global", 120, lambda: _get_json(CG_BASE + "/global"))
    g = data.get("data") if isinstance(data, dict) else None
    if not isinstance(g, dict):
        return data
    pol = await _pol_price_usd()
    total_mcap = (g.get("total_market_cap") or {}).get("usd")
    return {"total_market_cap_usd": total_mcap,
            "total_volume_usd": (g.get("total_volume") or {}).get("usd"),
            "market_cap_percentage": g.get("market_cap_percentage"),
            "active_cryptocurrencies": g.get("active_cryptocurrencies"),
            "markets": g.get("markets"),
            "pol_price_usd": pol.get("usd") if isinstance(pol, dict) else None,
            "updated_at": g.get("updated_at")}


@endpoint("/pol/trending", "Trending Coins (CoinGecko)",
          "CoinGecko's trending-search coins right now (global), with market cap ranks — the discovery feed POL competes in. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.",
          0.01, "pol")
async def pol_trending():
    data = await _get_json(CG_BASE + "/search/trending")
    coins = data.get("coins") if isinstance(data, dict) else None
    if not isinstance(coins, list):
        return data
    out = []
    for c in coins[:15]:
        item = c.get("item") or {}
        d = item.get("data") or {}
        out.append({"id": item.get("id"), "name": item.get("name"),
                    "symbol": item.get("symbol"),
                    "market_cap_rank": item.get("market_cap_rank"),
                    "price_usd": d.get("price"),
                    "price_change_24h_pct": (d.get("price_change_percentage_24h") or {}).get("usd")})
    return {"trending": out}


@endpoint("/pol/tickers", "POL Exchange Tickers",
          "Top exchange tickers for POL from CoinGecko: market, pair, last price, volume, spread (top 15 by volume). Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          0.01, "pol")
async def pol_tickers():
    data = await _cached("cg_pol_tickers", 120, lambda: _get_json(
        CG_BASE + f"/coins/{_CG_POL}/tickers",
        params={"per_page": 50, "page": 1}))
    tickers = data.get("tickers") if isinstance(data, dict) else None
    if not isinstance(tickers, list):
        return data
    tickers = sorted(tickers, key=lambda t: t.get("converted_volume", {}).get("usd") or 0,
                     reverse=True)
    out = [{"market": (t.get("market") or {}).get("name"),
            "base": t.get("base"), "target": t.get("target"),
            "last_usd": (t.get("converted_last") or {}).get("usd"),
            "volume_usd": (t.get("converted_volume") or {}).get("usd"),
            "bid_ask_spread_pct": t.get("bid_ask_spread_percentage"),
            "is_stale": t.get("is_stale"), "is_anomaly": t.get("is_anomaly")}
           for t in tickers[:15]]
    return {"tickers": out}


@endpoint("/pol/pairs", "POL DEX Pairs",
          "DEX pairs for wrapped POL on Polygon (DexScreener): the liquid POL markets with prices and volumes. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          0.01, "pol")
async def pol_pairs():
    wpol = CURATED_BY_SYMBOL["WPOL"]["address"]
    data = await _get_json(DS_BASE + f"/token-pairs/v1/polygon/{wpol}")
    if not isinstance(data, list):
        return data
    data = _sane_ds_pairs(data, wpol)
    if isinstance(data, dict):
        return data
    pairs = sorted(data, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0,
                   reverse=True)
    out = [{"pair_address": p.get("pairAddress"), "dex": p.get("dexId"),
            "quote_symbol": (p.get("quoteToken") or {}).get("symbol"),
            "price_usd": p.get("priceUsd"),
            "liquidity_usd": (p.get("liquidity") or {}).get("usd"),
            "volume_24h_usd": (p.get("volume") or {}).get("h24")}
           for p in pairs[:10]]
    return {"token": wpol, "symbol": "WPOL", "pairs": out}


@endpoint("/pol/supply", "POL Supply",
          "POL supply figures from CoinGecko: circulating, total, max supply, and the share in circulation. Use when checking supply as part of a token’s market or contract profile.",
          0.01, "pol")
async def pol_supply():
    data = _cg_market_trim(await _cg_coin(_CG_POL))
    if not isinstance(data, dict) or "error" in data:
        return data
    circ, total = data.get("circulating_supply"), data.get("total_supply")
    return {"circulating_supply": circ, "total_supply": total,
            "max_supply": data.get("max_supply"),
            "pct_in_circulation": round(100 * circ / total, 2) if circ and total else None,
            "market_cap_usd": data.get("market_cap_usd")}


@endpoint("/pol/ath", "POL All-Time High/Low",
          "POL all-time high and low from CoinGecko: prices, dates, and distance from ATH at the current price. Use when comparing a current price with an asset’s historical extremes.",
          0.01, "pol")
async def pol_ath():
    data = _cg_market_trim(await _cg_coin(_CG_POL))
    if not isinstance(data, dict) or "error" in data:
        return data
    price, ath = data.get("price_usd"), data.get("ath_usd")
    return {"price_usd": price, "ath_usd": ath,
            "ath_date": data.get("ath_date"),
            "ath_change_pct": data.get("ath_change_pct"),
            "distance_from_ath_pct": round(100 * (price - ath) / ath, 2) if price and ath else None,
            "atl_usd": data.get("atl_usd")}


@endpoint("/pol/rank", "POL Market Rank",
          "POL's market-cap rank globally and inside the Polygon ecosystem category (CoinGecko). Use when checking POL’s market-cap rank globally and within the Polygon ecosystem category.",
          0.01, "pol")
async def pol_rank():
    data = _cg_market_trim(await _cg_coin(_CG_POL))
    eco = await tokens_list_top()
    eco_rank = None
    if isinstance(eco, dict):
        for i, t in enumerate(eco.get("tokens") or []):
            if t.get("id") == _CG_POL:
                eco_rank = i + 1
    return {"global_market_cap_rank": data.get("market_cap_rank") if isinstance(data, dict) else None,
            "ecosystem_rank": eco_rank,
            "market_cap_usd": data.get("market_cap_usd") if isinstance(data, dict) else None}


@endpoint("/pol/dominance", "POL Ecosystem Dominance",
          "POL's share of the Polygon ecosystem's total market cap (CoinGecko category top 100 summed). Use when measuring an asset’s share of total crypto market value.",
          0.02, "pol")
async def pol_dominance():
    data = await _cached("cg_ecosystem_100", 180, lambda: _get_json(
        CG_BASE + "/coins/markets",
        params={"vs_currency": "usd", "category": "polygon-ecosystem",
                "order": "market_cap_desc", "per_page": 100, "page": 1}))
    if not isinstance(data, list):
        return data
    total = sum(t.get("market_cap") or 0 for t in data)
    pol = next((t for t in data if t.get("id") == _CG_POL), None)
    return {"ecosystem_tokens_counted": len(data),
            "ecosystem_market_cap_usd": round(total, 2),
            "pol_market_cap_usd": pol.get("market_cap") if pol else None,
            "pol_share_pct": round(100 * pol["market_cap"] / total, 2) if pol and total else None}


@endpoint("/pol/volume", "POL Volume Profile",
          "POL 24h trading volume, volume/market-cap ratio, and price range (CoinGecko). Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period.",
          0.01, "pol")
async def pol_volume():
    data = _cg_market_trim(await _cg_coin(_CG_POL))
    if not isinstance(data, dict) or "error" in data:
        return data
    vol, mcap = data.get("total_volume_usd"), data.get("market_cap_usd")
    return {"price_usd": data.get("price_usd"),
            "total_volume_24h_usd": vol,
            "market_cap_usd": mcap,
            "volume_to_mcap": round(vol / mcap, 4) if vol and mcap else None,
            "high_24h_usd": data.get("high_24h_usd"),
            "low_24h_usd": data.get("low_24h_usd")}


@endpoint("/pol/summary", "POL Summary",
          "POL composite: price and changes, market cap, volume, ATH distance, plus live staking context (Bor validator count and total staked POL). Use when a current price is needed for valuation, comparison, or display.",
          0.02, "pol")
async def pol_summary():
    data = _cg_market_trim(await _cg_coin(_CG_POL))
    vals = await _rpc("bor_getCurrentValidators", ["latest"])
    total = (sum(int(v.get("power", 0)) for v in vals)
             if isinstance(vals, list) else None)
    return {"market": data,
            "validators": len(vals) if isinstance(vals, list) else None,
            "total_staked_pol": (total / 1e18) if total is not None else None}


# ===== premium composites (8) =====

@endpoint("/premium/chain-health", "Polygon Chain Health Report",
          "Composite chain health: Bor tip and stats, gas oracle, checkpoint + milestone finality status in one report. Use when checking service or network health before relying on time-sensitive reads.",
          0.10, "premium")
async def premium_chain_health():
    from catalog_a import chain_stats, gas_oracle, staking_heimdall_status
    return {"chain_stats": await chain_stats(),
            "gas_oracle": await gas_oracle(),
            "finality": await staking_heimdall_status()}


@endpoint("/premium/defi-snapshot", "Polygon DeFi Snapshot",
          "Composite DeFi snapshot: TVL + changes, DEX volume, fees, stablecoin circulation, top protocols and top yields. Use when a complete Polygon DeFi snapshot is needed in one response instead of assembling the component data from separate endpoints.",
          0.10, "premium")
async def premium_defi_snapshot():
    from catalog_b import defi_summary, defi_yields_top
    return {"summary": await defi_summary(),
            "top_yields": await defi_yields_top()}


@endpoint("/premium/validator-report", "Polygon Validator Report",
          "Composite validator report: Bor set summary, staking-API actives, StakeManager state on Ethereum, latest checkpoint. Use when a complete Polygon validator report is needed in one response instead of assembling the component data from separate endpoints.",
          0.10, "premium")
async def premium_validator_report():
    from catalog_a import (staking_summary, staking_api_validators_active,
                           staking_sm_state)
    return {"summary": await staking_summary(),
            "staking_api_active": await staking_api_validators_active(),
            "stake_manager": await staking_sm_state()}


@endpoint("/premium/token-deep-dive/{address}", "Token Deep Dive",
          "Composite token report: on-chain metadata, DEX price and market aggregate, GeckoTerminal info, recent transfers. Path: token address. Use when a complete token deep dive is needed in one response instead of assembling the component data from separate endpoints. $0.25 USDC per call.",
          0.25, "premium")
async def premium_token_deep_dive(address: str):
    meta = await _token_meta(address)
    price = await token_price(address)
    market = await token_market(address)
    gt = await token_gt(address)
    transfers = await token_transfers(address, blocks=25)
    return {"onchain": meta, "price": price, "market": market,
            "geckoterminal": gt,
            "recent_transfer_count": transfers.get("transfer_count") if isinstance(transfers, dict) else None}


@endpoint("/premium/wallet-intelligence/{address}", "Wallet Intelligence",
          "Composite wallet report: summary, portfolio value, Aave position, recent transfers and approvals. Path: address. Use when a complete wallet intelligence is needed in one response instead of assembling the component data from separate endpoints. $0.25 USDC per call.",
          0.25, "premium")
async def premium_wallet_intelligence(address: str):
    summary = await wallet_summary(address)
    portfolio = await wallet_portfolio(address)
    defi = await wallet_defi(address)
    transfers = await wallet_transfers(address, blocks=25)
    approvals = await wallet_approvals(address, blocks=100)
    return {"summary": summary, "portfolio": portfolio, "aave": defi,
            "recent_transfers": transfers, "recent_approvals": approvals}


@endpoint("/premium/bridge-report", "Polygon Bridge Report",
          "Composite bridge report: bridge TVL and top bridges, PoS state-sync activity, withdrawal exit readiness against the latest checkpoint. Use when a complete Polygon bridge report is needed in one response instead of assembling the component data from separate endpoints.",
          0.10, "premium")
async def premium_bridge_report():
    from catalog_a import bridges_summary, bridges_pos_state_syncs
    return {"summary": await bridges_summary(),
            "state_syncs_50_blocks": await bridges_pos_state_syncs(blocks=50)}


@endpoint("/premium/market-report", "Polygon Market Report",
          "Composite market report: POL summary, top ecosystem tokens, trending tokens, global market context. Use when a complete Polygon market report is needed in one response instead of assembling the component data from separate endpoints.",
          0.25, "premium")
async def premium_market_report():
    summary = await pol_summary()
    top = await tokens_list_top()
    trending = await tokens_trending()
    glob = await pol_global()
    return {"pol": summary, "top_ecosystem_tokens": top,
            "trending_tokens": trending, "global": glob}


@endpoint("/premium/network-report", "Polygon Network Report",
          "The full network report: chain health, DeFi summary, staking summary, bridge summary and POL market summary in one call. Use when checking service or network health before relying on time-sensitive reads.",
          0.25, "premium")
async def premium_network_report():
    from catalog_a import chain_stats, staking_summary, bridges_summary
    from catalog_b import defi_summary
    return {"chain": await chain_stats(),
            "defi": await defi_summary(),
            "staking": await staking_summary(),
            "bridges": await bridges_summary(),
            "pol": await pol_summary()}
