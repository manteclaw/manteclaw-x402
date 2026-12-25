from xrpl_lib import endpoint, _xrpl_rpc, _get_json, NETWORK  # noqa: F401


@endpoint('/market/xrp-chart-180d', 'XRP Market Chart 180d', 'XRP price/market-cap/volume time series, last 180 day(s) (CoinGecko). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '12500', '0.01')
async def market_xrp_chart_180d():
    _url = 'https://api.coingecko.com/api/v3/coins/ripple/market_chart'
    _params = {}
    _params['vs_currency'] = 'usd'
    _params['days'] = '180'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    if data.get('prices') is not None: out['prices'] = data['prices']
    if data.get('market_caps') is not None: out['market_caps'] = data['market_caps']
    if data.get('total_volumes') is not None: out['total_volumes'] = data['total_volumes']
    return out if out else data

@endpoint('/market/xrp-chart-365d', 'XRP Market Chart 365d', 'XRP price/market-cap/volume time series, last 365 day(s) (CoinGecko). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '12500', '0.01')
async def market_xrp_chart_365d():
    _url = 'https://api.coingecko.com/api/v3/coins/ripple/market_chart'
    _params = {}
    _params['vs_currency'] = 'usd'
    _params['days'] = '365'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    if data.get('prices') is not None: out['prices'] = data['prices']
    if data.get('market_caps') is not None: out['market_caps'] = data['market_caps']
    if data.get('total_volumes') is not None: out['total_volumes'] = data['total_volumes']
    return out if out else data

@endpoint('/market/xrp-ohlc-1d', 'XRP OHLC 1d', 'XRP OHLC candles, 1-day window (CoinGecko). Use when reviewing price candles over the stated window to assess trend and volatility rather than relying on a spot price.', '12500', '0.01')
async def market_xrp_ohlc_1d():
    _url = 'https://api.coingecko.com/api/v3/coins/ripple/ohlc'
    _params = {}
    _params['vs_currency'] = 'usd'
    _params['days'] = '1'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    return data

@endpoint('/market/xrp-ohlc-7d', 'XRP OHLC 7d', 'XRP OHLC candles, 7-day window (CoinGecko). Use when reviewing price candles over the stated window to assess trend and volatility rather than relying on a spot price.', '12500', '0.01')
async def market_xrp_ohlc_7d():
    _url = 'https://api.coingecko.com/api/v3/coins/ripple/ohlc'
    _params = {}
    _params['vs_currency'] = 'usd'
    _params['days'] = '7'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    return data

@endpoint('/market/xrp-ohlc-30d', 'XRP OHLC 30d', 'XRP OHLC candles, 30-day window (CoinGecko). Use when reviewing price candles over the stated window to assess trend and volatility rather than relying on a spot price.', '12500', '0.01')
async def market_xrp_ohlc_30d():
    _url = 'https://api.coingecko.com/api/v3/coins/ripple/ohlc'
    _params = {}
    _params['vs_currency'] = 'usd'
    _params['days'] = '30'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    return data

@endpoint('/market/xrp-ohlc-90d', 'XRP OHLC 90d', 'XRP OHLC candles, 90-day window (CoinGecko). Use when reviewing price candles over the stated window to assess trend and volatility rather than relying on a spot price.', '12500', '0.01')
async def market_xrp_ohlc_90d():
    _url = 'https://api.coingecko.com/api/v3/coins/ripple/ohlc'
    _params = {}
    _params['vs_currency'] = 'usd'
    _params['days'] = '90'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    return data

@endpoint('/market/coin-price', 'Coin Price by CoinGecko ID', 'Price, 24h change and market cap for any CoinGecko coin id. Query: coin_id. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '6250', '0.005')
async def market_coin_price(coin_id: str = None):
    _url = 'https://api.coingecko.com/api/v3/simple/price'
    _params = {}
    if coin_id is not None: _params['ids'] = coin_id
    _params['vs_currencies'] = 'usd'
    _params['include_24hr_change'] = True
    _params['include_market_cap'] = True
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    return data

@endpoint('/market/sologenic-price', 'Sologenic (SOLO) Price', 'Sologenic (SOLO) price, 24h change, market cap (CoinGecko). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '6250', '0.005')
async def market_sologenic_price():
    _url = 'https://api.coingecko.com/api/v3/simple/price'
    _params = {}
    _params['ids'] = 'sologenic'
    _params['vs_currencies'] = 'usd'
    _params['include_24hr_change'] = True
    _params['include_market_cap'] = True
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    if data.get('sologenic') is not None: out['sologenic'] = data['sologenic']
    return out if out else data

@endpoint('/market/coreum-price', 'Coreum (COREUM) Price', 'Coreum (COREUM) price, 24h change, market cap (CoinGecko). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '6250', '0.005')
async def market_coreum_price():
    _url = 'https://api.coingecko.com/api/v3/simple/price'
    _params = {}
    _params['ids'] = 'coreum'
    _params['vs_currencies'] = 'usd'
    _params['include_24hr_change'] = True
    _params['include_market_cap'] = True
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    if data.get('coreum') is not None: out['coreum'] = data['coreum']
    return out if out else data

@endpoint('/xrpl-dex/search-rlusd', 'XRPL DEX Search: RLUSD', 'DexScreener search results for RLUSD (XRPL pairs and tokens). Use when you have a name, symbol, or partial identifier and need to find matching DEX pairs before a detailed lookup.', '12500', '0.01')
async def xrpl_dex_search_rlusd():
    _url = 'https://api.dexscreener.com/latest/dex/search'
    _params = {}
    _params['q'] = 'RLUSD'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    _v = data.get('pairs')
    if isinstance(_v, list): out['pairs'] = _v[:15]; out['pairs_count'] = len(_v)
    elif _v is not None: out['pairs'] = _v
    return out if out else data

@endpoint('/xrpl-dex/search-solo', 'XRPL DEX Search: SOLO', 'DexScreener search results for SOLO (XRPL pairs and tokens). Use when you have a name, symbol, or partial identifier and need to find matching DEX pairs before a detailed lookup.', '12500', '0.01')
async def xrpl_dex_search_solo():
    _url = 'https://api.dexscreener.com/latest/dex/search'
    _params = {}
    _params['q'] = 'SOLO'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    _v = data.get('pairs')
    if isinstance(_v, list): out['pairs'] = _v[:15]; out['pairs_count'] = len(_v)
    elif _v is not None: out['pairs'] = _v
    return out if out else data

@endpoint('/xrpl-dex/search-coreum', 'XRPL DEX Search: COREUM', 'DexScreener search results for COREUM (XRPL pairs and tokens). Use when you have a name, symbol, or partial identifier and need to find matching DEX pairs before a detailed lookup.', '12500', '0.01')
async def xrpl_dex_search_coreum():
    _url = 'https://api.dexscreener.com/latest/dex/search'
    _params = {}
    _params['q'] = 'COREUM'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    _v = data.get('pairs')
    if isinstance(_v, list): out['pairs'] = _v[:15]; out['pairs_count'] = len(_v)
    elif _v is not None: out['pairs'] = _v
    return out if out else data

@endpoint('/xrpl-dex/search-xrp', 'XRPL DEX Search: XRP', 'DexScreener search results for XRP (XRPL pairs and tokens). Use when you have a name, symbol, or partial identifier and need to find matching DEX pairs before a detailed lookup.', '12500', '0.01')
async def xrpl_dex_search_xrp():
    _url = 'https://api.dexscreener.com/latest/dex/search'
    _params = {}
    _params['q'] = 'XRP'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    _v = data.get('pairs')
    if isinstance(_v, list): out['pairs'] = _v[:15]; out['pairs_count'] = len(_v)
    elif _v is not None: out['pairs'] = _v
    return out if out else data

@endpoint('/account/nfts', 'Account NFTs', 'NFTs owned by an account. Query: address, limit. Use when building a current account or address profile before analysing its holdings, state, or activity.', '12500', '0.01')
async def account_nfts(address: str = None, limit: int = 100):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('account_nfts', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_nfts'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('account_nfts')
    if isinstance(_v, list): out['account_nfts'] = _v[:25]; out['account_nfts_count'] = len(_v)
    elif _v is not None: out['account_nfts'] = _v
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/nfts-large', 'Account NFTs (Large Page)', 'Up to 400 NFTs owned by an account. Query: address. Use when building a current account or address profile before analysing its holdings, state, or activity.', '12500', '0.01')
async def account_nfts_large(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    params['limit'] = 400
    res = await _xrpl_rpc('account_nfts', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_nfts'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('account_nfts')
    if isinstance(_v, list): out['account_nfts'] = _v[:50]; out['account_nfts_count'] = len(_v)
    elif _v is not None: out['account_nfts'] = _v
    return out

@endpoint('/nft/buy-offers', 'NFT Buy Offers', 'Buy offers for an NFToken. Query: nft_id. Use when checking live buy or sell offers for an NFT before valuing it or reviewing its market.', '12500', '0.01')
async def nft_buy_offers(nft_id: str = None):
    params = {}
    if nft_id is not None: params['nft_id'] = nft_id
    res = await _xrpl_rpc('nft_buy_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'nft_buy_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('nft_id') is not None: out['nft_id'] = res['nft_id']
    return out

@endpoint('/nft/sell-offers', 'NFT Sell Offers', 'Sell offers for an NFToken. Query: nft_id. Use when checking live buy or sell offers for an NFT before valuing it or reviewing its market.', '12500', '0.01')
async def nft_sell_offers(nft_id: str = None):
    params = {}
    if nft_id is not None: params['nft_id'] = nft_id
    res = await _xrpl_rpc('nft_sell_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'nft_sell_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('nft_id') is not None: out['nft_id'] = res['nft_id']
    return out

@endpoint('/nft/history', 'NFT History', 'History of an NFToken: mints, transfers, offers. Query: nft_id. Use when reviewing how history of an NFToken changed over time rather than relying on a current snapshot.', '12500', '0.01')
async def nft_history(nft_id: str = None):
    params = {}
    if nft_id is not None: params['nft_id'] = nft_id
    res = await _xrpl_rpc('nft_history', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'nft_history'}
    out = {}
    _v = res.get('transactions')
    if isinstance(_v, list): out['transactions'] = _v[:20]; out['transactions_count'] = len(_v)
    elif _v is not None: out['transactions'] = _v
    if res.get('nft_id') is not None: out['nft_id'] = res['nft_id']
    if res.get('ledger_index_min') is not None: out['ledger_index_min'] = res['ledger_index_min']
    if res.get('ledger_index_max') is not None: out['ledger_index_max'] = res['ledger_index_max']
    return out

@endpoint('/nft/history-large', 'NFT History (Large Page)', 'Up to 200 history entries for an NFToken. Query: nft_id. Use when reviewing how up to 200 history entries for an NFToken changed over time rather than relying on a current snapshot.', '12500', '0.01')
async def nft_history_large(nft_id: str = None):
    params = {}
    if nft_id is not None: params['nft_id'] = nft_id
    params['limit'] = 200
    res = await _xrpl_rpc('nft_history', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'nft_history'}
    out = {}
    _v = res.get('transactions')
    if isinstance(_v, list): out['transactions'] = _v[:50]; out['transactions_count'] = len(_v)
    elif _v is not None: out['transactions'] = _v
    if res.get('nft_id') is not None: out['nft_id'] = res['nft_id']
    return out

@endpoint('/account/nft-count', 'Account NFT Count', 'Count of NFTs owned by an account. Query: address. Use when building a current account or address profile before analysing its holdings, state, or activity.', '6250', '0.005')
async def account_nft_count(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    params['limit'] = 400
    res = await _xrpl_rpc('account_nfts', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_nfts'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('account_nfts')
    if isinstance(_v, list): out['account_nfts'] = _v[:0]; out['account_nfts_count'] = len(_v)
    elif _v is not None: out['account_nfts'] = _v
    return out

@endpoint('/network/server-state', 'XRPL Server State', 'Full server state: load, ledger ranges, validator state. Use when diagnosing node load, ledger range, or validator state.', '6250', '0.005')
async def network_server_state():
    params = {}
    res = await _xrpl_rpc('server_state', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'server_state'}
    out = {}
    if res.get('state') is not None: out['state'] = res['state']
    return out

@endpoint('/network/manifest', 'XRPL Validator Manifest', 'Manifest for a validator public key. Query: public_key. Use when verifying the manifest associated with a validator public key.', '6250', '0.005')
async def network_manifest(public_key: str = None):
    params = {}
    if public_key is not None: params['public_key'] = public_key
    res = await _xrpl_rpc('manifest', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'manifest'}
    out = {}
    if res.get('details') is not None: out['details'] = res['details']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    if res.get('manifest') is not None: out['manifest'] = res['manifest']
    if res.get('requested') is not None: out['requested'] = res['requested']
    return out

@endpoint('/network/validators', 'XRPL Validators (Current)', 'Validator list sites + validation quorum from the reporting server. Use when reviewing validator or staking state before selecting a pool, validator, or checkpoint for a detailed lookup.', '12500', '0.01')
async def network_validators():
    sites = await _xrpl_rpc("validator_list_sites", {})
    state = await _xrpl_rpc("server_state", {})
    st = state.get("state", {}) if isinstance(state, dict) else {}
    return {"validator_list_sites": (sites.get("validator_list_sites", []) if isinstance(sites, dict) else []),
            "validation_quorum": st.get("validation_quorum"),
            "validated_ledger": st.get("validated_ledger")}

@endpoint('/network/validator-sites', 'XRPL Validator List Sites', 'Configured UNL publisher sites and list freshness. Use when reviewing validator or staking state before selecting a pool, validator, or checkpoint for a detailed lookup.', '6250', '0.005')
async def network_validator_sites():
    params = {}
    res = await _xrpl_rpc('validator_list_sites', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'validator_list_sites'}
    out = {}
    _v = res.get('validator_list_sites')
    if isinstance(_v, list): out['validator_list_sites'] = _v[:10]; out['validator_list_sites_count'] = len(_v)
    elif _v is not None: out['validator_list_sites'] = _v
    return out

@endpoint('/network/ledger-closed', 'XRPL Last Closed Ledger', 'Index and hash of the last closed ledger. Use when anchoring a workflow to the chain’s current block or ledger state.', '5000', '0.005')
async def network_ledger_closed():
    params = {}
    res = await _xrpl_rpc('ledger_closed', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_closed'}
    out = {}
    if res.get('ledger_hash') is not None: out['ledger_hash'] = res['ledger_hash']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/network/ping', 'XRPL Node Ping', 'Liveness ping of the reporting XRPL node. Use when checking whether the reporting XRPL node is responding.', '5000', '0.005')
async def network_ping():
    params = {}
    res = await _xrpl_rpc('ping', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ping'}
    out = {}
    if res.get('role') is not None: out['role'] = res['role']
    if res.get('status') is not None: out['status'] = res['status']
    return out

@endpoint('/network/random', 'XRPL Random', 'Random 256-bit hex string from the XRPL node (random RPC). Use when you need a fresh random-looking value for non-security purposes — test fixtures, sample data, or a correlation ID — and not as a key, seed, or anything that needs guaranteed unpredictability.', '5000', '0.005')
async def network_random():
    params = {}
    res = await _xrpl_rpc('random', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'random'}
    out = {}
    if res.get('random') is not None: out['random'] = res['random']
    return out

@endpoint('/network/features', 'XRPL Amendments / Features', 'Amendment feature list with enabled/vetoed status. Query: feature (optional). Use when checking which XRPL amendments are enabled or vetoed before relying on a protocol feature.', '12500', '0.01')
async def network_features(feature: str = None):
    params = {}
    if feature is not None: params['feature'] = feature
    res = await _xrpl_rpc('feature', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'feature'}
    out = {}
    if res.get('features') is not None: out['features'] = res['features']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/network/definitions', 'XRPL Server Definitions', 'Type/field/ledger-entry definitions hash from the node. Use when decoding XRPL transaction or ledger data and the node’s type and field definitions are needed.', '6250', '0.005')
async def network_definitions():
    params = {}
    res = await _xrpl_rpc('server_definitions', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'server_definitions'}
    out = {}
    if res.get('FIELDS') is not None: out['FIELDS'] = res['FIELDS']
    if res.get('LEDGER_ENTRY_TYPES') is not None: out['LEDGER_ENTRY_TYPES'] = res['LEDGER_ENTRY_TYPES']
    if res.get('TRANSACTION_RESULTS') is not None: out['TRANSACTION_RESULTS'] = res['TRANSACTION_RESULTS']
    if res.get('TRANSACTION_TYPES') is not None: out['TRANSACTION_TYPES'] = res['TRANSACTION_TYPES']
    if res.get('hash') is not None: out['hash'] = res['hash']
    return out

@endpoint('/network/build-version', 'XRPL Build Version', 'rippled build version of the reporting node. Use when identifying the rippled build behind a network read for compatibility or debugging.', '5000', '0.005')
async def network_build_version():
    params = {}
    res = await _xrpl_rpc('server_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'server_info'}
    out = {}
    if res.get('info') is not None: out['info'] = res['info']
    return out

@endpoint('/network/validated-ledger', 'XRPL Validated Ledger Summary', 'Validated ledger summary: sequence, reserve, base fee, age. Use when checking an address or identifier’s format before using it in a lookup or workflow.', '5000', '0.005')
async def network_validated_ledger():
    params = {}
    res = await _xrpl_rpc('server_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'server_info'}
    out = {}
    if res.get('info') is not None: out['info'] = res['info']
    return out

@endpoint('/network/time', 'XRPL Ledger Time', 'Latest validated ledger close time (network time reference). Use when anchoring an XRPL workflow to the latest validated ledger’s close time.', '5000', '0.005')
async def network_time():
    params = {}
    params['ledger_index'] = 'validated'
    res = await _xrpl_rpc('ledger', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger'}
    out = {}
    if res.get('ledger') is not None: out['ledger'] = res['ledger']
    return out

@endpoint('/account/currencies', 'Account Currencies', 'Currencies an account can send and receive. Query: address. Use when checking which currencies an account can send or receive before summarising its capabilities.', '6250', '0.005')
async def account_currencies(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    res = await _xrpl_rpc('account_currencies', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_currencies'}
    out = {}
    if res.get('receive_currencies') is not None: out['receive_currencies'] = res['receive_currencies']
    if res.get('send_currencies') is not None: out['send_currencies'] = res['send_currencies']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/channels', 'Account Payment Channels', 'Payment channels owned by an account. Query: address, limit. Use when inventorying an account’s payment channels before inspecting an individual channel.', '12500', '0.01')
async def account_channels(address: str = None, limit: int = 100):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('account_channels', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_channels'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('channels')
    if isinstance(_v, list): out['channels'] = _v[:25]; out['channels_count'] = len(_v)
    elif _v is not None: out['channels'] = _v
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/offers', 'Account Offers', 'Open DEX offers placed by an account. Query: address, limit. Use when reviewing an account’s open DEX offers before inspecting an individual offer.', '12500', '0.01')
async def account_offers(address: str = None, limit: int = 100):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('account_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_offers'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/lines', 'Account Trust Lines', 'Trust lines of an account. Query: address, limit. Use when reviewing an account’s trust lines before analysing its issued-currency balances or limits.', '12500', '0.01')
async def account_lines(address: str = None, limit: int = 100):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('account_lines', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_lines'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('lines')
    if isinstance(_v, list): out['lines'] = _v[:25]; out['lines_count'] = len(_v)
    elif _v is not None: out['lines'] = _v
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/lines-large', 'Account Trust Lines (Large Page)', 'Up to 400 trust lines of an account. Query: address. Use when an account may hold many trust lines and up to 400 need to be reviewed in one call.', '12500', '0.01')
async def account_lines_large(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    params['limit'] = 400
    res = await _xrpl_rpc('account_lines', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_lines'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('lines')
    if isinstance(_v, list): out['lines'] = _v[:50]; out['lines_count'] = len(_v)
    elif _v is not None: out['lines'] = _v
    return out

@endpoint('/account/lines-peer', 'Account Trust Lines to Peer', 'Trust lines between an account and one peer. Query: address, peer. Use when reviewing the trust lines between an account and one peer before analysing their shared currencies.', '6250', '0.005')
async def account_lines_peer(address: str = None, peer: str = None):
    params = {}
    if address is not None: params['account'] = address
    if peer is not None: params['peer'] = peer
    res = await _xrpl_rpc('account_lines', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_lines'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('lines')
    if isinstance(_v, list): out['lines'] = _v[:25]; out['lines_count'] = len(_v)
    elif _v is not None: out['lines'] = _v
    return out

@endpoint('/account/gateway-balances', 'Gateway Balances', 'Issued-currency obligations and hot-wallet balances for an issuer account. Query: address. Use when checking an issuer account’s issued-currency obligations and hot-wallet balances.', '12500', '0.01')
async def account_gateway_balances(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    res = await _xrpl_rpc('gateway_balances', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'gateway_balances'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    if res.get('obligations') is not None: out['obligations'] = res['obligations']
    if res.get('balances') is not None: out['balances'] = res['balances']
    if res.get('assets') is not None: out['assets'] = res['assets']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/info-queue', 'Account Info with Queue', 'Account info including queued transactions. Query: address. Use when checking an account’s queued transactions alongside its current state.', '12500', '0.01')
async def account_info_queue(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    params['queue'] = True
    res = await _xrpl_rpc('account_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_info'}
    out = {}
    if res.get('account_data') is not None: out['account_data'] = res['account_data']
    if res.get('queue_data') is not None: out['queue_data'] = res['queue_data']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/account/info-full', 'Account Info (Full)', 'Account info with signer lists included. Query: address. Use when checking an account’s signer configuration alongside its core account state.', '12500', '0.01')
async def account_info_full(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    params['signer_lists'] = True
    res = await _xrpl_rpc('account_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_info'}
    out = {}
    if res.get('account_data') is not None: out['account_data'] = res['account_data']
    if res.get('signer_lists') is not None: out['signer_lists'] = res['signer_lists']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/account/noripple-user', 'No-Ripple Check (User)', 'Trust-line rippling check for a user account and one currency. Query: address, currency, issuer. Use when checking whether trust-line rippling is permitted for a user account and currency before analysing a payment route.', '12500', '0.01')
async def account_noripple_user(address: str = None, currency: str = None, issuer: str = None):
    params = {}
    if address is not None: params['account'] = address
    if currency is not None: params['currency'] = currency
    if issuer is not None: params['issuer'] = issuer
    params['role'] = 'user'
    params['limit'] = 10
    res = await _xrpl_rpc('noripple_check', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'noripple_check'}
    out = {}
    if res.get('problems') is not None: out['problems'] = res['problems']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/account/noripple-gateway', 'No-Ripple Check (Gateway)', 'Trust-line rippling check for a gateway account and one currency. Query: address, currency, issuer. Use when checking whether trust-line rippling is permitted for a gateway account and currency before analysing a payment route.', '12500', '0.01')
async def account_noripple_gateway(address: str = None, currency: str = None, issuer: str = None):
    params = {}
    if address is not None: params['account'] = address
    if currency is not None: params['currency'] = currency
    if issuer is not None: params['issuer'] = issuer
    params['role'] = 'gateway'
    params['limit'] = 10
    res = await _xrpl_rpc('noripple_check', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'noripple_check'}
    out = {}
    if res.get('problems') is not None: out['problems'] = res['problems']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/account/deposit-authorized', 'Deposit Authorization Check', 'Whether a destination account authorizes a deposit from a source account. Query: source, destination. Use when checking whether a destination account authorizes a deposit from a source account before treating a payment as deliverable.', '6250', '0.005')
async def account_deposit_authorized(source: str = None, destination: str = None):
    params = {}
    if source is not None: params['source_account'] = source
    if destination is not None: params['destination_account'] = destination
    res = await _xrpl_rpc('deposit_authorized', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'deposit_authorized'}
    out = {}
    if res.get('deposit_authorized') is not None: out['deposit_authorized'] = res['deposit_authorized']
    if res.get('destination_account') is not None: out['destination_account'] = res['destination_account']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    if res.get('source_account') is not None: out['source_account'] = res['source_account']
    return out

@endpoint('/tx/hash', 'Transaction by Hash', 'Full transaction + metadata by hash (JSON). Query: hash. Use when tracing what a known transaction did after its hash or signature is available.', '12500', '0.01')
async def tx_hash(hash: str = None):
    params = {}
    if hash is not None: params['transaction'] = hash
    res = await _xrpl_rpc('tx', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'tx'}
    out = {}
    if res.get('Account') is not None: out['Account'] = res['Account']
    if res.get('Amount') is not None: out['Amount'] = res['Amount']
    if res.get('Destination') is not None: out['Destination'] = res['Destination']
    if res.get('Fee') is not None: out['Fee'] = res['Fee']
    if res.get('TransactionType') is not None: out['TransactionType'] = res['TransactionType']
    if res.get('date') is not None: out['date'] = res['date']
    if res.get('hash') is not None: out['hash'] = res['hash']
    if res.get('inLedger') is not None: out['inLedger'] = res['inLedger']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    if res.get('meta') is not None: out['meta'] = res['meta']
    if res.get('validated') is not None: out['validated'] = res['validated']
    return out

@endpoint('/tx/binary', 'Transaction by Hash (Binary)', 'Transaction + metadata in binary format by hash. Query: hash. Use when a transaction is needed in binary form with metadata for decoding or archival.', '12500', '0.01')
async def tx_binary(hash: str = None):
    params = {}
    if hash is not None: params['transaction'] = hash
    params['binary'] = True
    res = await _xrpl_rpc('tx', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'tx'}
    out = {}
    if res.get('hash') is not None: out['hash'] = res['hash']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    if res.get('meta') is not None: out['meta'] = res['meta']
    if res.get('tx') is not None: out['tx'] = res['tx']
    if res.get('tx_blob') is not None: out['tx_blob'] = res['tx_blob']
    if res.get('validated') is not None: out['validated'] = res['validated']
    return out

@endpoint('/tx/entry', 'Transaction Entry in Ledger', 'One transaction as recorded in a specific ledger. Query: hash, ledger_index. Use when checking how a transaction was recorded in a specific ledger.', '12500', '0.01')
async def tx_entry(hash: str = None, ledger_index: int = None):
    params = {}
    if hash is not None: params['tx_hash'] = hash
    if ledger_index is not None: params['ledger_index'] = ledger_index
    res = await _xrpl_rpc('transaction_entry', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'transaction_entry'}
    out = {}
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    if res.get('metadata') is not None: out['metadata'] = res['metadata']
    if res.get('result') is not None: out['result'] = res['result']
    if res.get('tx_json') is not None: out['tx_json'] = res['tx_json']
    return out

@endpoint('/tx/min-ledger', 'Transaction Lookup (Min Ledger)', 'Transaction by hash with a minimum ledger bound. Query: hash, min_ledger. Use when retrieving a transaction while enforcing a minimum ledger bound for the search.', '12500', '0.01')
async def tx_min_ledger(hash: str = None, min_ledger: int = None):
    params = {}
    if hash is not None: params['transaction'] = hash
    if min_ledger is not None: params['min_ledger'] = min_ledger
    res = await _xrpl_rpc('tx', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'tx'}
    out = {}
    if res.get('Account') is not None: out['Account'] = res['Account']
    if res.get('Amount') is not None: out['Amount'] = res['Amount']
    if res.get('Destination') is not None: out['Destination'] = res['Destination']
    if res.get('TransactionType') is not None: out['TransactionType'] = res['TransactionType']
    if res.get('hash') is not None: out['hash'] = res['hash']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    if res.get('validated') is not None: out['validated'] = res['validated']
    return out

@endpoint('/tx/summary', 'Transaction Summary', 'Trimmed summary of a transaction by hash: type, parties, amount, fee, result. Query: hash. Use when tracing what a known transaction did after its hash or signature is available.', '6250', '0.005')
async def tx_summary(hash: str = None):
    params = {}
    if hash is not None: params['transaction'] = hash
    res = await _xrpl_rpc('tx', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'tx'}
    out = {}
    if res.get('Account') is not None: out['Account'] = res['Account']
    if res.get('Amount') is not None: out['Amount'] = res['Amount']
    if res.get('Destination') is not None: out['Destination'] = res['Destination']
    if res.get('Fee') is not None: out['Fee'] = res['Fee']
    if res.get('Flags') is not None: out['Flags'] = res['Flags']
    if res.get('TransactionType') is not None: out['TransactionType'] = res['TransactionType']
    if res.get('date') is not None: out['date'] = res['date']
    if res.get('hash') is not None: out['hash'] = res['hash']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    if res.get('validated') is not None: out['validated'] = res['validated']
    return out

@endpoint('/paths/xrp-rlusd', 'Path Find XRP-RLUSD', 'Ripple path-find alternatives for a payment (xrp-rlusd). Query: source, destination. Use when comparing payment-path alternatives for XRP RLUSD before choosing a route.', '12500', '0.01')
async def paths_xrp_rlusd(source: str = None, destination: str = None):
    params = {'source_account': '__SRC__', 'destination_account': '__DST__', 'destination_amount': {'currency': '524C555344000000000000000000000000000000', 'issuer': 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De', 'value': '10'}, 'source_currencies': [{'currency': 'XRP'}]}
    if source is not None: params['source_account'] = source
    if destination is not None: params['destination_account'] = destination
    res = await _xrpl_rpc('ripple_path_find', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ripple_path_find'}
    out = {}
    _v = res.get('alternatives')
    if isinstance(_v, list): out['alternatives'] = _v[:5]; out['alternatives_count'] = len(_v)
    elif _v is not None: out['alternatives'] = _v
    if res.get('destination_account') is not None: out['destination_account'] = res['destination_account']
    if res.get('source_account') is not None: out['source_account'] = res['source_account']
    return out

@endpoint('/paths/rlusd-xrp', 'Path Find RLUSD-XRP', 'Ripple path-find alternatives for a payment (rlusd-xrp). Query: source, destination. Use when comparing payment-path alternatives for RLUSD XRP before choosing a route.', '12500', '0.01')
async def paths_rlusd_xrp(source: str = None, destination: str = None):
    params = {'source_account': '__SRC__', 'destination_account': '__DST__', 'destination_amount': {'currency': 'XRP'}, 'source_currencies': [{'currency': '524C555344000000000000000000000000000000', 'issuer': 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De', 'value': '10'}]}
    if source is not None: params['source_account'] = source
    if destination is not None: params['destination_account'] = destination
    res = await _xrpl_rpc('ripple_path_find', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ripple_path_find'}
    out = {}
    _v = res.get('alternatives')
    if isinstance(_v, list): out['alternatives'] = _v[:5]; out['alternatives_count'] = len(_v)
    elif _v is not None: out['alternatives'] = _v
    if res.get('destination_account') is not None: out['destination_account'] = res['destination_account']
    if res.get('source_account') is not None: out['source_account'] = res['source_account']
    return out

@endpoint('/paths/xrp-solo', 'Path Find XRP-SOLO', 'Ripple path-find alternatives for a payment (xrp-solo). Query: source, destination. Use when comparing payment-path alternatives for XRP SOLO before choosing a route.', '12500', '0.01')
async def paths_xrp_solo(source: str = None, destination: str = None):
    params = {'source_account': '__SRC__', 'destination_account': '__DST__', 'destination_amount': {'currency': 'SOLO', 'issuer': 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz', 'value': '10'}, 'source_currencies': [{'currency': 'XRP'}]}
    if source is not None: params['source_account'] = source
    if destination is not None: params['destination_account'] = destination
    res = await _xrpl_rpc('ripple_path_find', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ripple_path_find'}
    out = {}
    _v = res.get('alternatives')
    if isinstance(_v, list): out['alternatives'] = _v[:5]; out['alternatives_count'] = len(_v)
    elif _v is not None: out['alternatives'] = _v
    if res.get('destination_account') is not None: out['destination_account'] = res['destination_account']
    if res.get('source_account') is not None: out['source_account'] = res['source_account']
    return out

@endpoint('/paths/xrp-usd-bitstamp', 'Path Find XRP-USD-BITSTAMP', 'Ripple path-find alternatives for a payment (xrp-usd-bitstamp). Query: source, destination. Use when comparing payment-path alternatives for XRP USD BITSTAMP before choosing a route.', '12500', '0.01')
async def paths_xrp_usd_bitstamp(source: str = None, destination: str = None):
    params = {'source_account': '__SRC__', 'destination_account': '__DST__', 'destination_amount': {'currency': 'USD', 'issuer': 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B', 'value': '10'}, 'source_currencies': [{'currency': 'XRP'}]}
    if source is not None: params['source_account'] = source
    if destination is not None: params['destination_account'] = destination
    res = await _xrpl_rpc('ripple_path_find', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ripple_path_find'}
    out = {}
    _v = res.get('alternatives')
    if isinstance(_v, list): out['alternatives'] = _v[:5]; out['alternatives_count'] = len(_v)
    elif _v is not None: out['alternatives'] = _v
    if res.get('destination_account') is not None: out['destination_account'] = res['destination_account']
    if res.get('source_account') is not None: out['source_account'] = res['source_account']
    return out

@endpoint('/paths/generic', 'Path Find (Generic)', 'Ripple path-find for any source/destination/amount. Query: source, destination, currency, issuer, value. Use when comparing payment-path alternatives for a specified source, destination, and asset before choosing a route.', '12500', '0.01')
async def paths_generic(source: str = None, destination: str = None, currency: str = None, issuer: str = None, value: str = '10'):
    amt = {"currency": currency, "value": value}
    if issuer: amt["issuer"] = issuer
    if currency == "XRP": amt = {"currency": "XRP", "value": value}
    res = await _xrpl_rpc("ripple_path_find", {"source_account": source, "destination_account": destination, "destination_amount": amt})
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error")}
    alts = res.get("alternatives", [])
    return {"alternatives": alts[:5], "alternatives_count": len(alts), "destination_account": res.get("destination_account"), "source_account": res.get("source_account")}

@endpoint('/tokens-xrpl/rlusd', 'XRPL Token Info: RLUSD', 'Reference + live issuer data for RLUSD on XRPL: issuer, currency, obligations, AMM presence. Use when checking the reference and live issuer data for RLUSD — issuer, obligations, and AMM presence — before reviewing its market or trust lines.', '12500', '0.01')
async def tokens_xrpl_rlusd():
    info = {"asset": "RLUSD", "currency": "524C555344000000000000000000000000000000", "issuer": 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De', "network": NETWORK}
    if 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De':
        gb = await _xrpl_rpc("gateway_balances", {"account": 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De'})
        if isinstance(gb, dict) and not gb.get("error"):
            info["obligations"] = gb.get("obligations")
            info["balances"] = gb.get("balances")
        amm = await _xrpl_rpc("amm_info", {"asset": {"currency": "XRP"}, "asset2": {"currency": "524C555344000000000000000000000000000000", "issuer": 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De'}})
        info["amm_exists"] = bool(isinstance(amm, dict) and amm.get("amm"))
    return info

@endpoint('/tokens-xrpl/solo', 'XRPL Token Info: SOLO', 'Reference + live issuer data for SOLO on XRPL: issuer, currency, obligations, AMM presence. Use when checking the reference and live issuer data for SOLO — issuer, obligations, and AMM presence — before reviewing its market or trust lines.', '12500', '0.01')
async def tokens_xrpl_solo():
    info = {"asset": "SOLO", "currency": "SOLO", "issuer": 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz', "network": NETWORK}
    if 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz':
        gb = await _xrpl_rpc("gateway_balances", {"account": 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz'})
        if isinstance(gb, dict) and not gb.get("error"):
            info["obligations"] = gb.get("obligations")
            info["balances"] = gb.get("balances")
        amm = await _xrpl_rpc("amm_info", {"asset": {"currency": "XRP"}, "asset2": {"currency": "SOLO", "issuer": 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz'}})
        info["amm_exists"] = bool(isinstance(amm, dict) and amm.get("amm"))
    return info

@endpoint('/tokens-xrpl/usd-bitstamp', 'XRPL Token Info: USD (Bitstamp)', 'Reference + live issuer data for USD (Bitstamp) on XRPL: issuer, currency, obligations, AMM presence. Use when checking the reference and live issuer data for USD (Bitstamp) — issuer, obligations, and AMM presence — before reviewing its market or trust lines.', '12500', '0.01')
async def tokens_xrpl_usd_bitstamp():
    info = {"asset": "USD (Bitstamp)", "currency": "USD", "issuer": 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B', "network": NETWORK}
    if 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B':
        gb = await _xrpl_rpc("gateway_balances", {"account": 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'})
        if isinstance(gb, dict) and not gb.get("error"):
            info["obligations"] = gb.get("obligations")
            info["balances"] = gb.get("balances")
        amm = await _xrpl_rpc("amm_info", {"asset": {"currency": "XRP"}, "asset2": {"currency": "USD", "issuer": 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'}})
        info["amm_exists"] = bool(isinstance(amm, dict) and amm.get("amm"))
    return info

@endpoint('/tokens-xrpl/btc-bitstamp', 'XRPL Token Info: BTC (Bitstamp)', 'Reference + live issuer data for BTC (Bitstamp) on XRPL: issuer, currency, obligations, AMM presence. Use when checking the reference and live issuer data for BTC (Bitstamp) — issuer, obligations, and AMM presence — before reviewing its market or trust lines.', '12500', '0.01')
async def tokens_xrpl_btc_bitstamp():
    info = {"asset": "BTC (Bitstamp)", "currency": "BTC", "issuer": 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B', "network": NETWORK}
    if 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B':
        gb = await _xrpl_rpc("gateway_balances", {"account": 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'})
        if isinstance(gb, dict) and not gb.get("error"):
            info["obligations"] = gb.get("obligations")
            info["balances"] = gb.get("balances")
        amm = await _xrpl_rpc("amm_info", {"asset": {"currency": "XRP"}, "asset2": {"currency": "BTC", "issuer": 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'}})
        info["amm_exists"] = bool(isinstance(amm, dict) and amm.get("amm"))
    return info

@endpoint('/tokens-xrpl/eur-bitstamp', 'XRPL Token Info: EUR (Bitstamp)', 'Reference + live issuer data for EUR (Bitstamp) on XRPL: issuer, currency, obligations, AMM presence. Use when checking the reference and live issuer data for EUR (Bitstamp) — issuer, obligations, and AMM presence — before reviewing its market or trust lines.', '12500', '0.01')
async def tokens_xrpl_eur_bitstamp():
    info = {"asset": "EUR (Bitstamp)", "currency": "EUR", "issuer": 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B', "network": NETWORK}
    if 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B':
        gb = await _xrpl_rpc("gateway_balances", {"account": 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'})
        if isinstance(gb, dict) and not gb.get("error"):
            info["obligations"] = gb.get("obligations")
            info["balances"] = gb.get("balances")
        amm = await _xrpl_rpc("amm_info", {"asset": {"currency": "XRP"}, "asset2": {"currency": "EUR", "issuer": 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'}})
        info["amm_exists"] = bool(isinstance(amm, dict) and amm.get("amm"))
    return info

@endpoint('/tokens-xrpl/usd-gatehub', 'XRPL Token Info: USD (GateHub)', 'Reference + live issuer data for USD (GateHub) on XRPL: issuer, currency, obligations, AMM presence. Use when checking the reference and live issuer data for USD (GateHub) — issuer, obligations, and AMM presence — before reviewing its market or trust lines.', '12500', '0.01')
async def tokens_xrpl_usd_gatehub():
    info = {"asset": "USD (GateHub)", "currency": "USD", "issuer": 'rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq', "network": NETWORK}
    if 'rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq':
        gb = await _xrpl_rpc("gateway_balances", {"account": 'rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq'})
        if isinstance(gb, dict) and not gb.get("error"):
            info["obligations"] = gb.get("obligations")
            info["balances"] = gb.get("balances")
        amm = await _xrpl_rpc("amm_info", {"asset": {"currency": "XRP"}, "asset2": {"currency": "USD", "issuer": 'rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq'}})
        info["amm_exists"] = bool(isinstance(amm, dict) and amm.get("amm"))
    return info

@endpoint('/tokens-xrpl/eur-gatehub', 'XRPL Token Info: EUR (GateHub)', 'Reference + live issuer data for EUR (GateHub) on XRPL: issuer, currency, obligations, AMM presence. Use when checking the reference and live issuer data for EUR (GateHub) — issuer, obligations, and AMM presence — before reviewing its market or trust lines.', '12500', '0.01')
async def tokens_xrpl_eur_gatehub():
    info = {"asset": "EUR (GateHub)", "currency": "EUR", "issuer": 'rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq', "network": NETWORK}
    if 'rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq':
        gb = await _xrpl_rpc("gateway_balances", {"account": 'rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq'})
        if isinstance(gb, dict) and not gb.get("error"):
            info["obligations"] = gb.get("obligations")
            info["balances"] = gb.get("balances")
        amm = await _xrpl_rpc("amm_info", {"asset": {"currency": "XRP"}, "asset2": {"currency": "EUR", "issuer": 'rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq'}})
        info["amm_exists"] = bool(isinstance(amm, dict) and amm.get("amm"))
    return info

@endpoint('/tokens-xrpl/xrp', 'XRPL Token Info: XRP (Native)', 'Reference + live issuer data for XRP (Native) on XRPL: issuer, currency, obligations, AMM presence. Use when checking the reference and live issuer data for XRP — issuer, obligations, and AMM presence — before reviewing its market or trust lines.', '12500', '0.01')
async def tokens_xrpl_xrp():
    info = {"asset": "XRP (Native)", "currency": "XRP", "issuer": None, "network": NETWORK}
    if None:
        gb = await _xrpl_rpc("gateway_balances", {"account": None})
        if isinstance(gb, dict) and not gb.get("error"):
            info["obligations"] = gb.get("obligations")
            info["balances"] = gb.get("balances")
        amm = await _xrpl_rpc("amm_info", {"asset": {"currency": "XRP"}, "asset2": {"currency": "XRP", "issuer": None}})
        info["amm_exists"] = bool(isinstance(amm, dict) and amm.get("amm"))
    return info

@endpoint('/ledger/current', 'Current Ledger', 'The current (in-progress) ledger header. Use when anchoring a workflow to the chain’s current block or ledger state.', '6250', '0.005')
async def ledger_current():
    params = {}
    params['ledger_index'] = 'current'
    res = await _xrpl_rpc('ledger', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger'}
    out = {}
    if res.get('ledger') is not None: out['ledger'] = res['ledger']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    if res.get('ledger_hash') is not None: out['ledger_hash'] = res['ledger_hash']
    return out
