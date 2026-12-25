"""
Manteclaw x402 — Polygon catalog A: chain core, gas, staking /
validators / checkpoints, and bridges.

74 endpoints. Sources (all keyless, live-verified Dec 11, 2026):
Bor JSON-RPC via publicnode/dRPC, the official Polygon gas station,
the Heimdall API (checkpoints + milestones), the official Polygon
staking API, Ethereum-mainnet reads of the StakeManager contract,
and DeFiLlama for bridge-protocol data (bridges.llama.fi is down —
503 — so bridge TVL comes from the main DeFiLlama API instead).
"""
from polygon_lib import (
    endpoint, _rpc, _eth_rpc, _eth_call, _get_json, _first, _cap_list,
    _cached, _sel, _enc_addr, _enc_uint, _dec_uint, _dec_addr,
    _hex_int, _wei_to_pol, _trim_block, _trim_tx, _pol_price_usd,
    GAS_STATION_BASE, HEIMDALL_BASE, STAKING_API_BASE, LLAMA_BASE,
    CHILD_CHAIN_MANAGER, STATE_SENDER, STAKE_MANAGER,
)

_TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"

from eth_utils import keccak as _keccak


def _topic(sig: str) -> str:
    return "0x" + _keccak(text=sig).hex()


# StateSynced(uint256 indexed id, address indexed contractAddress, bytes data)
_STATE_SYNCED_TOPIC = _topic("StateSynced(uint256,address,bytes)")
_TOKEN_MAPPED_TOPIC = _topic("TokenMapped(address,address,bytes32)")

_ETH_URLS = ["https://ethereum-rpc.publicnode.com"]


async def _sm_call(sig):
    """One read against the StakeManager contract on Ethereum."""
    return await _rpc("eth_call", [{"to": STAKE_MANAGER, "data": _sel(sig)},
                                   "latest"], urls=_ETH_URLS)


async def _latest_block_number():
    n = await _rpc("eth_blockNumber")
    return _hex_int(n) if isinstance(n, str) else None


# ===== chain core (28) =====

@endpoint("/chain/tip", "Polygon Chain Tip",
          "Latest Polygon PoS (Bor) chain tip: block number, hash, timestamp, miner (block producer), gas used, transaction count. Use when anchoring a workflow to the chain’s current block or ledger state.",
          0.01, "chain")
async def chain_tip():
    block = await _rpc("eth_getBlockByNumber", ["latest", False])
    if isinstance(block, dict) and "error" in block:
        return block
    t = _trim_block(block)
    return {"chain": "Polygon PoS", "chain_id": 137, **t}


@endpoint("/chain/block/latest", "Latest Block",
          "The latest Bor block with full header detail (trimmed): number, hash, parent, timestamp, producer, gas, base fee, size. Use when anchoring a workflow to the chain’s current block or ledger state.",
          0.01, "chain")
async def chain_block_latest():
    block = await _rpc("eth_getBlockByNumber", ["latest", False])
    if isinstance(block, dict) and "error" in block:
        return block
    return _trim_block(block)


@endpoint("/chain/block/{number}", "Block by Number",
          "A Bor block by number (trimmed header view). Path: number (integer). Use when retrieving a block or ledger already identified by its number or slot.",
          0.01, "chain")
async def chain_block(number: int):
    block = await _rpc("eth_getBlockByNumber", [hex(number), False])
    if block is None:
        return {"error": "block not found", "number": number}
    if isinstance(block, dict) and "error" in block:
        return block
    return _trim_block(block)


@endpoint("/chain/block/hash/{hash}", "Block by Hash",
          "A Bor block by its hash (trimmed header view). Path: hash. Use when retrieving a block or ledger already identified by its hash.",
          0.01, "chain")
async def chain_block_hash(hash: str):
    block = await _rpc("eth_getBlockByHash", [hash, False])
    if block is None:
        return {"error": "block not found", "hash": hash}
    if isinstance(block, dict) and "error" in block:
        return block
    return _trim_block(block)


@endpoint("/chain/block/{number}/transactions", "Block Transactions",
          "All transactions in a Bor block (trimmed per-tx view). Path: number. Use when listing the transactions included in a known block before selecting one for a detailed lookup.",
          0.02, "chain")
async def chain_block_txs(number: int):
    block = await _rpc("eth_getBlockByNumber", [hex(number), True])
    if block is None:
        return {"error": "block not found", "number": number}
    if isinstance(block, dict) and "error" in block:
        return block
    txs = [_trim_tx(t) for t in (block.get("transactions") or [])]
    return {"number": number, "hash": block.get("hash"),
            "tx_count": len(txs), "transactions": txs[:200]}


@endpoint("/chain/block/{number}/tx-count", "Block Transaction Count",
          "Transaction count of a Bor block by number. Path: number. Use when counting the transactions in a known block without retrieving the full block.",
          0.01, "chain")
async def chain_block_tx_count(number: int):
    n = await _rpc("eth_getBlockTransactionCountByNumber", [hex(number)])
    if isinstance(n, dict):
        return n
    return {"number": number, "tx_count": _hex_int(n)}


@endpoint("/chain/block/hash/{hash}/tx-count", "Block Tx Count by Hash",
          "Transaction count of a Bor block by hash. Path: hash. Use when counting the transactions in a known block without retrieving the full block.",
          0.01, "chain")
async def chain_block_hash_tx_count(hash: str):
    n = await _rpc("eth_getBlockTransactionCountByHash", [hash])
    if isinstance(n, dict):
        return n
    return {"hash": hash, "tx_count": _hex_int(n)}


@endpoint("/chain/transaction/{hash}", "Transaction by Hash",
          "A Polygon transaction by hash: parties, value in POL, gas fields, nonce, input selector. Path: hash. Use when tracing what a known transaction did after its hash or signature is available.",
          0.01, "chain")
async def chain_tx(hash: str):
    tx = await _rpc("eth_getTransactionByHash", [hash])
    if tx is None:
        return {"error": "transaction not found", "hash": hash}
    if isinstance(tx, dict) and "error" in tx:
        return tx
    return _trim_tx(tx)


@endpoint("/chain/transaction/{hash}/receipt", "Transaction Receipt",
          "Receipt of a Polygon transaction: status, gas used, effective gas price, log count, contract address if any. Path: hash. Use when confirming a transaction’s execution outcome and gas use after it has been submitted.",
          0.01, "chain")
async def chain_tx_receipt(hash: str):
    r = await _rpc("eth_getTransactionReceipt", [hash])
    if r is None:
        return {"error": "receipt not found (pending or unknown tx)", "hash": hash}
    if isinstance(r, dict) and "error" in r:
        return r
    return {"hash": hash, "block_number": _hex_int(r.get("blockNumber")),
            "tx_index": _hex_int(r.get("transactionIndex")),
            "from": r.get("from"), "to": r.get("to"),
            "status": _hex_int(r.get("status")),
            "gas_used": _hex_int(r.get("gasUsed")),
            "cumulative_gas_used": _hex_int(r.get("cumulativeGasUsed")),
            "effective_gas_price": _hex_int(r.get("effectiveGasPrice")),
            "contract_address": r.get("contractAddress"),
            "logs_count": len(r.get("logs") or []),
            "type": _hex_int(r.get("type"))}


@endpoint("/chain/transaction/{hash}/logs", "Transaction Logs",
          "Event logs emitted by a Polygon transaction (from its receipt). Path: hash. Use when inspecting the event logs emitted by a transaction during debugging or analysis.",
          0.01, "chain")
async def chain_tx_logs(hash: str):
    r = await _rpc("eth_getTransactionReceipt", [hash])
    if r is None:
        return {"error": "receipt not found (pending or unknown tx)", "hash": hash}
    if isinstance(r, dict) and "error" in r:
        return r
    return {"hash": hash, "logs": _cap_list(r.get("logs") or [], 100)}


@endpoint("/chain/transaction/{hash}/input", "Transaction Input Data",
          "Raw input data of a Polygon transaction with its 4-byte function selector split out. Path: hash. Use when inspecting a transaction’s call data or function selector during debugging or analysis.",
          0.01, "chain")
async def chain_tx_input(hash: str):
    tx = await _rpc("eth_getTransactionByHash", [hash])
    if tx is None:
        return {"error": "transaction not found", "hash": hash}
    if isinstance(tx, dict) and "error" in tx:
        return tx
    data = tx.get("input") or "0x"
    return {"hash": hash, "selector": data[:10] if len(data) >= 10 else None,
            "input": data, "input_bytes": (len(data) - 2) // 2}


@endpoint("/chain/blocks/recent", "Recent Blocks",
          "The most recent Bor blocks (trimmed headers). Query: count (default 10, max 25). Use when reviewing the most recent blocks before selecting one for a detailed lookup.",
          0.01, "chain")
async def chain_blocks_recent(count: int = 10):
    count = max(1, min(int(count), 25))
    latest = await _latest_block_number()
    if latest is None:
        return {"error": "could not read latest block"}
    out = []
    for n in range(latest, latest - count, -1):
        b = await _rpc("eth_getBlockByNumber", [hex(n), False])
        if isinstance(b, dict) and "error" not in b:
            out.append(_trim_block(b))
    return {"count": len(out), "blocks": out}


@endpoint("/chain/stats", "Polygon Chain Stats",
          "Composite Bor chain snapshot: height, latest block, gas price, base fee, peer count, sync status, client version. Use when taking a Polygon chain snapshot — block height, gas price, peer count, and sync state — before a narrower lookup.",
          0.02, "chain")
async def chain_stats():
    block = await _rpc("eth_getBlockByNumber", ["latest", False])
    gas = await _rpc("eth_gasPrice")
    peers = await _rpc("net_peerCount")
    syncing = await _rpc("eth_syncing")
    version = await _rpc("web3_clientVersion")
    t = _trim_block(block) if isinstance(block, dict) and "error" not in block else {}
    return {"chain": "Polygon PoS", "chain_id": 137,
            "latest_block": t,
            "gas_price_wei": str(_hex_int(gas) or 0),
            "peer_count": _hex_int(peers),
            "syncing": syncing if not isinstance(syncing, dict) or "error" in syncing else syncing,
            "client_version": version if isinstance(version, str) else None}


@endpoint("/chain/syncing", "Sync Status",
          "Bor node sync status (eth_syncing): false when fully synced, otherwise progress fields. Use when verifying whether the node is fully synced before trusting its latest-block data.",
          0.01, "chain")
async def chain_syncing():
    s = await _rpc("eth_syncing")
    return {"syncing": s}


@endpoint("/chain/peer-count", "Peer Count",
          "Connected peer count of the reference Bor node (net_peerCount). Use when checking how many peers the node reports before judging the freshness of its chain view.",
          0.01, "chain")
async def chain_peer_count():
    p = await _rpc("net_peerCount")
    if isinstance(p, dict):
        return p
    return {"peer_count": _hex_int(p)}


@endpoint("/chain/client-version", "Client Version",
          "Client version string of the reference Bor node (web3_clientVersion). Use when identifying the client software behind a chain read for compatibility or debugging.",
          0.01, "chain")
async def chain_client_version():
    v = await _rpc("web3_clientVersion")
    return {"client_version": v}


@endpoint("/chain/protocol-version", "Protocol Version",
          "Ethereum protocol version of the reference Bor node (eth_protocolVersion). Use when checking the protocol version a node reports before relying on version-specific behaviour.",
          0.01, "chain")
async def chain_protocol_version():
    v = await _rpc("eth_protocolVersion")
    if isinstance(v, dict):
        return v
    return {"protocol_version": _hex_int(v)}


@endpoint("/chain/chain-id", "Chain ID",
          "The chain ID of this network: 137 (0x89), Polygon PoS mainnet. Use when confirming the numeric chain ID before configuring or labelling a Polygon interaction.",
          0.01, "chain")
async def chain_id():
    v = await _rpc("eth_chainId")
    if isinstance(v, dict):
        return v
    return {"chain_id": _hex_int(v), "hex": v, "network": "Polygon PoS mainnet"}


@endpoint("/chain/block-time", "Average Block Time",
          "Average Bor block time measured over the last 100 blocks, with the span used. Use when translating a chain slot or block reference into wall-clock time for reporting or scheduling.",
          0.01, "chain")
async def chain_block_time():
    latest = await _latest_block_number()
    if latest is None:
        return {"error": "could not read latest block"}
    a = await _rpc("eth_getBlockByNumber", [hex(latest), False])
    b = await _rpc("eth_getBlockByNumber", [hex(latest - 100), False])
    if not isinstance(a, dict) or not isinstance(b, dict):
        return {"error": "block read failed"}
    span = _hex_int(a.get("timestamp")) - _hex_int(b.get("timestamp"))
    return {"blocks_measured": 100, "span_seconds": span,
            "avg_block_time_seconds": round(span / 100, 3),
            "from_block": latest - 100, "to_block": latest}


@endpoint("/chain/tps", "Estimated TPS",
          "Estimated transactions per second over the last 50 Bor blocks: total transactions divided by the time span. Use when estimating Polygon’s recent throughput over the last 50 Bor blocks before assessing current network load.",
          0.01, "chain")
async def chain_tps():
    latest = await _latest_block_number()
    if latest is None:
        return {"error": "could not read latest block"}
    total_tx, first_ts, last_ts = 0, None, None
    for n in range(latest - 49, latest + 1):
        b = await _rpc("eth_getBlockByNumber", [hex(n), False])
        if isinstance(b, dict) and "error" not in b:
            total_tx += len(b.get("transactions") or [])
            ts = _hex_int(b.get("timestamp"))
            if first_ts is None:
                first_ts = ts
            last_ts = ts
    span = (last_ts - first_ts) if (first_ts and last_ts) else 0
    return {"blocks_measured": 50, "total_transactions": total_tx,
            "span_seconds": span,
            "tps": round(total_tx / span, 2) if span else None}


@endpoint("/chain/block/safe", "Safe Block",
          "A conservatively confirmed Bor block: Bor has no 'safe' tag, so this returns the block 64 behind the tip (Bor reorgs are shallow; 64 blocks is well past observed reorg depth). Trimmed header view. Use when anchoring a workflow to the latest safe block before reading state that should survive short reorgs.",
          0.01, "chain")
async def chain_block_safe():
    latest = await _latest_block_number()
    if latest is None:
        return {"error": "could not read latest block"}
    block = await _rpc("eth_getBlockByNumber", [hex(latest - 64), False])
    if block is None or (isinstance(block, dict) and "error" in block):
        return {"error": "safe block unavailable"}
    out = _trim_block(block)
    out["method"] = "latest-64 (Bor exposes no safe tag)"
    out["latest"] = latest
    return out


@endpoint("/chain/block/finalized", "Finalized Block",
          "The latest Heimdall-finalized Bor block: the end block of the newest milestone (milestones are Polygon's finality gadget; Bor itself exposes no 'finalized' tag). Trimmed header view. Use when anchoring a workflow to the latest finalized block before reading state that must not be reorged.",
          0.01, "chain")
async def chain_block_finalized():
    data = await _get_json(HEIMDALL_BASE + "/milestones/latest")
    ms = data.get("milestone") if isinstance(data, dict) else None
    end_block = (ms or {}).get("end_block")
    if end_block is None:
        return {"error": "no milestone available"}
    block = await _rpc("eth_getBlockByNumber", [hex(int(end_block)), False])
    if block is None or (isinstance(block, dict) and "error" in block):
        return {"error": "finalized block unavailable"}
    out = _trim_block(block)
    out["method"] = "end block of the latest Heimdall milestone"
    out["milestone_id"] = ms.get("milestone_id")
    return out


@endpoint("/chain/logs/transfers", "Token Transfer Events",
          "Recent ERC20 Transfer events for a token on Polygon (eth_getLogs, capped range). Query: token, blocks (default 50, max 100). Use when tracing recent asset transfers connected to an address, token, or collection.",
          0.02, "chain")
async def chain_logs_transfers(token: str, blocks: int = 50):
    blocks = max(1, min(int(blocks), 100))
    latest = await _latest_block_number()
    if latest is None:
        return {"error": "could not read latest block"}
    logs = await _rpc("eth_getLogs", [{
        "fromBlock": hex(latest - blocks), "toBlock": hex(latest),
        "address": token, "topics": [_TRANSFER_TOPIC]}])
    if isinstance(logs, dict):
        return logs
    items = [{"block_number": _hex_int(l.get("blockNumber")),
              "tx_hash": l.get("transactionHash"),
              "from": "0x" + (l.get("topics") or ["", ""])[1][-40:] if len(l.get("topics") or []) > 1 else None,
              "to": "0x" + (l.get("topics") or ["", "", ""])[2][-40:] if len(l.get("topics") or []) > 2 else None,
              "value_raw": str(_hex_int(l.get("data")) or 0)}
             for l in logs[:100]]
    return {"token": token, "from_block": latest - blocks,
            "to_block": latest, "count": len(logs), "transfers": items,
            "truncated": len(logs) > 100}


@endpoint("/chain/logs", "Raw Event Logs",
          "Raw eth_getLogs on Polygon over a capped range. Query: address, topic0 (optional), blocks (default 50, max 100). Use when querying raw event logs on Polygon over a capped block range for contract or transfer analysis.",
          0.02, "chain")
async def chain_logs(address: str, topic0: str = None, blocks: int = 50):
    blocks = max(1, min(int(blocks), 100))
    latest = await _latest_block_number()
    if latest is None:
        return {"error": "could not read latest block"}
    flt = {"fromBlock": hex(latest - blocks), "toBlock": hex(latest),
           "address": address}
    if topic0:
        flt["topics"] = [topic0]
    logs = await _rpc("eth_getLogs", [flt])
    if isinstance(logs, dict):
        return logs
    return {"address": address, "from_block": latest - blocks,
            "to_block": latest, "count": len(logs),
            "logs": logs[:100], "truncated": len(logs) > 100}


@endpoint("/chain/code/{address}", "Contract Code Check",
          "Bytecode at an address on Polygon: whether it is a contract and the code size in bytes. Path: address. Use when checking the bytecode deployed at a Polygon address before treating it as a contract.",
          0.01, "chain")
async def chain_code(address: str):
    code = await _rpc("eth_getCode", [address, "latest"])
    if isinstance(code, dict):
        return code
    size = (len(code) - 2) // 2 if code and code != "0x" else 0
    return {"address": address, "is_contract": size > 0,
            "code_size_bytes": size}


@endpoint("/chain/storage/{address}/{slot}", "Storage Slot Read",
          "Read one storage slot of a contract on Polygon (eth_getStorageAt). Path: address, slot (integer). Use when reading one storage slot of a Polygon contract for debugging or state verification.",
          0.01, "chain")
async def chain_storage(address: str, slot: int):
    v = await _rpc("eth_getStorageAt", [address, hex(slot), "latest"])
    if isinstance(v, dict):
        return v
    return {"address": address, "slot": slot, "value": v}


@endpoint("/chain/block-range-summary", "Block Range Summary",
          "Aggregate over a Bor block range: total transactions, total gas used, block count. Query: from_block, to_block (span max 50). Use when summarising activity across a Polygon block range before drilling into individual blocks or transactions.",
          0.02, "chain")
async def chain_range_summary(from_block: int, to_block: int):
    if to_block < from_block or to_block - from_block > 50:
        return {"error": "range must be 0-50 blocks, ascending"}
    total_tx, total_gas, seen = 0, 0, 0
    for n in range(from_block, to_block + 1):
        b = await _rpc("eth_getBlockByNumber", [hex(n), False])
        if isinstance(b, dict) and "error" not in b:
            seen += 1
            total_tx += len(b.get("transactions") or [])
            total_gas += _hex_int(b.get("gasUsed")) or 0
    return {"from_block": from_block, "to_block": to_block,
            "blocks_read": seen, "total_transactions": total_tx,
            "total_gas_used": total_gas}


@endpoint("/chain/checkpoint-status", "Bor vs Checkpoint Status",
          "How far the Bor chain has advanced past the latest Heimdall checkpoint: bor tip, checkpoint end block, and the gap in blocks. Use when checking how current checkpoint finality is relative to the live chain tip.",
          0.01, "chain")
async def chain_checkpoint_status():
    latest = await _latest_block_number()
    ck = await _get_json(HEIMDALL_BASE + "/checkpoints/latest")
    cp = ck.get("checkpoint") if isinstance(ck, dict) else None
    if latest is None or not cp:
        return {"error": "could not read bor tip or latest checkpoint"}
    end_block = int(cp.get("end_block", 0))
    return {"bor_tip": latest, "latest_checkpoint_id": cp.get("id"),
            "checkpoint_end_block": end_block,
            "blocks_since_checkpoint": latest - end_block,
            "checkpoint_proposer": cp.get("proposer"),
            "checkpoint_timestamp": int(cp.get("timestamp", 0))}


# ===== gas (12) =====

# The 250 gwei base fee is real, not a unit error (verified Dec 24,
# 2026 against both Bor RPC endpoints and the official gas station,
# estimatedBaseFee ~247 gwei): since Bor v2.13.0 (early Dec 2026)
# block producers hold a ~250 gwei base-fee floor
# (miner.baseFeeFloor), so the base fee sits at exactly 250 gwei
# even in near-empty blocks. At POL ~$0.06 a plain transfer still
# costs ~0.0058 POL (~$0.0003).
_BASE_FEE_FLOOR_NOTE = (
    "250 gwei is Polygon's current base-fee floor (held by block "
    "producers since Bor v2.13.0, Dec 2026), verified against RPC "
    "and the official gas station — not a unit conversion error; "
    "at POL ~$0.06 a plain transfer still costs ~$0.0003")


def _base_fee_note(base_fee_wei):
    return _BASE_FEE_FLOOR_NOTE if base_fee_wei == 250_000_000_000 else None


@endpoint("/gas/tracker", "Polygon Gas Tracker",
          "Official Polygon gas station (v2): safeLow / standard / fast max fee + priority fee in gwei, estimated base fee, block time. Use when budgeting the current network cost of a transfer before preparing it.",
          0.01, "gas")
async def gas_tracker():
    data = await _get_json(GAS_STATION_BASE + "/v2")
    if isinstance(data, dict) and "error" not in data:
        data = {"source": "gasstation.polygon.technology/v2", **data}
    return data


@endpoint("/gas/prices", "Gas Prices (RPC)",
          "Current Bor gas price from RPC: eth_gasPrice plus the latest block's base fee, in wei and gwei. Use when checking current gas prices before preparing or timing a transaction.",
          0.01, "gas")
async def gas_prices():
    gp = await _rpc("eth_gasPrice")
    block = await _rpc("eth_getBlockByNumber", ["latest", False])
    base_fee = _hex_int(block.get("baseFeePerGas")) if isinstance(block, dict) else None
    gp_i = _hex_int(gp)
    out = {"gas_price_wei": str(gp_i or 0),
            "gas_price_gwei": round((gp_i or 0) / 1e9, 3),
            "base_fee_wei": str(base_fee or 0),
            "base_fee_gwei": round((base_fee or 0) / 1e9, 3)}
    note = _base_fee_note(base_fee)
    if note:
        out["base_fee_note"] = note
    return out


@endpoint("/gas/base-fee", "Base Fee",
          "Latest Bor base fee (wei/gwei) with the block it came from. Use when checking the current base fee before setting a transaction fee.",
          0.01, "gas")
async def gas_base_fee():
    block = await _rpc("eth_getBlockByNumber", ["latest", False])
    if isinstance(block, dict) and "error" in block:
        return block
    bf = _hex_int(block.get("baseFeePerGas")) or 0
    out = {"block_number": _hex_int(block.get("number")),
            "base_fee_wei": str(bf), "base_fee_gwei": round(bf / 1e9, 3)}
    note = _base_fee_note(bf)
    if note:
        out["base_fee_note"] = note
    return out


@endpoint("/gas/priority-fee", "Priority Fee Suggestion",
          "Suggested max priority fee per gas from the reference Bor node (eth_maxPriorityFeePerGas), in wei and gwei. Use when choosing a priority or maximum fee for a transaction at current network conditions.",
          0.01, "gas")
async def gas_priority_fee():
    pf = await _rpc("eth_maxPriorityFeePerGas")
    if isinstance(pf, dict):
        return pf
    v = _hex_int(pf) or 0
    return {"priority_fee_wei": str(v), "priority_fee_gwei": round(v / 1e9, 3)}


@endpoint("/gas/history", "Fee History (20 blocks)",
          "eth_feeHistory over the last 20 Bor blocks: base fees and priority-fee rewards at the 25/50/75 percentiles. Use when checking whether current fees are typical by comparing them with recent blocks.",
          0.01, "gas")
async def gas_history():
    h = await _rpc("eth_feeHistory", ["0x14", "latest", [25, 50, 75]])
    if isinstance(h, dict) and "error" in h:
        return h
    return {"oldest_block": _hex_int(h.get("oldestBlock")),
            "base_fee_per_gas": [str(_hex_int(x) or 0) for x in h.get("baseFeePerGas", [])],
            "gas_used_ratio": h.get("gasUsedRatio"),
            "reward_gwei": [[round((_hex_int(v) or 0) / 1e9, 3) for v in row]
                            for row in (h.get("reward") or [])]}


@endpoint("/gas/history/long", "Fee History (100 blocks)",
          "eth_feeHistory over the last 100 Bor blocks at the 50th percentile, with min / median / max base fee summary. Use when checking whether current fees are typical by comparing them with recent blocks.",
          0.01, "gas")
async def gas_history_long():
    h = await _rpc("eth_feeHistory", ["0x64", "latest", [50]])
    if isinstance(h, dict) and "error" in h:
        return h
    fees = [_hex_int(x) or 0 for x in h.get("baseFeePerGas", [])]
    fees_sorted = sorted(fees)
    return {"oldest_block": _hex_int(h.get("oldestBlock")),
            "blocks": len(fees),
            "base_fee_min_gwei": round(fees_sorted[0] / 1e9, 3) if fees_sorted else None,
            "base_fee_median_gwei": round(fees_sorted[len(fees_sorted) // 2] / 1e9, 3) if fees_sorted else None,
            "base_fee_max_gwei": round(fees_sorted[-1] / 1e9, 3) if fees_sorted else None,
            "base_fee_per_gas_gwei": [round(f / 1e9, 3) for f in fees]}


@endpoint("/gas/station", "Gas Station Tiers",
          "Gas station tiers only: safeLow / standard / fast (maxFee and maxPriorityFee in gwei) from the official Polygon gas station. Use when checking the gas station’s current fee tiers before setting a transaction fee.",
          0.01, "gas")
async def gas_station():
    data = await _get_json(GAS_STATION_BASE + "/v2")
    if isinstance(data, dict) and "error" in data:
        return data
    return {"safe_low": data.get("safeLow"), "standard": data.get("standard"),
            "fast": data.get("fast"),
            "estimated_base_fee_gwei": data.get("estimatedBaseFee"),
            "block_number": data.get("blockNumber")}


@endpoint("/gas/station/block", "Gas Station Block Context",
          "The gas station's view of the chain: block number, block timestamp, and average block time it is pricing from. Use when checking the gas station’s current fee tiers before setting a transaction fee.",
          0.01, "gas")
async def gas_station_block():
    data = await _get_json(GAS_STATION_BASE + "/v2")
    if isinstance(data, dict) and "error" in data:
        return data
    return {"block_number": data.get("blockNumber"),
            "block_timestamp": data.get("blockTimestamp"),
            "block_time_seconds": data.get("blockTime")}


@endpoint("/gas/estimate/transfer", "POL Transfer Cost Estimate",
          "Estimated cost of a plain POL transfer right now: gas estimate from RPC, priced at the current gas price, in POL and USD. Use when budgeting the current network cost of a transfer before preparing it.",
          0.01, "gas")
async def gas_estimate_transfer():
    est = await _rpc("eth_estimateGas", [{
        "from": "0x0000000000000000000000000000000000000001",
        "to": "0x0000000000000000000000000000000000000002",
        "value": "0x1"}])
    if isinstance(est, dict):
        return est
    gp = await _rpc("eth_gasPrice")
    units = _hex_int(est) or 0
    price_wei = _hex_int(gp) or 0
    cost_pol = units * price_wei / 1e18
    pol = await _pol_price_usd()
    usd = pol.get("usd") if isinstance(pol, dict) else None
    return {"gas_units": units, "gas_price_gwei": round(price_wei / 1e9, 3),
            "cost_pol": cost_pol,
            "cost_usd": round(cost_pol * usd, 6) if usd else None}


@endpoint("/gas/estimate/erc20-transfer", "ERC20 Transfer Cost Estimate",
          "Estimated cost of a USDC transfer on Polygon right now: eth_estimateGas on the transfer call, priced in POL and USD. Use when budgeting the current network cost of a token transfer before preparing it.",
          0.01, "gas")
async def gas_estimate_erc20():
    from polygon_lib import USDC
    data = _sel("transfer(address,uint256)") + _enc_addr(
        "0x0000000000000000000000000000000000000002") + _enc_uint(1000000)
    est = await _rpc("eth_estimateGas", [{
        "from": "0x63ab663eCdbd46c5E645C5160c04C154bb71cCfd",
        "to": USDC, "data": data}])
    if isinstance(est, dict):
        # estimate from a zero-balance sender can revert; report the
        # canonical ERC20 transfer cost instead of failing the call.
        units = 65000
        estimated = False
    else:
        units = _hex_int(est) or 0
        estimated = True
    gp = await _rpc("eth_gasPrice")
    price_wei = _hex_int(gp) or 0
    cost_pol = units * price_wei / 1e18
    pol = await _pol_price_usd()
    usd = pol.get("usd") if isinstance(pol, dict) else None
    return {"gas_units": units, "live_estimate": estimated,
            "gas_price_gwei": round(price_wei / 1e9, 3),
            "cost_pol": cost_pol,
            "cost_usd": round(cost_pol * usd, 6) if usd else None,
            "token": USDC}


@endpoint("/gas/cost", "Gas Cost Calculator",
          "Cost of an arbitrary gas amount at the current Bor gas price. Query: gas_units. Returns POL and USD cost. Use when calculating the network cost of a specified gas amount at current prices before preparing a transaction.",
          0.01, "gas")
async def gas_cost(gas_units: int):
    gp = await _rpc("eth_gasPrice")
    price_wei = _hex_int(gp) or 0
    cost_pol = int(gas_units) * price_wei / 1e18
    pol = await _pol_price_usd()
    usd = pol.get("usd") if isinstance(pol, dict) else None
    return {"gas_units": int(gas_units),
            "gas_price_gwei": round(price_wei / 1e9, 3),
            "cost_pol": cost_pol,
            "cost_usd": round(cost_pol * usd, 6) if usd else None,
            "pol_usd": usd}


@endpoint("/gas/oracle", "Gas Oracle Composite",
          "Gas oracle composite: official gas station tiers vs live RPC gas price vs fee-history medians, side by side with a spread check. Use when comparing several gas-price sources before choosing a fee setting.",
          0.02, "gas")
async def gas_oracle():
    station = await _get_json(GAS_STATION_BASE + "/v2")
    gp = await _rpc("eth_gasPrice")
    hist = await _rpc("eth_feeHistory", ["0x14", "latest", [50]])
    rpc_gwei = round((_hex_int(gp) or 0) / 1e9, 3)
    station_fast = None
    if isinstance(station, dict) and "error" not in station:
        station_fast = (station.get("fast") or {}).get("maxFee")
    median_reward = None
    if isinstance(hist, dict) and hist.get("reward"):
        rewards = sorted(_hex_int(r[0]) or 0 for r in hist["reward"])
        median_reward = round(rewards[len(rewards) // 2] / 1e9, 3)
    return {"rpc_gas_price_gwei": rpc_gwei,
            "station_fast_max_fee_gwei": station_fast,
            "station_base_fee_gwei": station.get("estimatedBaseFee") if isinstance(station, dict) else None,
            "fee_history_median_priority_gwei": median_reward,
            "sources": ["bor RPC", "gasstation.polygon.technology", "eth_feeHistory"]}


# ===== staking / validators / checkpoints (22) =====

async def _bor_validators():
    # This Bor build rejects ANY argument ("too many arguments,
    # want at most 0") — the current set is the only view it serves.
    return await _rpc("bor_getCurrentValidators", [])


@endpoint("/staking/validators", "Bor Validator Set",
          "The current Bor validator set from the reference node (bor_getCurrentValidators): signer addresses and voting power for every validator. Use when reviewing validator or staking state before selecting a pool, validator, or checkpoint for a detailed lookup.",
          0.02, "staking")
async def staking_validators():
    vals = await _bor_validators()
    if isinstance(vals, dict):
        return vals
    total = sum(int(v.get("power", 0)) for v in vals)
    return {"count": len(vals), "total_power": str(total),
            "total_power_pol": total / 1e18,
            "validators": vals}


@endpoint("/staking/validators/count", "Validator Count",
          "Validator count and total voting power of the current Bor validator set. Use when counting validators or stake positions before a detailed staking review.",
          0.01, "staking")
async def staking_validators_count():
    vals = await _bor_validators()
    if isinstance(vals, dict):
        return vals
    total = sum(int(v.get("power", 0)) for v in vals)
    return {"count": len(vals), "total_power": str(total),
            "total_power_pol": total / 1e18}


@endpoint("/staking/proposer", "Current Block Proposer",
          "The current Bor block proposer signer (bor_getCurrentProposer) with its voting power from the validator set. Use when identifying the current block proposer or validator set proposer for a chain-state check.",
          0.01, "staking")
async def staking_proposer():
    prop = await _rpc("bor_getCurrentProposer")
    if isinstance(prop, dict):
        return prop
    vals = await _bor_validators()
    entry = None
    if isinstance(vals, list):
        entry = next((v for v in vals
                      if v.get("signer", "").lower() == str(prop).lower()), None)
    return {"proposer": prop, "validator": entry}


@endpoint("/staking/validator/{signer}", "Validator by Signer",
          "One Bor validator by signer address: voting power and proposer priority from the current set. Path: signer. Use when reviewing validator or staking state before selecting a pool, validator, or checkpoint for a detailed lookup.",
          0.01, "staking")
async def staking_validator(signer: str):
    vals = await _bor_validators()
    if isinstance(vals, dict):
        return vals
    entry = next((v for v in vals
                  if v.get("signer", "").lower() == signer.lower()), None)
    if entry is None:
        return {"error": "signer not in the current validator set",
                "signer": signer}
    total = sum(int(v.get("power", 0)) for v in vals)
    return {**entry, "power_pol": int(entry.get("power", 0)) / 1e18,
            "power_share_pct": round(100 * int(entry.get("power", 0)) / total, 3) if total else None}


@endpoint("/staking/validators/top", "Top Validators by Power",
          "The top Bor validators by voting power. Query: count (default 10, max 50). Use when screening validators by stake or another reported ranking before a detailed review.",
          0.01, "staking")
async def staking_validators_top(count: int = 10):
    count = max(1, min(int(count), 50))
    vals = await _bor_validators()
    if isinstance(vals, dict):
        return vals
    ranked = sorted(vals, key=lambda v: int(v.get("power", 0)), reverse=True)
    return {"count": len(ranked[:count]),
            "validators": [{**v, "power_pol": int(v.get("power", 0)) / 1e18}
                           for v in ranked[:count]]}


@endpoint("/staking/api/validators", "Staking API Validators",
          "Validator list from the official Polygon staking API: names, signer/owner addresses, commission, activation status (trimmed). Use when reviewing validator or staking state before selecting a pool, validator, or checkpoint for a detailed lookup.",
          0.02, "staking")
async def staking_api_validators():
    data = await _cached("staking_api_validators", 300, lambda: _get_json(
        STAKING_API_BASE + "/api/v2/validators", params={"limit": 200}))
    rows = data.get("result") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return data if isinstance(data, dict) else {"error": "staking API unavailable"}
    trimmed = [{"id": r.get("id"), "name": r.get("name"),
                "signer": r.get("signer"), "owner": r.get("owner"),
                "commission_percent": r.get("commissionPercent"),
                "activation_status": r.get("activationStatus"),
                "status": r.get("status"),
                "total_stake": r.get("totalStake"),
                "self_stake": r.get("selfStake"),
                "delegators_count": r.get("delegatorsCount")}
               for r in rows]
    return {"count": len(trimmed), "validators": trimmed}


@endpoint("/staking/api/validator/{validator_id}", "Staking API Validator Detail",
          "One validator from the official Polygon staking API by its numeric ID. Path: validator_id. Use when reviewing validator or staking state before selecting a pool, validator, or checkpoint for a detailed lookup.",
          0.01, "staking")
async def staking_api_validator(validator_id: int):
    data = await _cached("staking_api_validators", 300, lambda: _get_json(
        STAKING_API_BASE + "/api/v2/validators", params={"limit": 200}))
    rows = data.get("result") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return {"error": "staking API unavailable"}
    row = next((r for r in rows if r.get("id") == validator_id), None)
    if row is None:
        return {"error": "validator id not found", "validator_id": validator_id}
    keep = ["id", "name", "description", "signer", "owner",
            "commissionPercent", "activationStatus", "status",
            "totalStake", "selfStake", "delegatorsCount",
            "contractAddress", "performanceIndex", "uptimePercent"]
    return {k: row.get(k) for k in keep if k in row}


@endpoint("/staking/api/validators/active", "Active Validators (Staking API)",
          "Validators the official staking API marks active, with count and combined listed stake. Use when screening currently active validators before selecting one for a detailed review.",
          0.01, "staking")
async def staking_api_validators_active():
    data = await _cached("staking_api_validators", 300, lambda: _get_json(
        STAKING_API_BASE + "/api/v2/validators", params={"limit": 200}))
    rows = data.get("result") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return {"error": "staking API unavailable"}
    active = [r for r in rows if str(r.get("status", "")).lower() == "active"
              or str(r.get("activationStatus", "")).lower() == "active"]
    return {"listed": len(rows), "active": len(active),
            "validators": [{"id": r.get("id"), "name": r.get("name"),
                            "signer": r.get("signer"),
                            "total_stake": r.get("totalStake")}
                           for r in active]}


@endpoint("/staking/checkpoint/latest", "Latest Checkpoint",
          "The latest Heimdall checkpoint submitted to Ethereum: id, proposer, Bor block range, root hash, timestamp. Use when verifying checkpoint progress or finality for a point in Polygon’s history.",
          0.01, "staking")
async def staking_checkpoint_latest():
    data = await _get_json(HEIMDALL_BASE + "/checkpoints/latest")
    return data.get("checkpoint") if isinstance(data, dict) and data.get("checkpoint") else data


@endpoint("/staking/checkpoint/{checkpoint_id}", "Checkpoint by ID",
          "A Heimdall checkpoint by ID: proposer, Bor block range, root hash, timestamp. Path: checkpoint_id. Use when verifying checkpoint progress or finality for a point in Polygon’s history.",
          0.01, "staking")
async def staking_checkpoint(checkpoint_id: int):
    data = await _get_json(HEIMDALL_BASE + f"/checkpoints/{checkpoint_id}")
    return data.get("checkpoint") if isinstance(data, dict) and data.get("checkpoint") else data


@endpoint("/staking/checkpoints/recent", "Recent Checkpoints",
          "The four most recent Heimdall checkpoints (latest plus the three before it). Use when verifying checkpoint progress or finality for a point in Polygon’s history.",
          0.01, "staking")
async def staking_checkpoints_recent():
    latest = await _get_json(HEIMDALL_BASE + "/checkpoints/latest")
    cp = latest.get("checkpoint") if isinstance(latest, dict) else None
    if not cp:
        return {"error": "could not read latest checkpoint"}
    top = int(cp.get("id", 0))
    out = [cp]
    for cid in range(top - 1, top - 4, -1):
        d = await _get_json(HEIMDALL_BASE + f"/checkpoints/{cid}")
        if isinstance(d, dict) and d.get("checkpoint"):
            out.append(d["checkpoint"])
    return {"count": len(out), "checkpoints": out}


@endpoint("/staking/checkpoint/status", "Checkpoint Status",
          "Checkpoint freshness: latest checkpoint id and end block vs the live Bor tip — blocks and approximate minutes behind. Use when checking how current checkpoint finality is relative to the live chain tip.",
          0.01, "staking")
async def staking_checkpoint_status():
    latest = await _latest_block_number()
    data = await _get_json(HEIMDALL_BASE + "/checkpoints/latest")
    cp = data.get("checkpoint") if isinstance(data, dict) else None
    if latest is None or not cp:
        return {"error": "could not read bor tip or latest checkpoint"}
    end_block = int(cp.get("end_block", 0))
    gap = latest - end_block
    return {"bor_tip": latest, "checkpoint_id": cp.get("id"),
            "checkpoint_end_block": end_block, "gap_blocks": gap,
            "gap_minutes_approx": round(gap * 2.1 / 60, 1),
            "checkpoint_timestamp": int(cp.get("timestamp", 0))}


@endpoint("/staking/milestone/latest", "Latest Milestone",
          "The latest Heimdall milestone (fast finality): proposer, Bor block range, hash, milestone id. Use when verifying milestone finality for a point in Polygon’s history.",
          0.01, "staking")
async def staking_milestone_latest():
    data = await _get_json(HEIMDALL_BASE + "/milestones/latest")
    return data.get("milestone") if isinstance(data, dict) and data.get("milestone") else data


@endpoint("/staking/milestone/{number}", "Milestone by Number",
          "A Heimdall milestone by its number: proposer, Bor block range, hash. Path: number. Use when verifying milestone finality for a point in Polygon’s history.",
          0.01, "staking")
async def staking_milestone(number: int):
    data = await _get_json(HEIMDALL_BASE + f"/milestones/{number}")
    return data.get("milestone") if isinstance(data, dict) and data.get("milestone") else data


@endpoint("/staking/heimdall/status", "Heimdall Finality Status",
          "Heimdall finality status: latest milestone and checkpoint ranges against the live Bor tip — how many blocks sit outside each finality layer. Use when reviewing validator or staking state before selecting a pool, validator, or checkpoint for a detailed lookup.",
          0.01, "staking")
async def staking_heimdall_status():
    latest = await _latest_block_number()
    ck = await _get_json(HEIMDALL_BASE + "/checkpoints/latest")
    ms = await _get_json(HEIMDALL_BASE + "/milestones/latest")
    cp = ck.get("checkpoint") if isinstance(ck, dict) else None
    ml = ms.get("milestone") if isinstance(ms, dict) else None
    if latest is None or not cp or not ml:
        return {"error": "could not read bor tip, checkpoint or milestone"}
    return {"bor_tip": latest,
            "milestone_end_block": int(ml.get("end_block", 0)),
            "blocks_since_milestone": latest - int(ml.get("end_block", 0)),
            "checkpoint_end_block": int(cp.get("end_block", 0)),
            "blocks_since_checkpoint": latest - int(cp.get("end_block", 0)),
            "latest_milestone": ml, "latest_checkpoint": cp}


@endpoint("/staking/root-hash", "Checkpoint Root Hash",
          "The Bor state-sync root hash for a block range (bor_getRootHash) — the value checkpoints commit to Ethereum. Query: start, end. Use when verifying the staking root hash reported for the validator set.",
          0.01, "staking")
async def staking_root_hash(start: int, end: int):
    h = await _rpc("bor_getRootHash", [int(start), int(end)])
    if isinstance(h, dict):
        return h
    return {"start_block": int(start), "end_block": int(end),
            "root_hash": h}


@endpoint("/staking/stake-manager/validator-count", "StakeManager Validator Count",
          "Validator set size in the StakeManager contract on Ethereum mainnet (currentValidatorSetSize) — POL staking lives on Ethereum. Use when counting validators or stake positions before a detailed staking review.",
          0.01, "staking")
async def staking_sm_validator_count():
    raw = await _sm_call("currentValidatorSetSize()")
    if isinstance(raw, dict):
        return raw
    return {"validator_set_size": _dec_uint(raw),
            "contract": STAKE_MANAGER, "chain": "Ethereum mainnet"}


@endpoint("/staking/stake-manager/epoch", "StakeManager Epoch",
          "The current staking epoch in the StakeManager contract on Ethereum mainnet (epoch()). Use when inspecting chain timing, blocks, or ledgers before selecting a narrower lookup.",
          0.01, "staking")
async def staking_sm_epoch():
    raw = await _sm_call("epoch()")
    if isinstance(raw, dict):
        return raw
    return {"epoch": _dec_uint(raw), "contract": STAKE_MANAGER,
            "chain": "Ethereum mainnet"}


@endpoint("/staking/stake-manager/state", "StakeManager State",
          "StakeManager composite from Ethereum mainnet: validator set size, current epoch, and the Ethereum block the read was taken at. Use when taking a staking-system snapshot before drilling into an individual validator or checkpoint.",
          0.01, "staking")
async def staking_sm_state():
    size = await _sm_call("currentValidatorSetSize()")
    epoch = await _sm_call("epoch()")
    bn = await _rpc("eth_blockNumber", [], urls=_ETH_URLS)
    return {"validator_set_size": _dec_uint(size) if isinstance(size, str) else None,
            "epoch": _dec_uint(epoch) if isinstance(epoch, str) else None,
            "ethereum_block": _hex_int(bn),
            "contract": STAKE_MANAGER, "chain": "Ethereum mainnet"}


@endpoint("/staking/power/total", "Total Staked Power",
          "Total voting power of the Bor validator set — equal to total POL staked (power is stake-denominated), with the POL conversion. Use when checking total staking power before assessing validator distribution.",
          0.01, "staking")
async def staking_power_total():
    vals = await _bor_validators()
    if isinstance(vals, dict):
        return vals
    total = sum(int(v.get("power", 0)) for v in vals)
    return {"validators": len(vals), "total_power_raw": str(total),
            "total_staked_pol": total / 1e18}


@endpoint("/staking/delegation/overview", "Delegation Overview",
          "Aggregate delegation stats from the official staking API: validator count, total stake, total delegated stake, average commission, delegation-enabled count. Use when taking a staking-system snapshot before drilling into an individual validator or checkpoint.",
          0.01, "staking")
async def staking_delegation_overview():
    data = await _cached("staking_api_validators_all", 300,
                         lambda: _get_json(
                             STAKING_API_BASE + "/api/v2/validators",
                             params={"limit": 200}))
    rows = data.get("result") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return data if isinstance(data, dict) else {"error": "staking API unavailable"}
    total_stake = sum(float(r.get("totalStaked") or 0) for r in rows)
    self_stake = sum(float(r.get("selfStake") or 0) for r in rows)
    commissions = [float(r["commissionPercent"]) for r in rows
                   if r.get("commissionPercent") is not None]
    return {"validators": len(rows),
            "total_stake_raw": str(int(total_stake)),
            "self_stake_raw": str(int(self_stake)),
            "delegated_stake_raw": str(int(total_stake - self_stake)),
            "delegation_enabled": sum(1 for r in rows
                                      if r.get("delegationEnabled")),
            "avg_commission_percent": (round(sum(commissions) / len(commissions), 2)
                                       if commissions else None)}


@endpoint("/staking/summary", "Staking Summary",
          "Staking composite: Bor validator count and total staked POL, current proposer, latest checkpoint and milestone, StakeManager epoch on Ethereum. Use when taking a staking-system snapshot before drilling into an individual validator or checkpoint.",
          0.05, "staking")
async def staking_summary():
    vals = await _bor_validators()
    prop = await _rpc("bor_getCurrentProposer")
    ck = await _get_json(HEIMDALL_BASE + "/checkpoints/latest")
    ms = await _get_json(HEIMDALL_BASE + "/milestones/latest")
    total = (sum(int(v.get("power", 0)) for v in vals)
             if isinstance(vals, list) else None)
    return {
        "validators": len(vals) if isinstance(vals, list) else None,
        "total_staked_pol": (total / 1e18) if total is not None else None,
        "current_proposer": prop if isinstance(prop, str) else None,
        "latest_checkpoint": ck.get("checkpoint") if isinstance(ck, dict) else None,
        "latest_milestone": ms.get("milestone") if isinstance(ms, dict) else None,
    }


# ===== bridges (12) =====

async def _llama_protocols():
    return await _cached("llama_protocols", 600, lambda: _get_json(
        LLAMA_BASE + "/protocols"))


async def _bridge_protocols():
    data = await _llama_protocols()
    if not isinstance(data, list):
        return data
    out = []
    for p in data:
        if (p.get("category") or "").lower() != "bridge":
            continue
        tvl = (p.get("chainTvls") or {}).get("Polygon")
        if tvl:
            out.append({"name": p.get("name"), "slug": p.get("slug"),
                        "symbol": p.get("symbol"),
                        "polygon_tvl_usd": tvl,
                        "total_tvl_usd": p.get("tvl"),
                        "chains": p.get("chains")})
    out.sort(key=lambda x: x["polygon_tvl_usd"], reverse=True)
    return out


@endpoint("/bridges/protocols", "Bridge Protocols on Polygon",
          "Bridge protocols holding TVL on Polygon (DeFiLlama protocol index, category=Bridge, Polygon chain TVL), largest first. Use when screening bridge protocols before selecting one for a detailed review.",
          0.02, "bridges")
async def bridges_protocols():
    rows = await _bridge_protocols()
    if isinstance(rows, dict):
        return rows
    return {"count": len(rows), "protocols": rows[:50]}


@endpoint("/bridges/protocol/{slug}", "Bridge Protocol Detail",
          "One bridge protocol's detail from DeFiLlama with its Polygon TVL section and recent Polygon TVL history. Path: slug. Use when reviewing how bridge protocol's detail changed over time rather than relying on a current snapshot.",
          0.02, "bridges")
async def bridges_protocol(slug: str):
    data = await _get_json(LLAMA_BASE + f"/protocol/{slug}")
    if not isinstance(data, dict) or "error" in data:
        return data
    ct = data.get("currentChainTvls") or {}
    hist = ((data.get("chainTvls") or {}).get("Polygon") or {}).get("tvl") or []
    return {"name": data.get("name"), "slug": slug,
            "description": data.get("description"),
            "url": data.get("url"),
            "polygon_tvl_usd": ct.get("Polygon"),
            "total_tvl_usd": ct.get("total"),
            "polygon_tvl_history_tail": hist[-14:],
            "chains": list(ct.keys())}


@endpoint("/bridges/tvl", "Total Bridge TVL on Polygon",
          "Combined Polygon TVL across all bridge protocols in the DeFiLlama index, with the protocol count. Use when comparing bridge value locked on Polygon before a protocol-level review.",
          0.01, "bridges")
async def bridges_tvl():
    rows = await _bridge_protocols()
    if isinstance(rows, dict):
        return rows
    return {"protocols": len(rows),
            "total_polygon_bridge_tvl_usd": round(
                sum(r["polygon_tvl_usd"] for r in rows), 2),
            "largest": rows[0] if rows else None}


@endpoint("/bridges/top", "Top Bridges on Polygon",
          "The top 10 bridge protocols by Polygon TVL (DeFiLlama index). Use when screening bridge protocols before selecting one for a detailed review.",
          0.01, "bridges")
async def bridges_top():
    rows = await _bridge_protocols()
    if isinstance(rows, dict):
        return rows
    return {"count": min(10, len(rows)), "protocols": rows[:10]}


@endpoint("/bridges/pos/mapped-token", "PoS Bridge Mapped Token",
          "PoS bridge token mapping: the Polygon child token for an Ethereum root token, read from ChildChainManager.rootToChildToken. Query: root_token. Use when resolving the Polygon child-token mapping for a root token before a bridge-related lookup.",
          0.01, "bridges")
async def bridges_pos_mapped(root_token: str):
    raw = await _eth_call(CHILD_CHAIN_MANAGER,
                          _sel("rootToChildToken(address)")
                          + _enc_addr(root_token))
    if isinstance(raw, dict):
        return raw
    child = _dec_addr(raw)
    zero = "0x0000000000000000000000000000000000000000"
    return {"root_token": root_token, "child_token": child,
            "is_mapped": child.lower() != zero,
            "manager": CHILD_CHAIN_MANAGER}


@endpoint("/bridges/pos/child-token", "PoS Bridge Root Token",
          "PoS bridge reverse mapping: the Ethereum root token for a Polygon child token, read from ChildChainManager.childToRootToken. Query: child_token. Use when resolving the Polygon child-token mapping for a root token before a bridge-related lookup.",
          0.01, "bridges")
async def bridges_pos_child(child_token: str):
    raw = await _eth_call(CHILD_CHAIN_MANAGER,
                          _sel("childToRootToken(address)")
                          + _enc_addr(child_token))
    if isinstance(raw, dict):
        return raw
    root = _dec_addr(raw)
    zero = "0x0000000000000000000000000000000000000000"
    return {"child_token": child_token, "root_token": root,
            "is_mapped": root.lower() != zero,
            "manager": CHILD_CHAIN_MANAGER}


@endpoint("/bridges/pos/is-mapped", "PoS Bridge Mapping Check",
          "Whether an Ethereum token is mapped on the PoS bridge (ChildChainManager mapping exists). Query: root_token. Use when verifying whether a root token has a mapped child token before preparing a bridge-related lookup.",
          0.01, "bridges")
async def bridges_pos_is_mapped(root_token: str):
    raw = await _eth_call(CHILD_CHAIN_MANAGER,
                          _sel("rootToChildToken(address)")
                          + _enc_addr(root_token))
    if isinstance(raw, dict):
        return raw
    child = _dec_addr(raw)
    return {"root_token": root_token,
            "is_mapped": child.lower() != "0x0000000000000000000000000000000000000000",
            "child_token": child}


@endpoint("/bridges/pos/state-syncs", "Recent State Syncs (Deposits)",
          "Recent StateSynced events from the StateSender system contract — each one is a deposit or cross-chain message landing on Polygon. Query: blocks (default 50, max 100). Use when tracing state-sync records associated with Polygon bridge activity.",
          0.02, "bridges")
async def bridges_pos_state_syncs(blocks: int = 50):
    blocks = max(1, min(int(blocks), 100))
    latest = await _latest_block_number()
    if latest is None:
        return {"error": "could not read latest block"}
    logs = await _rpc("eth_getLogs", [{
        "fromBlock": hex(latest - blocks), "toBlock": hex(latest),
        "address": STATE_SENDER, "topics": [_STATE_SYNCED_TOPIC]}])
    if isinstance(logs, dict):
        return logs
    items = [{"block_number": _hex_int(l.get("blockNumber")),
              "tx_hash": l.get("transactionHash"),
              "sync_id": _hex_int((l.get("topics") or [None, "0x0"])[1])}
             for l in logs[:50]]
    return {"contract": STATE_SENDER, "from_block": latest - blocks,
            "to_block": latest, "state_syncs": len(logs), "recent": items,
            "truncated": len(logs) > 50}


@endpoint("/bridges/pos/withdraw-events", "Recent Withdrawal Burns",
          "Recent burn transfers (to the zero address) of a PoS child token — withdrawals being initiated on Polygon. Query: token, blocks (default 50, max 100). Use when tracing withdrawal events in the Polygon bridge flow.",
          0.02, "bridges")
async def bridges_pos_withdrawals(token: str, blocks: int = 50):
    blocks = max(1, min(int(blocks), 100))
    latest = await _latest_block_number()
    if latest is None:
        return {"error": "could not read latest block"}
    zero_topic = "0x" + "0" * 64
    logs = await _rpc("eth_getLogs", [{
        "fromBlock": hex(latest - blocks), "toBlock": hex(latest),
        "address": token,
        "topics": [_TRANSFER_TOPIC, None, zero_topic]}])
    if isinstance(logs, dict):
        return logs
    total = sum(_hex_int(l.get("data")) or 0 for l in logs)
    return {"token": token, "from_block": latest - blocks,
            "to_block": latest, "burn_events": len(logs),
            "total_burned_raw": str(total),
            "recent": [{"block_number": _hex_int(l.get("blockNumber")),
                        "tx_hash": l.get("transactionHash"),
                        "value_raw": str(_hex_int(l.get("data")) or 0)}
                       for l in logs[:50]],
            "truncated": len(logs) > 50}


@endpoint("/bridges/pos/exit-status", "Withdrawal Exit Status",
          "Whether a withdrawal burned in a given Bor block can already be exited on Ethereum: the block must sit inside a submitted checkpoint. Query: block. Use when checking whether a Polygon PoS withdrawal has reached the stage reported by this endpoint before treating it as complete.",
          0.01, "bridges")
async def bridges_pos_exit_status(block: int):
    data = await _get_json(HEIMDALL_BASE + "/checkpoints/latest")
    cp = data.get("checkpoint") if isinstance(data, dict) else None
    if not cp:
        return {"error": "could not read latest checkpoint"}
    end_block = int(cp.get("end_block", 0))
    start_block = int(cp.get("start_block", 0))
    return {"block": int(block),
            "latest_checkpoint_id": cp.get("id"),
            "latest_checkpoint_range": [start_block, end_block],
            "checkpointed": int(block) <= end_block,
            "exit_ready": int(block) <= end_block,
            "note": "A burn is exitable on Ethereum once its block is "
                    "inside a submitted checkpoint (plus the "
                    "checkpoint's own Ethereum finality)."}


@endpoint("/bridges/pos/mappings/recent", "Recent Token Mappings",
          "Recent TokenMapped events from ChildChainManager — newly bridged tokens on the PoS bridge. Query: blocks (default 100, max 100). Use when resolving the Polygon child-token mapping for a root token before a bridge-related lookup.",
          0.02, "bridges")
async def bridges_pos_mappings_recent(blocks: int = 100):
    blocks = max(1, min(int(blocks), 100))
    latest = await _latest_block_number()
    if latest is None:
        return {"error": "could not read latest block"}
    logs = await _rpc("eth_getLogs", [{
        "fromBlock": hex(latest - blocks), "toBlock": hex(latest),
        "address": CHILD_CHAIN_MANAGER, "topics": [_TOKEN_MAPPED_TOPIC]}])
    if isinstance(logs, dict):
        return logs
    return {"manager": CHILD_CHAIN_MANAGER,
            "from_block": latest - blocks, "to_block": latest,
            "mapping_events": len(logs), "logs": logs[:50],
            "truncated": len(logs) > 50}


@endpoint("/bridges/summary", "Bridge Summary",
          "Bridge composite: total bridge-protocol TVL on Polygon, protocol count, latest checkpoint (withdrawal finality), and recent state-sync activity. Use when taking a bridge-activity snapshot before drilling into a protocol or token mapping.",
          0.05, "bridges")
async def bridges_summary():
    rows = await _bridge_protocols()
    ck = await _get_json(HEIMDALL_BASE + "/checkpoints/latest")
    total = (round(sum(r["polygon_tvl_usd"] for r in rows), 2)
             if isinstance(rows, list) else None)
    return {
        "bridge_protocols": len(rows) if isinstance(rows, list) else None,
        "total_polygon_bridge_tvl_usd": total,
        "top_bridges": rows[:5] if isinstance(rows, list) else None,
        "latest_checkpoint": ck.get("checkpoint") if isinstance(ck, dict) else None,
        "note": "bridges.llama.fi (per-bridge flow volumes) was down "
                "(HTTP 503) at build time; TVL figures are from the "
                "main DeFiLlama protocol index.",
    }
