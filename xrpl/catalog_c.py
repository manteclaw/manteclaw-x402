from xrpl_lib import endpoint, _xrpl_rpc, _get_json, _safe_err  # noqa: F401


@endpoint('/ledger/by-index', 'Ledger by Index', 'Ledger header by sequence number. Query: index. Use when retrieving a block or ledger already identified by its number or slot.', '6250', '0.005')
async def ledger_by_index(index: int = None):
    params = {}
    if index is not None: params['ledger_index'] = index
    res = await _xrpl_rpc('ledger', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger'}
    out = {}
    if res.get('ledger') is not None: out['ledger'] = res['ledger']
    if res.get('ledger_hash') is not None: out['ledger_hash'] = res['ledger_hash']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger/by-hash', 'Ledger by Hash', 'Ledger header by hash. Query: hash. Use when retrieving a block or ledger already identified by its hash.', '6250', '0.005')
async def ledger_by_hash(hash: str = None):
    params = {}
    if hash is not None: params['ledger_hash'] = hash
    res = await _xrpl_rpc('ledger', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger'}
    out = {}
    if res.get('ledger') is not None: out['ledger'] = res['ledger']
    if res.get('ledger_hash') is not None: out['ledger_hash'] = res['ledger_hash']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger/with-txs', 'Ledger with Transactions', 'Ledger header including its transaction list (trimmed). Query: index (optional). Use when inspecting the transactions included in a specific block or ledger.', '12500', '0.01')
async def ledger_with_txs(index: int = None):
    params = {}
    if index is not None: params['ledger_index'] = index
    params['transactions'] = True
    params['expand'] = False
    res = await _xrpl_rpc('ledger', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger'}
    out = {}
    if res.get('ledger') is not None: out['ledger'] = res['ledger']
    if res.get('ledger_hash') is not None: out['ledger_hash'] = res['ledger_hash']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger/data', 'Ledger Data (First Page)', 'First page of ledger state data. Query: limit. Use when sampling raw ledger state data rather than requesting one known entry.', '12500', '0.01')
async def ledger_data(limit: int = 50):
    params = {}
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('ledger_data', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_data'}
    out = {}
    _v = res.get('state')
    if isinstance(_v, list): out['state'] = _v[:10]; out['state_count'] = len(_v)
    elif _v is not None: out['state'] = _v
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    if res.get('ledger_hash') is not None: out['ledger_hash'] = res['ledger_hash']
    return out

@endpoint('/ledger/data-state', 'Ledger Data: State Entries', 'Ledger state data filtered to state entries. Query: limit. Use when sampling ledger state entries from the first page of ledger data.', '12500', '0.01')
async def ledger_data_state(limit: int = 50):
    params = {}
    if limit is not None: params['limit'] = limit
    params['type'] = 'state'
    res = await _xrpl_rpc('ledger_data', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_data'}
    out = {}
    _v = res.get('state')
    if isinstance(_v, list): out['state'] = _v[:10]; out['state_count'] = len(_v)
    elif _v is not None: out['state'] = _v
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger/data-check', 'Ledger Data: Checks', 'Ledger state data filtered to checks. Query: limit. Use when sampling check entries from ledger state data.', '12500', '0.01')
async def ledger_data_check(limit: int = 50):
    params = {}
    if limit is not None: params['limit'] = limit
    params['type'] = 'check'
    res = await _xrpl_rpc('ledger_data', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_data'}
    out = {}
    _v = res.get('state')
    if isinstance(_v, list): out['state'] = _v[:10]; out['state_count'] = len(_v)
    elif _v is not None: out['state'] = _v
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger/data-escrow', 'Ledger Data: Escrows', 'Ledger state data filtered to escrows. Query: limit. Use when sampling escrow entries from ledger state data.', '12500', '0.01')
async def ledger_data_escrow(limit: int = 50):
    params = {}
    if limit is not None: params['limit'] = limit
    params['type'] = 'escrow'
    res = await _xrpl_rpc('ledger_data', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_data'}
    out = {}
    _v = res.get('state')
    if isinstance(_v, list): out['state'] = _v[:10]; out['state_count'] = len(_v)
    elif _v is not None: out['state'] = _v
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger/data-amm', 'Ledger Data: AMM Entries', 'Ledger state data filtered to amm entries. Query: limit. Use when sampling AMM entries from ledger state data.', '12500', '0.01')
async def ledger_data_amm(limit: int = 50):
    params = {}
    if limit is not None: params['limit'] = limit
    params['type'] = 'amm'
    res = await _xrpl_rpc('ledger_data', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_data'}
    out = {}
    _v = res.get('state')
    if isinstance(_v, list): out['state'] = _v[:10]; out['state_count'] = len(_v)
    elif _v is not None: out['state'] = _v
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/lines-rlusd', 'Account Trust Line: RLUSD', "An account's trust line(s) for RLUSD. Query: address. Use when reviewing an account’s trust line for RLUSD before analysing its balance or limit for that currency.", '6250', '0.005')
async def account_lines_rlusd(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    params['peer'] = 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De'
    res = await _xrpl_rpc('account_lines', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_lines'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('lines')
    if isinstance(_v, list): out['lines'] = _v[:25]; out['lines_count'] = len(_v)
    elif _v is not None: out['lines'] = _v
    return out

@endpoint('/account/lines-solo', 'Account Trust Line: SOLO', "An account's trust line(s) for SOLO. Query: address. Use when reviewing an account’s trust line for SOLO before analysing its balance or limit for that currency.", '6250', '0.005')
async def account_lines_solo(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    params['peer'] = 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz'
    res = await _xrpl_rpc('account_lines', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_lines'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('lines')
    if isinstance(_v, list): out['lines'] = _v[:25]; out['lines_count'] = len(_v)
    elif _v is not None: out['lines'] = _v
    return out

@endpoint('/account/lines-usd-bitstamp', 'Account Trust Line: USD (Bitstamp)', "An account's trust line(s) for USD (Bitstamp). Query: address. Use when reviewing an account’s trust line for USD (Bitstamp) before analysing its balance or limit for that currency.", '6250', '0.005')
async def account_lines_usd_bitstamp(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    params['peer'] = 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'
    res = await _xrpl_rpc('account_lines', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_lines'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('lines')
    if isinstance(_v, list): out['lines'] = _v[:25]; out['lines_count'] = len(_v)
    elif _v is not None: out['lines'] = _v
    return out

@endpoint('/account/lines-btc-bitstamp', 'Account Trust Line: BTC (Bitstamp)', "An account's trust line(s) for BTC (Bitstamp). Query: address. Use when reviewing an account’s trust line for BTC (Bitstamp) before analysing its balance or limit for that currency.", '6250', '0.005')
async def account_lines_btc_bitstamp(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    params['peer'] = 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'
    res = await _xrpl_rpc('account_lines', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_lines'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('lines')
    if isinstance(_v, list): out['lines'] = _v[:25]; out['lines_count'] = len(_v)
    elif _v is not None: out['lines'] = _v
    return out

@endpoint('/scan/stats', 'XRPL Recent Ledgers (XRPLScan)', 'Recent validated ledgers from XRPLScan. Use when reviewing recent validated-ledger data from XRPLScan.', '12500', '0.01')
async def scan_stats():
    _url = 'https://api.xrpscan.com/api/v1/ledgers'
    _params = {}
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    return data

@endpoint('/scan/account', 'Account Overview (XRPLScan)', 'Account overview from XRPLScan: balance, stats, username. Query: address. Use when building a current account or address profile before analysing its holdings, state, or activity.', '10000', '0.01')
async def scan_account(address: str = None):
    _url = 'https://api.xrpscan.com/api/v1/account/{address}'
    _url = _url.replace('{address}', str(address))
    _params = {}
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    return data

@endpoint('/scan/account-txs', 'Account Transactions (XRPLScan)', 'Recent account transactions from XRPLScan. Query: address. Use when building a current account or address profile before analysing its holdings, state, or activity.', '12500', '0.01')
async def scan_account_txs(address: str = None):
    _url = 'https://api.xrpscan.com/api/v1/account/{address}/transactions'
    _url = _url.replace('{address}', str(address))
    _params = {}
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    return data

@endpoint('/scan/ledger', 'Ledger Detail (XRPLScan)', 'Ledger detail from XRPLScan. Query: index. Use when inspecting chain timing, blocks, or ledgers before selecting a narrower lookup.', '12500', '0.01')
async def scan_ledger(index: int = None):
    _url = 'https://api.xrpscan.com/api/v1/ledger/{index}'
    _url = _url.replace('{index}', str(index))
    _params = {}
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    return data

@endpoint('/scan/token', 'Token Detail (XRPLScan)', 'Token detail from XRPLScan by currency+issuer. Query: token (e.g. RLUSD.rMxCK...). Use when using XRPLScan’s token view instead of raw ledger calls.', '12500', '0.01')
async def scan_token(token: str = None):
    _url = 'https://api.xrpscan.com/api/v1/token/{token}'
    _url = _url.replace('{token}', str(token))
    _params = {}
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    return data

@endpoint('/scan/ledger-txs', 'Ledger Transactions (XRPLScan)', 'Transactions in one ledger from XRPLScan. Query: index. Use when inspecting chain timing, blocks, or ledgers before selecting a narrower lookup.', '12500', '0.01')
async def scan_ledger_txs(index: int = None):
    _url = 'https://api.xrpscan.com/api/v1/ledger/{index}/transactions'
    _url = _url.replace('{index}', str(index))
    _params = {}
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    return data

@endpoint('/scan/tokens', 'Token List (XRPLScan)', 'Tokens tracked by XRPLScan. Use when using XRPLScan’s token view instead of raw ledger calls.', '12500', '0.01')
async def scan_tokens():
    _url = 'https://api.xrpscan.com/api/v1/tokens'
    _params = {}
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    return data

@endpoint('/scan/health', 'XRPLScan Health', 'XRPLScan reachability check (ledgers feed). Use when checking whether XRPLScan is reachable before using its explorer data.', '5000', '0.005')
async def scan_health():
    data = await _get_json("https://api.xrpscan.com/api/v1/ledgers")
    ok = isinstance(data, (dict, list))
    return {"source": "api.xrpscan.com", "reachable": ok, "sample": (data[:1] if isinstance(data, list) else data)}

@endpoint('/util/currency-encode', 'Currency Code Encode', 'Encode a currency code to its 40-char hex form. Query: code. Use when preparing an XRPL currency code in its encoded hex form for another lookup or transaction field.', '6250', '0.005')
async def util_currency_encode(code: str = None):
    from x402_xrpl.xrpl_currency import resolve_currency_code
    try:
        return {"code": code, "hex": resolve_currency_code(code, allow_utf8_symbol=True)}
    except Exception as e:
        return {"error": _safe_err(e)}

@endpoint('/util/currency-decode', 'Currency Code Decode', 'Decode a 40-char hex currency code to its display symbol. Query: hex. Use when converting an encoded XRPL currency value back to its display symbol for reporting.', '6250', '0.005')
async def util_currency_decode(hex: str = None):
    from x402_xrpl.xrpl_currency import display_currency_code
    try:
        return {"hex": hex, "code": display_currency_code(hex)}
    except Exception as e:
        return {"error": _safe_err(e)}

@endpoint('/util/address-validate', 'Address Validate', 'Validate an XRPL classic address (and X-address if given). Query: address. Use when checking an address or identifier’s format before using it in a lookup or workflow.', '6250', '0.005')
async def util_address_validate(address: str = None):
    from xrpl.core import addresscodec
    out = {"address": address, "is_classic": addresscodec.is_valid_classic_address(address), "is_x": addresscodec.is_valid_xaddress(address)}
    if out["is_x"]:
        classic, tag, _ = addresscodec.xaddress_to_classic_address(address)
        out["classic"] = classic; out["destination_tag"] = tag
    return out

@endpoint('/util/drops-convert', 'Drops <-> XRP Convert', 'Convert between drops and XRP. Query: drops or xrp. Use when an XRPL amount is in drops or XRP and a workflow needs the same amount in the other unit.', '6250', '0.005')
async def util_drops_convert(drops: str = None, xrp: str = None):
    if drops is not None:
        return {"drops": drops, "xrp": int(drops) / 1_000_000}
    if xrp is not None:
        return {"xrp": xrp, "drops": str(int(float(xrp) * 1_000_000))}
    return {"error": "pass drops or xrp"}

@endpoint('/util/ripple-time', 'Ripple Epoch Convert', 'Convert between Ripple epoch seconds and ISO time. Query: ripple_time or iso. Use when a value is in ripple epoch seconds and a workflow needs it expressed in iSO time.', '6250', '0.005')
async def util_ripple_time(ripple_time: int = None, iso: str = None):
    import datetime
    EPOCH = 946684800
    if ripple_time is not None:
        dt = datetime.datetime.fromtimestamp(EPOCH + ripple_time, datetime.timezone.utc)
        return {"ripple_time": ripple_time, "iso": dt.isoformat()}
    if iso:
        dt = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return {"iso": iso, "ripple_time": int(dt.timestamp()) - EPOCH}
    return {"error": "pass ripple_time or iso"}

@endpoint('/util/ledger-time-now', 'XRPL Time Now', 'Current validated ledger index + close time from the network. Use when anchoring an XRPL workflow to the latest validated ledger’s close time.', '6250', '0.005')
async def util_ledger_time_now():
    res = await _xrpl_rpc("ledger", {"ledger_index": "validated"})
    led = res.get("ledger", {}) if isinstance(res, dict) else {}
    return {"ledger_index": led.get("ledger_index"), "close_time_iso": led.get("close_time_iso"), "close_time_human": led.get("close_time_human")}

@endpoint('/issuers/rlusd-issuer', 'Issuer Account: RLUSD Issuer', 'Account info for the RLUSD Issuer account. Use when inspecting the RLUSD issuer account before reviewing its obligations or balances.', '6250', '0.005')
async def issuers_rlusd_issuer():
    params = {'account': 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De'}
    res = await _xrpl_rpc('account_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_info'}
    out = {}
    if res.get('account_data') is not None: out['account_data'] = res['account_data']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/issuers/rlusd-issuer-balances', 'Issuer Balances: RLUSD Issuer', 'Gateway balances (obligations + hot wallets) for the RLUSD Issuer. Use when checking the RLUSD issuer’s gateway balances — obligations and hot wallets — before summarising its issued asset.', '12500', '0.01')
async def issuers_rlusd_issuer_balances():
    params = {'account': 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De'}
    res = await _xrpl_rpc('gateway_balances', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'gateway_balances'}
    out = {}
    if res.get('obligations') is not None: out['obligations'] = res['obligations']
    if res.get('balances') is not None: out['balances'] = res['balances']
    if res.get('assets') is not None: out['assets'] = res['assets']
    return out

@endpoint('/issuers/solo-issuer', 'Issuer Account: Sologenic Issuer', 'Account info for the Sologenic Issuer account. Use when inspecting the Sologenic issuer account before reviewing its obligations or balances.', '6250', '0.005')
async def issuers_solo_issuer():
    params = {'account': 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz'}
    res = await _xrpl_rpc('account_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_info'}
    out = {}
    if res.get('account_data') is not None: out['account_data'] = res['account_data']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/issuers/solo-issuer-balances', 'Issuer Balances: Sologenic Issuer', 'Gateway balances (obligations + hot wallets) for the Sologenic Issuer. Use when checking the Sologenic issuer’s gateway balances — obligations and hot wallets — before summarising its issued asset.', '12500', '0.01')
async def issuers_solo_issuer_balances():
    params = {'account': 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz'}
    res = await _xrpl_rpc('gateway_balances', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'gateway_balances'}
    out = {}
    if res.get('obligations') is not None: out['obligations'] = res['obligations']
    if res.get('balances') is not None: out['balances'] = res['balances']
    if res.get('assets') is not None: out['assets'] = res['assets']
    return out

@endpoint('/issuers/bitstamp-issuer', 'Issuer Account: Bitstamp Issuer', 'Account info for the Bitstamp Issuer account. Use when inspecting the Bitstamp issuer account before reviewing its obligations or balances.', '6250', '0.005')
async def issuers_bitstamp_issuer():
    params = {'account': 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'}
    res = await _xrpl_rpc('account_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_info'}
    out = {}
    if res.get('account_data') is not None: out['account_data'] = res['account_data']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/issuers/bitstamp-issuer-balances', 'Issuer Balances: Bitstamp Issuer', 'Gateway balances (obligations + hot wallets) for the Bitstamp Issuer. Use when checking the Bitstamp issuer’s gateway balances — obligations and hot wallets — before summarising its issued asset.', '12500', '0.01')
async def issuers_bitstamp_issuer_balances():
    params = {'account': 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'}
    res = await _xrpl_rpc('gateway_balances', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'gateway_balances'}
    out = {}
    if res.get('obligations') is not None: out['obligations'] = res['obligations']
    if res.get('balances') is not None: out['balances'] = res['balances']
    if res.get('assets') is not None: out['assets'] = res['assets']
    return out

@endpoint('/issuers/gatehub-issuer', 'Issuer Account: GateHub Issuer', 'Account info for the GateHub Issuer account. Use when inspecting the GateHub issuer account before reviewing its obligations or balances.', '6250', '0.005')
async def issuers_gatehub_issuer():
    params = {'account': 'rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq'}
    res = await _xrpl_rpc('account_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_info'}
    out = {}
    if res.get('account_data') is not None: out['account_data'] = res['account_data']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/issuers/gatehub-issuer-balances', 'Issuer Balances: GateHub Issuer', 'Gateway balances (obligations + hot wallets) for the GateHub Issuer. Use when checking the GateHub issuer’s gateway balances — obligations and hot wallets — before summarising its issued asset.', '12500', '0.01')
async def issuers_gatehub_issuer_balances():
    params = {'account': 'rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq'}
    res = await _xrpl_rpc('gateway_balances', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'gateway_balances'}
    out = {}
    if res.get('obligations') is not None: out['obligations'] = res['obligations']
    if res.get('balances') is not None: out['balances'] = res['balances']
    if res.get('assets') is not None: out['assets'] = res['assets']
    return out

@endpoint('/market/xrp-markets', 'XRP Markets', 'Exchanges and markets where XRP trades (CoinGecko). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '10000', '0.01')
async def market_xrp_markets():
    _url = 'https://api.coingecko.com/api/v3/coins/markets'
    _params = {}
    _params['ids'] = 'ripple'
    _params['vs_currency'] = 'usd'
    _params['per_page'] = '25'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    return data

@endpoint('/market/global', 'Global Crypto Market', 'Global crypto market totals: market cap, volume, dominance (CoinGecko). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '6250', '0.005')
async def market_global():
    _url = 'https://api.coingecko.com/api/v3/global'
    _params = {}
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    if data.get('data') is not None: out['data'] = data['data']
    return out if out else data

@endpoint('/market/trending', 'Trending Coins', 'Trending coins on CoinGecko right now. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '6250', '0.005')
async def market_trending():
    _url = 'https://api.coingecko.com/api/v3/search/trending'
    _params = {}
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    _v = data.get('coins')
    if isinstance(_v, list): out['coins'] = _v[:15]; out['coins_count'] = len(_v)
    elif _v is not None: out['coins'] = _v
    return out if out else data

@endpoint('/market/xrp-tickers', 'XRP Tickers', 'XRP tickers across exchanges (first page, CoinGecko). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '12500', '0.01')
async def market_xrp_tickers():
    _url = 'https://api.coingecko.com/api/v3/coins/ripple/tickers'
    _params = {}
    _params['page'] = '1'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    _v = data.get('tickers')
    if isinstance(_v, list): out['tickers'] = _v[:25]; out['tickers_count'] = len(_v)
    elif _v is not None: out['tickers'] = _v
    if data.get('name') is not None: out['name'] = data['name']
    if data.get('symbol') is not None: out['symbol'] = data['symbol']
    return out if out else data

@endpoint('/dex/pair-xrpl', 'DEX Pair (XRPL Chain)', 'One XRPL pair on DexScreener by pair id. Query: pair_id. Use when inspecting DEX pair or pool data before relying on a price, liquidity figure, or trading-activity view.', '12500', '0.01')
async def dex_pair_xrpl(pair_id: str = None):
    _url = 'https://api.dexscreener.com/latest/dex/pairs/xrpl/{pair_id}'
    _url = _url.replace('{pair_id}', str(pair_id))
    _params = {}
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    _v = data.get('pairs')
    if isinstance(_v, list): out['pairs'] = _v[:1]; out['pairs_count'] = len(_v)
    elif _v is not None: out['pairs'] = _v
    return out if out else data

@endpoint('/dex/token-pairs-xrpl', 'Token Pairs on XRPL (DexScreener)', 'All DexScreener pairs for an XRPL token id (currency.issuer). Query: token. Use when inspecting DEX pair or pool data before relying on a price, liquidity figure, or trading-activity view.', '12500', '0.01')
async def dex_token_pairs_xrpl(token: str = None):
    _url = 'https://api.dexscreener.com/token-pairs/v1/xrpl/{token}'
    _url = _url.replace('{token}', str(token))
    _params = {}
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    return data

@endpoint('/account/balance', 'Account XRP Balance', 'XRP balance + reserve-locked breakdown for an account. Query: address. Use when verifying the amount held by a wallet before preparing a balance-dependent report or workflow.', '6250', '0.005')
async def account_balance(address: str = None):
    res = await _xrpl_rpc("account_info", {"account": address, "ledger_index": "validated"})
    if not isinstance(res, dict) or res.get("error"): return {"error": (res or {}).get("error", "lookup failed"), "address": address}
    ad = res.get("account_data", {})
    bal = int(ad.get("Balance", 0)); owners = int(ad.get("OwnerCount", 0))
    si = await _xrpl_rpc("server_info", {})
    vl = (si.get("info", {}) or {}).get("validated_ledger", {}) if isinstance(si, dict) else {}
    base = float(vl.get("reserve_base_xrp", 1)); inc = float(vl.get("reserve_increment_xrp", 0.2))
    locked = base + owners * inc
    return {"address": address, "balance_xrp": bal / 1_000_000, "reserve_locked_xrp": locked, "spendable_xrp": max(bal / 1_000_000 - locked, 0), "owner_count": owners}

@endpoint('/account/sequence', 'Account Sequence', 'Current sequence number of an account. Query: address. Use when checking an account’s current sequence before preparing or diagnosing a transaction.', '6250', '0.005')
async def account_sequence(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    res = await _xrpl_rpc('account_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_info'}
    out = {}
    if res.get('account_data') is not None: out['account_data'] = res['account_data']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/account/flags', 'Account Flags', 'Account flags (raw + named) for an account. Query: address. Use when checking an account’s flags before interpreting its permissions or behaviour.', '6250', '0.005')
async def account_flags(address: str = None):
    res = await _xrpl_rpc("account_info", {"account": address, "ledger_index": "validated"})
    if not isinstance(res, dict) or res.get("error"): return {"error": (res or {}).get("error", "lookup failed"), "address": address}
    ad = res.get("account_data", {})
    f = int(ad.get("Flags", 0))
    NAMES = {0x00010000: "lsfPasswordSpent", 0x00020000: "lsfRequireDestTag", 0x00040000: "lsfRequireAuth", 0x00080000: "lsfDisallowXRP", 0x00100000: "lsfDisableMaster", 0x00200000: "lsfNoFreeze", 0x00400000: "lsfGlobalFreeze", 0x00800000: "lsfDefaultRipple", 0x01000000: "lsfDepositAuth", 0x04000000: "lsfDisallowTrustLineClawback", 0x08000000: "lsfAllowTrustLineClawback"}
    return {"address": address, "flags_raw": f, "flags": [n for b, n in NAMES.items() if f & b], "domain": ad.get("Domain"), "regular_key": ad.get("RegularKey"), "tick_size": ad.get("TickSize"), "transfer_rate": ad.get("TransferRate")}

@endpoint('/network/io-latency', 'XRPL IO Latency + Load', 'Node IO latency, load factor and job types (server_info subset). Use when diagnosing node load or response latency before relying on time-sensitive reads.', '5000', '0.005')
async def network_io_latency():
    params = {}
    res = await _xrpl_rpc('server_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'server_info'}
    out = {}
    if res.get('info') is not None: out['info'] = res['info']
    return out

@endpoint('/network/complete-ledgers', 'XRPL Complete Ledgers', 'Ledger ranges the node holds complete copies of (server_state subset). Use when checking which ledger ranges the node can serve in full.', '5000', '0.005')
async def network_complete_ledgers():
    params = {}
    res = await _xrpl_rpc('server_state', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'server_state'}
    out = {}
    if res.get('state') is not None: out['state'] = res['state']
    return out

@endpoint('/book/xrp-rlusd-spread', 'XRP/RLUSD Best Bid-Ask', 'Best offers both directions for XRP/RLUSD with implied spread. Use when checking the bid–ask spread for XRP RLUSD before valuing a trade.', '12500', '0.01')
async def book_xrp_rlusd_spread():
    async def best(gets, pays):
        r = await _xrpl_rpc("book_offers", {"taker_gets": gets, "taker_pays": pays, "limit": 1})
        offs = r.get("offers", []) if isinstance(r, dict) else []
        return offs[0] if offs else None
    xrp = {"currency": "XRP"}
    rlusd = {"currency": "524C555344000000000000000000000000000000", "issuer": "rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De"}
    a = await best(xrp, rlusd); b = await best(rlusd, xrp)
    out = {"pair": "XRP/RLUSD", "sell_xrp_best": a, "buy_xrp_best": b}
    try:
        if a and b:
            pa = float(a["TakerGets"]["value"]) / (int(a["TakerPays"]) / 1_000_000)
            pb = (int(b["TakerGets"]) / 1_000_000) / float(b["TakerPays"]["value"])
            out["implied_sell_price_rlusd_per_xrp"] = pa; out["implied_buy_price_rlusd_per_xrp"] = pb
            out["spread_pct"] = round((pa - pb) / ((pa + pb) / 2) * 100, 4) if (pa + pb) else None
    except Exception:
        pass
    return out

@endpoint('/book/xrp-solo-spread', 'XRP/SOLO Best Bid-Ask', 'Best offers both directions for XRP/SOLO with implied spread. Use when checking the bid–ask spread for XRP SOLO before valuing a trade.', '12500', '0.01')
async def book_xrp_solo_spread():
    async def best(gets, pays):
        r = await _xrpl_rpc("book_offers", {"taker_gets": gets, "taker_pays": pays, "limit": 1})
        offs = r.get("offers", []) if isinstance(r, dict) else []
        return offs[0] if offs else None
    xrp = {"currency": "XRP"}
    solo = {"currency": "SOLO", "issuer": "rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz"}
    a = await best(xrp, solo); b = await best(solo, xrp)
    out = {"pair": "XRP/SOLO", "sell_xrp_best": a, "buy_xrp_best": b}
    try:
        if a and b:
            pa = float(a["TakerGets"]["value"]) / (int(a["TakerPays"]) / 1_000_000)
            pb = (int(b["TakerGets"]) / 1_000_000) / float(b["TakerPays"]["value"])
            out["implied_sell_price_solo_per_xrp"] = pa; out["implied_buy_price_solo_per_xrp"] = pb
            out["spread_pct"] = round((pa - pb) / ((pa + pb) / 2) * 100, 4) if (pa + pb) else None
    except Exception:
        pass
    return out

@endpoint('/xrpl/reserve-info', 'XRPL Reserve Info', 'Current base + owner reserve requirements on XRPL. Use when checking the current base and owner reserve requirements on XRPL before estimating how much XRP an account must hold.', '5000', '0.005')
async def xrpl_reserve_info():
    si = await _xrpl_rpc("server_info", {})
    vl = (si.get("info", {}) or {}).get("validated_ledger", {}) if isinstance(si, dict) else {}
    return {"reserve_base_xrp": vl.get("reserve_base_xrp"), "reserve_increment_xrp": vl.get("reserve_increment_xrp"), "ledger_index": vl.get("seq")}

@endpoint('/account/lines-count', 'Account Trust Line Count', 'Number of trust lines an account holds. Query: address. Use when counting how many trust lines an account holds before a fuller trust-line review.', '6250', '0.005')
async def account_lines_count(address: str = None):
    res = await _xrpl_rpc("account_lines", {"account": address, "limit": 400})
    if not isinstance(res, dict) or res.get("error"): return {"error": (res or {}).get("error", "lookup failed"), "address": address}
    lines = res.get("lines", [])
    nonzero = [l for l in lines if float(l.get("balance", 0)) != 0]
    return {"address": address, "lines": len(lines), "nonzero_lines": len(nonzero), "has_more": bool(res.get("marker"))}

@endpoint('/account/objects-count', 'Account Object Count', 'Count of ledger objects owned by an account, by type. Query: address. Use when inventorying count of ledger objects owned by an account before selecting one for a detailed lookup.', '6250', '0.005')
async def account_objects_count(address: str = None):
    res = await _xrpl_rpc("account_objects", {"account": address, "limit": 400})
    if not isinstance(res, dict) or res.get("error"): return {"error": (res or {}).get("error", "lookup failed"), "address": address}
    objs = res.get("objects", [])
    by = {}
    for o in objs: by[o.get("LedgerEntryType")] = by.get(o.get("LedgerEntryType"), 0) + 1
    return {"address": address, "objects": len(objs), "by_type": by, "has_more": bool(res.get("marker"))}

@endpoint('/nft/offer-count', 'NFT Offer Counts', 'Buy/sell offer counts for an NFToken. Query: nft_id. Use when gauging buying and selling activity around an asset or pool over the stated windows.', '6250', '0.005')
async def nft_offer_count(nft_id: str = None):
    b = await _xrpl_rpc("nft_buy_offers", {"nft_id": nft_id})
    s = await _xrpl_rpc("nft_sell_offers", {"nft_id": nft_id})
    return {"nft_id": nft_id,
            "buy_offers": len(b.get("offers", [])) if isinstance(b, dict) else None,
            "sell_offers": len(s.get("offers", [])) if isinstance(s, dict) else None}

@endpoint('/premium/account-deep-dive', 'Premium: Account Deep Dive', 'Composite: account info + trust lines + objects by type + recent txs + NFT count for one account. Query: address. Use when a complete account deep dive is needed in one response instead of assembling the component data from separate endpoints.', '312500', '0.25')
async def premium_account_deep_dive(address: str = None):
    info = await _xrpl_rpc("account_info", {"account": address, "ledger_index": "validated"})
    lines = await _xrpl_rpc("account_lines", {"account": address, "limit": 50})
    objs = await _xrpl_rpc("account_objects", {"account": address, "limit": 200})
    txs = await _xrpl_rpc("account_tx", {"account": address, "limit": 10})
    nfts = await _xrpl_rpc("account_nfts", {"account": address, "limit": 100})
    by = {}
    for o in (objs.get("objects", []) if isinstance(objs, dict) else []):
        by[o.get("LedgerEntryType")] = by.get(o.get("LedgerEntryType"), 0) + 1
    return {"address": address,
            "account_data": info.get("account_data") if isinstance(info, dict) else None,
            "trust_lines": (lines.get("lines", [])[:25] if isinstance(lines, dict) else []),
            "trust_line_count": len(lines.get("lines", [])) if isinstance(lines, dict) else None,
            "objects_by_type": by,
            "recent_transactions": (txs.get("transactions", []) if isinstance(txs, dict) else []),
            "nft_count_first_page": len(nfts.get("account_nfts", [])) if isinstance(nfts, dict) else None}

@endpoint('/premium/issuer-report', 'Premium: Issuer Report', 'Composite issuer report: account info + obligations + hot-wallet balances + trust-line sample. Query: address (issuer). Use when a complete issuer report is needed in one response instead of assembling the component data from separate endpoints.', '312500', '0.25')
async def premium_issuer_report(address: str = None):
    gb = await _xrpl_rpc("gateway_balances", {"account": address})
    info = await _xrpl_rpc("account_info", {"account": address, "ledger_index": "validated"})
    lines = await _xrpl_rpc("account_lines", {"account": address, "limit": 25})
    return {"issuer": address,
            "account_data": info.get("account_data") if isinstance(info, dict) else None,
            "obligations": gb.get("obligations") if isinstance(gb, dict) else None,
            "balances": gb.get("balances") if isinstance(gb, dict) else None,
            "assets": gb.get("assets") if isinstance(gb, dict) else None,
            "trust_lines_sample": (lines.get("lines", []) if isinstance(lines, dict) else [])}

@endpoint('/premium/token-report', 'Premium: Token Report', 'Composite token report: issuer obligations + order books both directions + AMM presence. Query: currency, issuer. Use when a complete token report is needed in one response instead of assembling the component data from separate endpoints.', '312500', '0.25')
async def premium_token_report(currency: str = None, issuer: str = None):
    tok = {"currency": currency, "issuer": issuer}; xrp = {"currency": "XRP"}
    gb = await _xrpl_rpc("gateway_balances", {"account": issuer})
    b1 = await _xrpl_rpc("book_offers", {"taker_gets": xrp, "taker_pays": tok, "limit": 10})
    b2 = await _xrpl_rpc("book_offers", {"taker_gets": tok, "taker_pays": xrp, "limit": 10})
    amm = await _xrpl_rpc("amm_info", {"asset": xrp, "asset2": tok})
    return {"token": tok, "obligations": gb.get("obligations") if isinstance(gb, dict) else None,
            "book_xrp_for_token": (b1.get("offers", []) if isinstance(b1, dict) else []),
            "book_token_for_xrp": (b2.get("offers", []) if isinstance(b2, dict) else []),
            "amm": amm.get("amm") if isinstance(amm, dict) else None}

@endpoint('/premium/amm-pool-report', 'Premium: AMM Pool Report', 'Composite AMM report: pool state + both order books for a pair. Query: currency, issuer (XRP is the other side). Use when a complete AMM pool report is needed in one response instead of assembling the component data from separate endpoints.', '312500', '0.25')
async def premium_amm_pool_report(currency: str = None, issuer: str = None):
    tok = {"currency": currency, "issuer": issuer}; xrp = {"currency": "XRP"}
    amm = await _xrpl_rpc("amm_info", {"asset": xrp, "asset2": tok})
    b1 = await _xrpl_rpc("book_offers", {"taker_gets": xrp, "taker_pays": tok, "limit": 10})
    b2 = await _xrpl_rpc("book_offers", {"taker_gets": tok, "taker_pays": xrp, "limit": 10})
    return {"pair": ["XRP", tok], "amm": amm.get("amm") if isinstance(amm, dict) else None,
            "book_xrp_for_token": (b1.get("offers", []) if isinstance(b1, dict) else []),
            "book_token_for_xrp": (b2.get("offers", []) if isinstance(b2, dict) else [])}

@endpoint('/premium/nft-report', 'Premium: NFT Report', 'Composite NFT report: buy offers + sell offers + recent history. Query: nft_id. Use when a complete NFT report is needed in one response instead of assembling the component data from separate endpoints.', '312500', '0.25')
async def premium_nft_report(nft_id: str = None):
    b = await _xrpl_rpc("nft_buy_offers", {"nft_id": nft_id})
    s = await _xrpl_rpc("nft_sell_offers", {"nft_id": nft_id})
    h = await _xrpl_rpc("nft_history", {"nft_id": nft_id, "limit": 25})
    return {"nft_id": nft_id,
            "buy_offers": b.get("offers", []) if isinstance(b, dict) else [],
            "sell_offers": s.get("offers", []) if isinstance(s, dict) else [],
            "history": (h.get("transactions", [])[:25] if isinstance(h, dict) else [])}

@endpoint('/premium/payment-trace', 'Premium: Payment Trace', 'Composite trace: full transaction + its ledger header + delivered amount analysis. Query: hash. Use when a complete payment trace report is needed in one response instead of assembling the component data from separate endpoints.', '312500', '0.25')
async def premium_payment_trace(hash: str = None):
    t = await _xrpl_rpc("tx", {"transaction": hash})
    out = {"hash": hash}
    if isinstance(t, dict) and not t.get("error"):
        out["transaction"] = {k: t.get(k) for k in ("Account", "Destination", "Amount", "Fee", "TransactionType", "date", "ledger_index", "validated")}
        meta = t.get("meta", {}) or {}
        out["result"] = meta.get("TransactionResult")
        out["delivered_amount"] = meta.get("delivered_amount")
        led = await _xrpl_rpc("ledger", {"ledger_index": t.get("ledger_index")})
        out["ledger"] = led.get("ledger") if isinstance(led, dict) else None
    else:
        out["error"] = (t or {}).get("error", "lookup failed")
    return out

@endpoint('/premium/ledger-report', 'Premium: Ledger Report', 'Composite ledger report: header + transaction type census + fee state. Query: index (optional). Use when a complete ledger report is needed in one response instead of assembling the component data from separate endpoints.', '312500', '0.25')
async def premium_ledger_report(index: int = None):
    params = {"transactions": True, "expand": True}
    params["ledger_index"] = index if index else "validated"
    res = await _xrpl_rpc("ledger", params)
    led = res.get("ledger", {}) if isinstance(res, dict) else {}
    txs = led.get("transactions", []) if isinstance(led, dict) else []
    census = {}
    total_fees = 0
    for tx in txs:
        if isinstance(tx, dict):
            census[tx.get("TransactionType")] = census.get(tx.get("TransactionType"), 0) + 1
            try: total_fees += int(tx.get("Fee", 0))
            except Exception: pass
    fee = await _xrpl_rpc("fee", {})
    return {"ledger_index": led.get("ledger_index"), "ledger_hash": led.get("ledger_hash"),
            "close_time_iso": led.get("close_time_iso"), "tx_count": len(txs),
            "tx_census": census, "total_fees_drops": total_fees,
            "fee_levels": fee.get("drops") if isinstance(fee, dict) else None}

@endpoint('/premium/trustline-report', 'Premium: Trustline Report', 'Composite trustline report: all lines (to 400) + currencies + no-ripple check on the largest line. Query: address. Use when a complete trustline report is needed in one response instead of assembling the component data from separate endpoints.', '312500', '0.25')
async def premium_trustline_report(address: str = None):
    lines = await _xrpl_rpc("account_lines", {"account": address, "limit": 400})
    curs = await _xrpl_rpc("account_currencies", {"account": address})
    ls = lines.get("lines", []) if isinstance(lines, dict) else []
    out = {"address": address, "lines": ls, "line_count": len(ls),
           "currencies": curs if isinstance(curs, dict) else None, "noripple": None}
    big = max(ls, key=lambda l: abs(float(l.get("balance", 0))), default=None)
    if big:
        nr = await _xrpl_rpc("noripple_check", {"account": address, "role": "user",
                             "currency": big.get("currency"), "issuer": big.get("account"), "limit": 10})
        out["noripple"] = nr.get("problems") if isinstance(nr, dict) else None
        out["noripple_currency"] = big.get("currency")
    return out

@endpoint('/premium/network-report', 'Premium: Network Report', 'Composite network report: server info + state + fees + validator count + closed ledger. Use when a complete network report is needed in one response instead of assembling the component data from separate endpoints.', '312500', '0.25')
async def premium_network_report():
    si = await _xrpl_rpc("server_info", {})
    ss = await _xrpl_rpc("server_state", {})
    fee = await _xrpl_rpc("fee", {})
    vals = await _xrpl_rpc("validator_list_sites", {})
    closed = await _xrpl_rpc("ledger_closed", {})
    return {"server_info": si.get("info") if isinstance(si, dict) else None,
            "server_state": ss.get("state") if isinstance(ss, dict) else None,
            "fees": fee.get("drops") if isinstance(fee, dict) else None,
            "validator_list_sites": len(vals.get("validator_list_sites", [])) if isinstance(vals, dict) else None,
            "last_closed": closed if isinstance(closed, dict) else None}

@endpoint('/premium/whale-scan', 'Premium: Whale Scan', 'Scan the latest validated ledger for XRP payments at or above a threshold. Query: min_xrp (default 10000). Use when a complete whale scan is needed in one response instead of assembling the component data from separate endpoints.', '312500', '0.25')
async def premium_whale_scan(min_xrp: float = 10000.0):
    res = await _xrpl_rpc("ledger", {"ledger_index": "validated", "transactions": True, "expand": True})
    led = res.get("ledger", {}) if isinstance(res, dict) else {}
    txs = led.get("transactions", []) if isinstance(led, dict) else []
    hits = []
    for tx in txs:
        if not isinstance(tx, dict) or tx.get("TransactionType") != "Payment": continue
        amt = tx.get("Amount")
        if isinstance(amt, str):
            x = int(amt) / 1_000_000
            if x >= min_xrp:
                hits.append({"hash": tx.get("hash"), "from": tx.get("Account"), "to": tx.get("Destination"), "xrp": x})
    return {"ledger_index": led.get("ledger_index"), "min_xrp": min_xrp, "payments_scanned": len(txs), "whale_payments": hits}
