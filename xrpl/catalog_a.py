from xrpl_lib import endpoint, _xrpl_rpc, _get_json  # noqa: F401


@endpoint('/ledger-entry/account-root', 'Ledger Entry: AccountRoot', 'AccountRoot ledger entry for an account. Query: address. Use when verifying the current ledger entry: accountroot record stored in the ledger before relying on its state or terms.', '6250', '0.005')
async def ledger_entry_account_root(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    params['type'] = 'account_root'
    res = await _xrpl_rpc('ledger_entry', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_entry'}
    out = {}
    if res.get('node') is not None: out['node'] = res['node']
    if res.get('index') is not None: out['index'] = res['index']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger-entry/offer', 'Ledger Entry: Offer', 'Offer ledger entry by account + sequence. Query: address, seq. Use when verifying the current ledger entry: offer record stored in the ledger before relying on its state or terms.', '6250', '0.005')
async def ledger_entry_offer(address: str = None, seq: int = None):
    params = {}
    if address is not None: params['account'] = address
    if seq is not None: params['seq'] = seq
    params['type'] = 'offer'
    res = await _xrpl_rpc('ledger_entry', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_entry'}
    out = {}
    if res.get('node') is not None: out['node'] = res['node']
    if res.get('index') is not None: out['index'] = res['index']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger-entry/escrow', 'Ledger Entry: Escrow', 'Escrow ledger entry by account + sequence. Query: address, seq. Use when verifying the current ledger entry: escrow record stored in the ledger before relying on its state or terms.', '6250', '0.005')
async def ledger_entry_escrow(address: str = None, seq: int = None):
    params = {}
    if address is not None: params['account'] = address
    if seq is not None: params['seq'] = seq
    params['type'] = 'escrow'
    res = await _xrpl_rpc('ledger_entry', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_entry'}
    out = {}
    if res.get('node') is not None: out['node'] = res['node']
    if res.get('index') is not None: out['index'] = res['index']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger-entry/payment-channel', 'Ledger Entry: Payment Channel', 'Payment channel entry by channel id. Query: channel_id. Use when verifying the current ledger entry: payment channel record stored in the ledger before relying on its state or terms.', '6250', '0.005')
async def ledger_entry_payment_channel(channel_id: str = None):
    params = {}
    if channel_id is not None: params['channel_id'] = channel_id
    params['type'] = 'payment_channel'
    res = await _xrpl_rpc('ledger_entry', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_entry'}
    out = {}
    if res.get('node') is not None: out['node'] = res['node']
    if res.get('index') is not None: out['index'] = res['index']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger-entry/check', 'Ledger Entry: Check', 'Check ledger entry by check id. Query: check_id. Use when verifying the current ledger entry: check record stored in the ledger before relying on its state or terms.', '6250', '0.005')
async def ledger_entry_check(check_id: str = None):
    params = {}
    if check_id is not None: params['check_id'] = check_id
    params['type'] = 'check'
    res = await _xrpl_rpc('ledger_entry', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_entry'}
    out = {}
    if res.get('node') is not None: out['node'] = res['node']
    if res.get('index') is not None: out['index'] = res['index']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger-entry/deposit-preauth', 'Ledger Entry: DepositPreauth', 'DepositPreauth entry. Query: address, authorized (account or credential). Use when verifying the current ledger entry: depositpreauth record stored in the ledger before relying on its state or terms.', '6250', '0.005')
async def ledger_entry_deposit_preauth(address: str = None, authorized: str = None):
    params = {}
    if address is not None: params['account'] = address
    if authorized is not None: params['authorized'] = authorized
    params['type'] = 'deposit_preauth'
    res = await _xrpl_rpc('ledger_entry', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_entry'}
    out = {}
    if res.get('node') is not None: out['node'] = res['node']
    if res.get('index') is not None: out['index'] = res['index']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger-entry/ticket', 'Ledger Entry: Ticket', 'Ticket entry by account + ticket sequence. Query: address, ticket_seq. Use when verifying the current ledger entry: ticket record stored in the ledger before relying on its state or terms.', '6250', '0.005')
async def ledger_entry_ticket(address: str = None, ticket_seq: int = None):
    params = {}
    if address is not None: params['account'] = address
    if ticket_seq is not None: params['ticket_seq'] = ticket_seq
    params['type'] = 'ticket'
    res = await _xrpl_rpc('ledger_entry', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_entry'}
    out = {}
    if res.get('node') is not None: out['node'] = res['node']
    if res.get('index') is not None: out['index'] = res['index']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger-entry/signer-list', 'Ledger Entry: SignerList', 'SignerList entry for an account. Query: address. Use when verifying the current ledger entry: signerlist record stored in the ledger before relying on its state or terms.', '6250', '0.005')
async def ledger_entry_signer_list(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    params['type'] = 'signer_list'
    res = await _xrpl_rpc('ledger_entry', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_entry'}
    out = {}
    if res.get('node') is not None: out['node'] = res['node']
    if res.get('index') is not None: out['index'] = res['index']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger-entry/directory', 'Ledger Entry: DirectoryNode', 'DirectoryNode entry by directory id/index. Query: index. Use when verifying the current ledger entry: directorynode record stored in the ledger before relying on its state or terms.', '6250', '0.005')
async def ledger_entry_directory(index: str = None):
    params = {}
    if index is not None: params['index'] = index
    params['type'] = 'directory'
    res = await _xrpl_rpc('ledger_entry', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_entry'}
    out = {}
    if res.get('node') is not None: out['node'] = res['node']
    if res.get('index') is not None: out['index'] = res['index']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger-entry/nft-page', 'Ledger Entry: NFTokenPage', 'NFTokenPage entry by page id. Query: nft_id (page id). Use when verifying the current ledger entry: nftokenpage record stored in the ledger before relying on its state or terms.', '6250', '0.005')
async def ledger_entry_nft_page(nft_id: str = None):
    params = {}
    if nft_id is not None: params['nft_id'] = nft_id
    params['type'] = 'nft_page'
    res = await _xrpl_rpc('ledger_entry', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_entry'}
    out = {}
    if res.get('node') is not None: out['node'] = res['node']
    if res.get('index') is not None: out['index'] = res['index']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger-entry/amm-entry', 'Ledger Entry: AMM', 'AMM ledger entry by AMM account id. Query: amm_account. Use when verifying the current ledger entry: amm record stored in the ledger before relying on its state or terms.', '6250', '0.005')
async def ledger_entry_amm_entry(amm_account: str = None):
    params = {}
    if amm_account is not None: params['amm_account'] = amm_account
    params['type'] = 'amm'
    res = await _xrpl_rpc('ledger_entry', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_entry'}
    out = {}
    if res.get('node') is not None: out['node'] = res['node']
    if res.get('index') is not None: out['index'] = res['index']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/ledger-entry/oracle', 'Ledger Entry: Price Oracle', 'Price oracle entry by account + document id. Query: address, doc_id. Use when verifying the current ledger entry: price oracle record stored in the ledger before relying on its state or terms.', '6250', '0.005')
async def ledger_entry_oracle(address: str = None, doc_id: int = None):
    params = {}
    if address is not None: params['account'] = address
    if doc_id is not None: params['oracle_document_id'] = doc_id
    params['type'] = 'oracle'
    res = await _xrpl_rpc('ledger_entry', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'ledger_entry'}
    out = {}
    if res.get('node') is not None: out['node'] = res['node']
    if res.get('index') is not None: out['index'] = res['index']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/objects-check', 'Account Objects: Checks', 'All checks owned by an account (account_objects, type-filtered). Query: address, limit. Use when inventorying checks owned by an account before selecting one for a detailed lookup.', '12500', '0.01')
async def account_objects_check(address: str = None, limit: int = 100):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    params['type'] = 'check'
    res = await _xrpl_rpc('account_objects', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_objects'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('objects')
    if isinstance(_v, list): out['objects'] = _v[:25]; out['objects_count'] = len(_v)
    elif _v is not None: out['objects'] = _v
    if res.get('limit') is not None: out['limit'] = res['limit']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/objects-escrow', 'Account Objects: Escrows', 'All escrows owned by an account (account_objects, type-filtered). Query: address, limit. Use when inventorying escrows owned by an account before selecting one for a detailed lookup.', '12500', '0.01')
async def account_objects_escrow(address: str = None, limit: int = 100):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    params['type'] = 'escrow'
    res = await _xrpl_rpc('account_objects', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_objects'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('objects')
    if isinstance(_v, list): out['objects'] = _v[:25]; out['objects_count'] = len(_v)
    elif _v is not None: out['objects'] = _v
    if res.get('limit') is not None: out['limit'] = res['limit']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/objects-offer', 'Account Objects: Offers', 'All offers owned by an account (account_objects, type-filtered). Query: address, limit. Use when inventorying offers owned by an account before selecting one for a detailed lookup.', '12500', '0.01')
async def account_objects_offer(address: str = None, limit: int = 100):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    params['type'] = 'offer'
    res = await _xrpl_rpc('account_objects', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_objects'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('objects')
    if isinstance(_v, list): out['objects'] = _v[:25]; out['objects_count'] = len(_v)
    elif _v is not None: out['objects'] = _v
    if res.get('limit') is not None: out['limit'] = res['limit']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/objects-payment-channel', 'Account Objects: Payment Channels', 'All payment channels owned by an account (account_objects, type-filtered). Query: address, limit. Use when inventorying payment channels owned by an account before selecting one for a detailed lookup.', '12500', '0.01')
async def account_objects_payment_channel(address: str = None, limit: int = 100):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    params['type'] = 'payment_channel'
    res = await _xrpl_rpc('account_objects', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_objects'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('objects')
    if isinstance(_v, list): out['objects'] = _v[:25]; out['objects_count'] = len(_v)
    elif _v is not None: out['objects'] = _v
    if res.get('limit') is not None: out['limit'] = res['limit']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/objects-state', 'Account Objects: Trust Lines / State', 'All trust lines / state owned by an account (account_objects, type-filtered). Query: address, limit. Use when inventorying trust lines / state owned by an account before selecting one for a detailed lookup.', '12500', '0.01')
async def account_objects_state(address: str = None, limit: int = 100):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    params['type'] = 'state'
    res = await _xrpl_rpc('account_objects', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_objects'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('objects')
    if isinstance(_v, list): out['objects'] = _v[:25]; out['objects_count'] = len(_v)
    elif _v is not None: out['objects'] = _v
    if res.get('limit') is not None: out['limit'] = res['limit']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/objects-ticket', 'Account Objects: Tickets', 'All tickets owned by an account (account_objects, type-filtered). Query: address, limit. Use when inventorying tickets owned by an account before selecting one for a detailed lookup.', '12500', '0.01')
async def account_objects_ticket(address: str = None, limit: int = 100):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    params['type'] = 'ticket'
    res = await _xrpl_rpc('account_objects', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_objects'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('objects')
    if isinstance(_v, list): out['objects'] = _v[:25]; out['objects_count'] = len(_v)
    elif _v is not None: out['objects'] = _v
    if res.get('limit') is not None: out['limit'] = res['limit']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/objects-deposit-preauth', 'Account Objects: Deposit Preauths', 'All deposit preauths owned by an account (account_objects, type-filtered). Query: address, limit. Use when inventorying deposit preauths owned by an account before selecting one for a detailed lookup.', '12500', '0.01')
async def account_objects_deposit_preauth(address: str = None, limit: int = 100):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    params['type'] = 'deposit_preauth'
    res = await _xrpl_rpc('account_objects', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_objects'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('objects')
    if isinstance(_v, list): out['objects'] = _v[:25]; out['objects_count'] = len(_v)
    elif _v is not None: out['objects'] = _v
    if res.get('limit') is not None: out['limit'] = res['limit']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/objects-signer-list', 'Account Objects: Signer Lists', 'All signer lists owned by an account (account_objects, type-filtered). Query: address, limit. Use when inventorying signer lists owned by an account before selecting one for a detailed lookup.', '12500', '0.01')
async def account_objects_signer_list(address: str = None, limit: int = 100):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    params['type'] = 'signer_list'
    res = await _xrpl_rpc('account_objects', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_objects'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('objects')
    if isinstance(_v, list): out['objects'] = _v[:25]; out['objects_count'] = len(_v)
    elif _v is not None: out['objects'] = _v
    if res.get('limit') is not None: out['limit'] = res['limit']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/objects-nft-page', 'Account Objects: NFT Pages', 'All nft pages owned by an account (account_objects, type-filtered). Query: address, limit. Use when inventorying nft pages owned by an account before selecting one for a detailed lookup.', '12500', '0.01')
async def account_objects_nft_page(address: str = None, limit: int = 100):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    params['type'] = 'nft_page'
    res = await _xrpl_rpc('account_objects', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_objects'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('objects')
    if isinstance(_v, list): out['objects'] = _v[:25]; out['objects_count'] = len(_v)
    elif _v is not None: out['objects'] = _v
    if res.get('limit') is not None: out['limit'] = res['limit']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/objects', 'Account Objects: All', 'All ledger objects owned by an account, unfiltered. Query: address, limit. Use when inventorying ledger objects owned by an account before selecting one for a detailed lookup.', '12500', '0.01')
async def account_objects(address: str = None, limit: int = 100):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('account_objects', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_objects'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('objects')
    if isinstance(_v, list): out['objects'] = _v[:25]; out['objects_count'] = len(_v)
    elif _v is not None: out['objects'] = _v
    if res.get('limit') is not None: out['limit'] = res['limit']
    if res.get('ledger_index') is not None: out['ledger_index'] = res['ledger_index']
    return out

@endpoint('/account/txs', 'Account Transactions', 'Recent transactions for an account. Query: address, limit. Use when tracing an account’s recent activity or locating a transaction involving it.', '12500', '0.01')
async def account_txs(address: str = None, limit: int = 20):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('account_tx', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_tx'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('transactions')
    if isinstance(_v, list): out['transactions'] = _v[:20]; out['transactions_count'] = len(_v)
    elif _v is not None: out['transactions'] = _v
    if res.get('ledger_index_min') is not None: out['ledger_index_min'] = res['ledger_index_min']
    if res.get('ledger_index_max') is not None: out['ledger_index_max'] = res['ledger_index_max']
    return out

@endpoint('/account/txs-binary', 'Account Transactions (Binary)', 'Account transactions in binary format with metadata. Query: address, limit. Use when an account’s transaction history is needed in binary form with metadata for decoding or archival.', '12500', '0.01')
async def account_txs_binary(address: str = None, limit: int = 20):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    params['binary'] = True
    res = await _xrpl_rpc('account_tx', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_tx'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('transactions')
    if isinstance(_v, list): out['transactions'] = _v[:20]; out['transactions_count'] = len(_v)
    elif _v is not None: out['transactions'] = _v
    return out

@endpoint('/account/txs-forward', 'Account Transactions (Oldest First)', 'Account transactions in forward (oldest-first) order. Query: address, limit. Use when reviewing an account’s transactions in oldest-first order.', '12500', '0.01')
async def account_txs_forward(address: str = None, limit: int = 20):
    params = {}
    if address is not None: params['account'] = address
    if limit is not None: params['limit'] = limit
    params['forward'] = True
    res = await _xrpl_rpc('account_tx', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_tx'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('transactions')
    if isinstance(_v, list): out['transactions'] = _v[:20]; out['transactions_count'] = len(_v)
    elif _v is not None: out['transactions'] = _v
    if res.get('ledger_index_min') is not None: out['ledger_index_min'] = res['ledger_index_min']
    if res.get('ledger_index_max') is not None: out['ledger_index_max'] = res['ledger_index_max']
    return out

@endpoint('/account/txs-range', 'Account Transactions by Ledger Range', 'Account transactions within a ledger range. Query: address, min_ledger, max_ledger, limit. Use when reviewing account transactions inside a specified ledger range.', '12500', '0.01')
async def account_txs_range(address: str = None, min_ledger: int = None, max_ledger: int = None, limit: int = 20):
    params = {}
    if address is not None: params['account'] = address
    if min_ledger is not None: params['ledger_index_min'] = min_ledger
    if max_ledger is not None: params['ledger_index_max'] = max_ledger
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('account_tx', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_tx'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('transactions')
    if isinstance(_v, list): out['transactions'] = _v[:20]; out['transactions_count'] = len(_v)
    elif _v is not None: out['transactions'] = _v
    return out

@endpoint('/account/txs-large', 'Account Transactions (Large Page)', 'Up to 200 recent transactions for an account. Query: address. Use when tracing an account’s recent activity or locating a transaction involving it.', '12500', '0.01')
async def account_txs_large(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    params['limit'] = 200
    res = await _xrpl_rpc('account_tx', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_tx'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('transactions')
    if isinstance(_v, list): out['transactions'] = _v[:50]; out['transactions_count'] = len(_v)
    elif _v is not None: out['transactions'] = _v
    return out

@endpoint('/account/txs-latest', 'Account Latest Transaction', 'The single most recent transaction touching an account. Query: address. Use when finding the most recent transaction touching an account before tracing it in detail.', '6250', '0.005')
async def account_txs_latest(address: str = None):
    params = {}
    if address is not None: params['account'] = address
    params['limit'] = 1
    res = await _xrpl_rpc('account_tx', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'account_tx'}
    out = {}
    if res.get('account') is not None: out['account'] = res['account']
    _v = res.get('transactions')
    if isinstance(_v, list): out['transactions'] = _v[:1]; out['transactions_count'] = len(_v)
    elif _v is not None: out['transactions'] = _v
    return out

@endpoint('/book/xrp-rlusd', 'Order Book XRP/RLUSD', 'Live DEX offers: taker gets XRP, pays RLUSD (top 25). Use when checking the leading offers and prices for XRP RLUSD before valuing a potential swap.', '10000', '0.01')
async def book_xrp_rlusd(limit: int = 25):
    params = {'taker_gets': {'currency': 'XRP'}, 'taker_pays': {'currency': '524C555344000000000000000000000000000000', 'issuer': 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De'}}
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/rlusd-xrp', 'Order Book RLUSD/XRP', 'Live DEX offers: taker gets RLUSD, pays XRP (top 25). Use when checking the leading offers and prices for RLUSD XRP before valuing a potential swap.', '12500', '0.01')
async def book_rlusd_xrp(limit: int = 25):
    params = {'taker_gets': {'currency': '524C555344000000000000000000000000000000', 'issuer': 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De'}, 'taker_pays': {'currency': 'XRP'}}
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/xrp-solo', 'Order Book XRP/SOLO', 'Live DEX offers: taker gets XRP, pays SOLO (top 25). Use when checking the leading offers and prices for XRP SOLO before valuing a potential swap.', '12500', '0.01')
async def book_xrp_solo(limit: int = 25):
    params = {'taker_gets': {'currency': 'XRP'}, 'taker_pays': {'currency': 'SOLO', 'issuer': 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz'}}
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/solo-xrp', 'Order Book SOLO/XRP', 'Live DEX offers: taker gets SOLO, pays XRP (top 25). Use when checking the leading offers and prices for SOLO XRP before valuing a potential swap.', '12500', '0.01')
async def book_solo_xrp(limit: int = 25):
    params = {'taker_gets': {'currency': 'SOLO', 'issuer': 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz'}, 'taker_pays': {'currency': 'XRP'}}
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/xrp-usd-bitstamp', 'Order Book XRP/USD-BITSTAMP', 'Live DEX offers: taker gets XRP, pays USD-BITSTAMP (top 25). Use when checking the leading offers and prices for XRP USD BITSTAMP before valuing a potential swap.', '12500', '0.01')
async def book_xrp_usd_bitstamp(limit: int = 25):
    params = {'taker_gets': {'currency': 'XRP'}, 'taker_pays': {'currency': 'USD', 'issuer': 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'}}
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/usd-bitstamp-xrp', 'Order Book USD-BITSTAMP/XRP', 'Live DEX offers: taker gets USD-BITSTAMP, pays XRP (top 25). Use when checking the leading offers and prices for USD BITSTAMP XRP before valuing a potential swap.', '12500', '0.01')
async def book_usd_bitstamp_xrp(limit: int = 25):
    params = {'taker_gets': {'currency': 'USD', 'issuer': 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'}, 'taker_pays': {'currency': 'XRP'}}
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/xrp-btc-bitstamp', 'Order Book XRP/BTC-BITSTAMP', 'Live DEX offers: taker gets XRP, pays BTC-BITSTAMP (top 25). Use when checking the leading offers and prices for XRP BTC BITSTAMP before valuing a potential swap.', '12500', '0.01')
async def book_xrp_btc_bitstamp(limit: int = 25):
    params = {'taker_gets': {'currency': 'XRP'}, 'taker_pays': {'currency': 'BTC', 'issuer': 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'}}
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/btc-bitstamp-xrp', 'Order Book BTC-BITSTAMP/XRP', 'Live DEX offers: taker gets BTC-BITSTAMP, pays XRP (top 25). Use when checking the leading offers and prices for BTC BITSTAMP XRP before valuing a potential swap.', '12500', '0.01')
async def book_btc_bitstamp_xrp(limit: int = 25):
    params = {'taker_gets': {'currency': 'BTC', 'issuer': 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'}, 'taker_pays': {'currency': 'XRP'}}
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/xrp-usd-gatehub', 'Order Book XRP/USD-GATEHUB', 'Live DEX offers: taker gets XRP, pays USD-GATEHUB (top 25). Use when checking the leading offers and prices for XRP USD GATEHUB before valuing a potential swap.', '12500', '0.01')
async def book_xrp_usd_gatehub(limit: int = 25):
    params = {'taker_gets': {'currency': 'XRP'}, 'taker_pays': {'currency': 'USD', 'issuer': 'rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq'}}
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/xrp-eur-gatehub', 'Order Book XRP/EUR-GATEHUB', 'Live DEX offers: taker gets XRP, pays EUR-GATEHUB (top 25). Use when checking the leading offers and prices for XRP EUR GATEHUB before valuing a potential swap.', '12500', '0.01')
async def book_xrp_eur_gatehub(limit: int = 25):
    params = {'taker_gets': {'currency': 'XRP'}, 'taker_pays': {'currency': 'EUR', 'issuer': 'rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq'}}
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/xrp-rlusd-deep', 'Order Book XRP/RLUSD (Deep)', 'Deep DEX book: taker gets XRP, pays RLUSD (top 100). Use when checking a deeper offer set and prices for XRP RLUSD before valuing a potential swap.', '12500', '0.01')
async def book_xrp_rlusd_deep():
    params = {'taker_gets': {'currency': 'XRP'}, 'taker_pays': {'currency': '524C555344000000000000000000000000000000', 'issuer': 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De'}}
    params['limit'] = 100
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:50]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/rlusd-xrp-deep', 'Order Book RLUSD/XRP (Deep)', 'Deep DEX book: taker gets RLUSD, pays XRP (top 100). Use when checking a deeper offer set and prices for RLUSD XRP before valuing a potential swap.', '12500', '0.01')
async def book_rlusd_xrp_deep():
    params = {'taker_gets': {'currency': '524C555344000000000000000000000000000000', 'issuer': 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De'}, 'taker_pays': {'currency': 'XRP'}}
    params['limit'] = 100
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:50]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/xrp-solo-deep', 'Order Book XRP/SOLO (Deep)', 'Deep DEX book: taker gets XRP, pays SOLO (top 100). Use when checking a deeper offer set and prices for XRP SOLO before valuing a potential swap.', '12500', '0.01')
async def book_xrp_solo_deep():
    params = {'taker_gets': {'currency': 'XRP'}, 'taker_pays': {'currency': 'SOLO', 'issuer': 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz'}}
    params['limit'] = 100
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:50]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/solo-xrp-deep', 'Order Book SOLO/XRP (Deep)', 'Deep DEX book: taker gets SOLO, pays XRP (top 100). Use when checking a deeper offer set and prices for SOLO XRP before valuing a potential swap.', '12500', '0.01')
async def book_solo_xrp_deep():
    params = {'taker_gets': {'currency': 'SOLO', 'issuer': 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz'}, 'taker_pays': {'currency': 'XRP'}}
    params['limit'] = 100
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:50]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/xrp-usd-bitstamp-deep', 'Order Book XRP/USD-BITSTAMP (Deep)', 'Deep DEX book: taker gets XRP, pays USD-BITSTAMP (top 100). Use when checking a deeper offer set and prices for XRP USD BITSTAMP before valuing a potential swap.', '12500', '0.01')
async def book_xrp_usd_bitstamp_deep():
    params = {'taker_gets': {'currency': 'XRP'}, 'taker_pays': {'currency': 'USD', 'issuer': 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'}}
    params['limit'] = 100
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:50]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/xrp-rlusd-taker', 'Order Book XRP/RLUSD (Taker View)', "DEX offers from one taker's perspective (effective rates incl. transfer fees): gets XRP, pays RLUSD. Query: taker. Use when reviewing offers from the taker’s perspective for XRP RLUSD before valuing a trade.", '12500', '0.01')
async def book_xrp_rlusd_taker(taker: str = None, limit: int = 25):
    params = {'taker_gets': {'currency': 'XRP'}, 'taker_pays': {'currency': '524C555344000000000000000000000000000000', 'issuer': 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De'}}
    if taker is not None: params['taker'] = taker
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/rlusd-xrp-taker', 'Order Book RLUSD/XRP (Taker View)', "DEX offers from one taker's perspective (effective rates incl. transfer fees): gets RLUSD, pays XRP. Query: taker. Use when reviewing offers from the taker’s perspective for RLUSD XRP before valuing a trade.", '12500', '0.01')
async def book_rlusd_xrp_taker(taker: str = None, limit: int = 25):
    params = {'taker_gets': {'currency': '524C555344000000000000000000000000000000', 'issuer': 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De'}, 'taker_pays': {'currency': 'XRP'}}
    if taker is not None: params['taker'] = taker
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/xrp-solo-taker', 'Order Book XRP/SOLO (Taker View)', "DEX offers from one taker's perspective (effective rates incl. transfer fees): gets XRP, pays SOLO. Query: taker. Use when reviewing offers from the taker’s perspective for XRP SOLO before valuing a trade.", '12500', '0.01')
async def book_xrp_solo_taker(taker: str = None, limit: int = 25):
    params = {'taker_gets': {'currency': 'XRP'}, 'taker_pays': {'currency': 'SOLO', 'issuer': 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz'}}
    if taker is not None: params['taker'] = taker
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/solo-xrp-taker', 'Order Book SOLO/XRP (Taker View)', "DEX offers from one taker's perspective (effective rates incl. transfer fees): gets SOLO, pays XRP. Query: taker. Use when reviewing offers from the taker’s perspective for SOLO XRP before valuing a trade.", '12500', '0.01')
async def book_solo_xrp_taker(taker: str = None, limit: int = 25):
    params = {'taker_gets': {'currency': 'SOLO', 'issuer': 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz'}, 'taker_pays': {'currency': 'XRP'}}
    if taker is not None: params['taker'] = taker
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/book/xrp-usd-bitstamp-taker', 'Order Book XRP/USD-BITSTAMP (Taker View)', "DEX offers from one taker's perspective (effective rates incl. transfer fees): gets XRP, pays USD-BITSTAMP. Query: taker. Use when reviewing offers from the taker’s perspective for XRP USD BITSTAMP before valuing a trade.", '12500', '0.01')
async def book_xrp_usd_bitstamp_taker(taker: str = None, limit: int = 25):
    params = {'taker_gets': {'currency': 'XRP'}, 'taker_pays': {'currency': 'USD', 'issuer': 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'}}
    if taker is not None: params['taker'] = taker
    if limit is not None: params['limit'] = limit
    res = await _xrpl_rpc('book_offers', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'book_offers'}
    out = {}
    _v = res.get('offers')
    if isinstance(_v, list): out['offers'] = _v[:25]; out['offers_count'] = len(_v)
    elif _v is not None: out['offers'] = _v
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/amm/xrp-rlusd', 'AMM Pool XRP/RLUSD', 'AMM pool info for XRP/RLUSD: reserves, LP token, trading fee. Use when checking reserves, the LP token, and the trading fee for the XRP RLUSD pool before estimating a swap.', '10000', '0.01')
async def amm_xrp_rlusd():
    params = {'asset': {'currency': 'XRP'}, 'asset2': {'currency': '524C555344000000000000000000000000000000', 'issuer': 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De'}}
    res = await _xrpl_rpc('amm_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'amm_info'}
    out = {}
    if res.get('amm') is not None: out['amm'] = res['amm']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/amm/xrp-solo', 'AMM Pool XRP/SOLO', 'AMM pool info for XRP/SOLO: reserves, LP token, trading fee. Use when checking reserves, the LP token, and the trading fee for the XRP SOLO pool before estimating a swap.', '12500', '0.01')
async def amm_xrp_solo():
    params = {'asset': {'currency': 'XRP'}, 'asset2': {'currency': 'SOLO', 'issuer': 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz'}}
    res = await _xrpl_rpc('amm_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'amm_info'}
    out = {}
    if res.get('amm') is not None: out['amm'] = res['amm']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/amm/xrp-usd-bitstamp', 'AMM Pool XRP/USD-BITSTAMP', 'AMM pool info for XRP/USD-BITSTAMP: reserves, LP token, trading fee. Use when checking reserves, the LP token, and the trading fee for the XRP USD BITSTAMP pool before estimating a swap.', '12500', '0.01')
async def amm_xrp_usd_bitstamp():
    params = {'asset': {'currency': 'XRP'}, 'asset2': {'currency': 'USD', 'issuer': 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'}}
    res = await _xrpl_rpc('amm_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'amm_info'}
    out = {}
    if res.get('amm') is not None: out['amm'] = res['amm']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/amm/xrp-btc-bitstamp', 'AMM Pool XRP/BTC-BITSTAMP', 'AMM pool info for XRP/BTC-BITSTAMP: reserves, LP token, trading fee. Use when checking reserves, the LP token, and the trading fee for the XRP BTC BITSTAMP pool before estimating a swap.', '12500', '0.01')
async def amm_xrp_btc_bitstamp():
    params = {'asset': {'currency': 'XRP'}, 'asset2': {'currency': 'BTC', 'issuer': 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'}}
    res = await _xrpl_rpc('amm_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'amm_info'}
    out = {}
    if res.get('amm') is not None: out['amm'] = res['amm']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/amm/rlusd-solo', 'AMM Pool RLUSD/SOLO', 'AMM pool info for RLUSD/SOLO: reserves, LP token, trading fee. Use when checking reserves, the LP token, and the trading fee for the RLUSD SOLO pool before estimating a swap.', '12500', '0.01')
async def amm_rlusd_solo():
    params = {'asset': {'currency': '524C555344000000000000000000000000000000', 'issuer': 'rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De'}, 'asset2': {'currency': 'SOLO', 'issuer': 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz'}}
    res = await _xrpl_rpc('amm_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'amm_info'}
    out = {}
    if res.get('amm') is not None: out['amm'] = res['amm']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/amm/xrp-eur-gatehub', 'AMM Pool XRP/EUR-GATEHUB', 'AMM pool info for XRP/EUR-GATEHUB: reserves, LP token, trading fee. Use when checking reserves, the LP token, and the trading fee for the XRP EUR GATEHUB pool before estimating a swap.', '12500', '0.01')
async def amm_xrp_eur_gatehub():
    params = {'asset': {'currency': 'XRP'}, 'asset2': {'currency': 'EUR', 'issuer': 'rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq'}}
    res = await _xrpl_rpc('amm_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'amm_info'}
    out = {}
    if res.get('amm') is not None: out['amm'] = res['amm']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/amm/xrp-usd-gatehub', 'AMM Pool XRP/USD-GATEHUB', 'AMM pool info for XRP/USD-GATEHUB: reserves, LP token, trading fee. Use when checking reserves, the LP token, and the trading fee for the XRP USD GATEHUB pool before estimating a swap.', '12500', '0.01')
async def amm_xrp_usd_gatehub():
    params = {'asset': {'currency': 'XRP'}, 'asset2': {'currency': 'USD', 'issuer': 'rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq'}}
    res = await _xrpl_rpc('amm_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'amm_info'}
    out = {}
    if res.get('amm') is not None: out['amm'] = res['amm']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/amm/solo-usd-bitstamp', 'AMM Pool SOLO/USD-BITSTAMP', 'AMM pool info for SOLO/USD-BITSTAMP: reserves, LP token, trading fee. Use when checking reserves, the LP token, and the trading fee for the SOLO USD BITSTAMP pool before estimating a swap.', '12500', '0.01')
async def amm_solo_usd_bitstamp():
    params = {'asset': {'currency': 'SOLO', 'issuer': 'rsoLo2S1kiGeCcn6hCUXVrCpGMWLrRrLZz'}, 'asset2': {'currency': 'USD', 'issuer': 'rvYAfWj5gh67oV6fW32ZzP3Aw4Eubs59B'}}
    res = await _xrpl_rpc('amm_info', params)
    if not isinstance(res, dict): return {"error": "bad upstream response"}
    if res.get("error"): return {"error": res.get("error"), "method": 'amm_info'}
    out = {}
    if res.get('amm') is not None: out['amm'] = res['amm']
    if res.get('ledger_current_index') is not None: out['ledger_current_index'] = res['ledger_current_index']
    return out

@endpoint('/market/xrp-price-eur', 'XRP Price (EUR)', 'XRP price in EUR with 24h change (CoinGecko). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '6250', '0.005')
async def market_xrp_price_eur():
    _url = 'https://api.coingecko.com/api/v3/simple/price'
    _params = {}
    _params['ids'] = 'ripple'
    _params['vs_currencies'] = 'eur'
    _params['include_24hr_change'] = True
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    if data.get('ripple') is not None: out['ripple'] = data['ripple']
    return out if out else data

@endpoint('/market/xrp-price-multi', 'XRP Price (Multi-Currency)', 'XRP price in USD, EUR, GBP, JPY with 24h change (CoinGecko). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '6250', '0.005')
async def market_xrp_price_multi():
    _url = 'https://api.coingecko.com/api/v3/simple/price'
    _params = {}
    _params['ids'] = 'ripple'
    _params['vs_currencies'] = 'usd,eur,gbp,jpy'
    _params['include_24hr_change'] = True
    _params['include_market_cap'] = True
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    if data.get('ripple') is not None: out['ripple'] = data['ripple']
    return out if out else data

@endpoint('/market/xrp-chart-1d', 'XRP Market Chart 1d', 'XRP price/market-cap/volume time series, last 1 day(s) (CoinGecko). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '12500', '0.01')
async def market_xrp_chart_1d():
    _url = 'https://api.coingecko.com/api/v3/coins/ripple/market_chart'
    _params = {}
    _params['vs_currency'] = 'usd'
    _params['days'] = '1'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    if data.get('prices') is not None: out['prices'] = data['prices']
    if data.get('market_caps') is not None: out['market_caps'] = data['market_caps']
    if data.get('total_volumes') is not None: out['total_volumes'] = data['total_volumes']
    return out if out else data

@endpoint('/market/xrp-chart-7d', 'XRP Market Chart 7d', 'XRP price/market-cap/volume time series, last 7 day(s) (CoinGecko). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '12500', '0.01')
async def market_xrp_chart_7d():
    _url = 'https://api.coingecko.com/api/v3/coins/ripple/market_chart'
    _params = {}
    _params['vs_currency'] = 'usd'
    _params['days'] = '7'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    if data.get('prices') is not None: out['prices'] = data['prices']
    if data.get('market_caps') is not None: out['market_caps'] = data['market_caps']
    if data.get('total_volumes') is not None: out['total_volumes'] = data['total_volumes']
    return out if out else data

@endpoint('/market/xrp-chart-14d', 'XRP Market Chart 14d', 'XRP price/market-cap/volume time series, last 14 day(s) (CoinGecko). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '12500', '0.01')
async def market_xrp_chart_14d():
    _url = 'https://api.coingecko.com/api/v3/coins/ripple/market_chart'
    _params = {}
    _params['vs_currency'] = 'usd'
    _params['days'] = '14'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    if data.get('prices') is not None: out['prices'] = data['prices']
    if data.get('market_caps') is not None: out['market_caps'] = data['market_caps']
    if data.get('total_volumes') is not None: out['total_volumes'] = data['total_volumes']
    return out if out else data

@endpoint('/market/xrp-chart-30d', 'XRP Market Chart 30d', 'XRP price/market-cap/volume time series, last 30 day(s) (CoinGecko). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '12500', '0.01')
async def market_xrp_chart_30d():
    _url = 'https://api.coingecko.com/api/v3/coins/ripple/market_chart'
    _params = {}
    _params['vs_currency'] = 'usd'
    _params['days'] = '30'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    if data.get('prices') is not None: out['prices'] = data['prices']
    if data.get('market_caps') is not None: out['market_caps'] = data['market_caps']
    if data.get('total_volumes') is not None: out['total_volumes'] = data['total_volumes']
    return out if out else data

@endpoint('/market/xrp-chart-90d', 'XRP Market Chart 90d', 'XRP price/market-cap/volume time series, last 90 day(s) (CoinGecko). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review.', '12500', '0.01')
async def market_xrp_chart_90d():
    _url = 'https://api.coingecko.com/api/v3/coins/ripple/market_chart'
    _params = {}
    _params['vs_currency'] = 'usd'
    _params['days'] = '90'
    data = await _get_json(_url, params=_params or None)
    if isinstance(data, list): return {"items": data[:50], "count": len(data)}
    if not isinstance(data, dict): return {"error": "bad upstream response"}
    out = {}
    if data.get('prices') is not None: out['prices'] = data['prices']
    if data.get('market_caps') is not None: out['market_caps'] = data['market_caps']
    if data.get('total_volumes') is not None: out['total_volumes'] = data['total_volumes']
    return out if out else data
