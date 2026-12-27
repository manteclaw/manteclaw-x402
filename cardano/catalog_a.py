"""
Manteclaw x402 — Cardano catalog A: Cardano-native data via Koios.

80 premium endpoints: chain core, accounts & addresses, stake pools,
native assets, transactions, scripts and governance. Handlers are thin
async adapters over the keyless Koios REST API
(https://api.koios.rest/api/v1); list responses are length-capped and
single-row endpoints return the row directly.
"""
import hashlib
import time

from cardano_lib import (endpoint, _koios_get, _koios_post, _get_json,
                         _safe_err,
                         _first, USDM_ASSET, USDM_POLICY_ID,
                         USDM_ASSET_NAME_HEX)

_CAP = 100  # default list cap


def _cap_list(data, cap=_CAP):
    if isinstance(data, list):
        return {"count": len(data), "items": data[:cap],
                "truncated": len(data) > cap}
    return data


async def _latest_epoch_no():
    tip = await _koios_get("/tip")
    row = _first(tip)
    if isinstance(row, dict):
        return row.get("epoch_no")
    return None


# ===== chain core (16) =====

@endpoint('/cardano/tip', 'Cardano Chain Tip',
          'Latest Cardano chain tip from Koios: epoch, block height, absolute slot, hash, block time. Use when anchoring a workflow to the chain’s current block or ledger state.', 1.2)
async def cardano_tip():
    return _first(await _koios_get("/tip"))


@endpoint('/cardano/genesis', 'Cardano Genesis Parameters',
          'Cardano genesis parameters from Koios: network magic, epoch length, slot length, system start, active slots coefficient. Use when checking Cardano’s genesis parameters — network magic, epoch and slot length, system start, and active slots coefficient — before interpreting chain timing.', 1.2)
async def cardano_genesis():
    return _first(await _koios_get("/genesis"))


@endpoint('/cardano/epoch', 'Current Epoch Info',
          'Info for the current Cardano epoch from Koios: start/end times, block and transaction counts, total fees, active stake. Use when inspecting chain timing, blocks, or ledgers before selecting a narrower lookup.', 1.2)
async def cardano_epoch():
    ep = await _latest_epoch_no()
    if ep is None:
        return {"error": "could not resolve current epoch", "source": "koios/tip"}
    return _first(await _koios_get("/epoch_info", params={"_epoch_no": ep}))


@endpoint('/cardano/epoch/info', 'Epoch Info by Number',
          'Info for a specific Cardano epoch from Koios. Query: epoch. Use when reviewing the timing, activity, and stake figures recorded for an epoch.', 1.2)
async def cardano_epoch_info(epoch: int):
    return _first(await _koios_get("/epoch_info", params={"_epoch_no": epoch}))


@endpoint('/cardano/epoch/params', 'Epoch Protocol Parameters',
          'Protocol parameters in force for a Cardano epoch from Koios (fees, deposits, pool and governance parameters). Query: epoch (optional; default current). Use when checking the protocol parameters in force for an epoch before calculating fees or interpreting chain rules.', 2.0)
async def cardano_epoch_params(epoch: int = None):
    if epoch is None:
        epoch = await _latest_epoch_no()
    return _first(await _koios_get("/epoch_params", params={"_epoch_no": epoch}))


@endpoint('/cardano/epoch/block-protocol', 'Epoch Block Protocol Versions',
          'Block counts by protocol version for a Cardano epoch from Koios. Query: epoch (optional; default current). Use when checking which protocol versions produced blocks in an epoch.', 2.0)
async def cardano_epoch_block_protocol(epoch: int = None):
    params = {"_epoch_no": epoch} if epoch is not None else None
    return _cap_list(await _koios_get("/epoch_block_protocols", params=params))


@endpoint('/cardano/blocks', 'Latest Blocks',
          'The most recent Cardano blocks from Koios: height, hash, slot, epoch, transaction count, size, fees. Use when reviewing the most recent blocks before selecting one for a detailed lookup.', 1.2)
async def cardano_blocks():
    return _cap_list(await _koios_get("/blocks"), cap=25)


@endpoint('/cardano/block', 'Block Info',
          'Full info for one Cardano block from Koios. Query: hash (block hash). Use when inspecting chain timing, blocks, or ledgers before selecting a narrower lookup.', 1.2)
async def cardano_block(hash: str):
    return _first(await _koios_post("/block_info", {"_block_hashes": [hash]}))


@endpoint('/cardano/block/txs', 'Block Transactions',
          'Transaction hashes included in a Cardano block from Koios. Query: hash (block hash). Use when listing the transaction hashes recorded in a known Cardano block before fetching one in detail.', 2.0)
async def cardano_block_txs(hash: str):
    return _cap_list(await _koios_post("/block_txs", {"_block_hashes": [hash]}), cap=250)


@endpoint('/cardano/totals', 'Chain Totals (Current Epoch)',
          'Cardano chain totals for the current epoch from Koios: circulation, treasury, reserves, rewards, deposits. Use when taking an epoch-level snapshot of Cardano circulation, treasury, reserves, rewards, and deposits.', 1.2)
async def cardano_totals():
    ep = await _latest_epoch_no()
    if ep is None:
        return {"error": "could not resolve current epoch", "source": "koios/tip"}
    return _first(await _koios_get("/totals", params={"_epoch_no": ep}))


@endpoint('/cardano/totals/epoch', 'Chain Totals by Epoch',
          'Cardano chain totals for a specific epoch from Koios. Query: epoch. Use when inspecting chain timing, blocks, or ledgers before selecting a narrower lookup.', 1.2)
async def cardano_totals_epoch(epoch: int):
    return _first(await _koios_get("/totals", params={"_epoch_no": epoch}))


@endpoint('/cardano/treasury', 'Treasury & Reserves',
          'Cardano treasury, reserves, rewards pot and deposits for the current epoch, derived from Koios chain totals (lovelace and ADA). Use when checking the current Cardano treasury, reserves, rewards pot, and deposits.', 2.0)
async def cardano_treasury():
    ep = await _latest_epoch_no()
    row = _first(await _koios_get("/totals", params={"_epoch_no": ep}))
    if not isinstance(row, dict):
        return row
    out = {"epoch_no": row.get("epoch_no")}
    for k in ("circulation", "treasury", "reserves", "rewards", "deposits",
              "fees", "treasury_withdrawals_count"):
        v = row.get(k)
        if v is not None:
            try:
                out[k + "_lovelace"] = v
                out[k + "_ada"] = int(v) / 1_000_000
            except (TypeError, ValueError):
                out[k] = v
    return out


@endpoint('/cardano/supply', 'ADA Supply Breakdown',
          'ADA supply breakdown derived from Koios totals and epoch info: issued vs maximum 45B, treasury, reserves, rewards, deposits, staking share. Use when breaking down ADA supply — issued versus the 45B maximum, treasury, reserves, rewards, deposits, and staking share.', 2.0)
async def cardano_supply():
    ep = await _latest_epoch_no()
    totals = _first(await _koios_get("/totals", params={"_epoch_no": ep}))
    epoch = _first(await _koios_get("/epoch_info", params={"_epoch_no": ep}))
    if not isinstance(totals, dict):
        return totals
    def _i(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None
    reserves = _i(totals.get("reserves"))
    max_supply = 45_000_000_000_000_000  # 45B ADA in lovelace
    issued = (max_supply - reserves) if reserves is not None else None
    return {"epoch_no": ep,
            "max_supply_ada": 45_000_000_000,
            "issued_ada": issued / 1e6 if issued is not None else None,
            "pct_issued": round(issued / max_supply * 100, 4) if issued is not None else None,
            "circulation_ada": (_i(totals.get("circulation")) or 0) / 1e6,
            "treasury_ada": (_i(totals.get("treasury")) or 0) / 1e6,
            "reserves_ada": reserves / 1e6 if reserves is not None else None,
            "rewards_ada": (_i(totals.get("rewards")) or 0) / 1e6,
            "deposits_ada": (_i(totals.get("deposits")) or 0) / 1e6,
            "active_stake_ada": ((_i(epoch.get("active_stake")) or 0) / 1e6
                                 if isinstance(epoch, dict) else None)}


@endpoint('/cardano/clock', 'Cardano Chain Clock',
          'Cardano chain clock derived from Koios tip and genesis: current slot, epoch slot position, slot length, estimated time to epoch end. Use when translating the current Cardano tip into epoch position and estimated time to the epoch end.', 1.2)
async def cardano_clock():
    tip = _first(await _koios_get("/tip"))
    genesis = _first(await _koios_get("/genesis"))
    if not isinstance(tip, dict):
        return tip
    epoch_length = 432000
    slot_length = 1
    if isinstance(genesis, dict):
        epoch_length = genesis.get("epochLength") or epoch_length
        slot_length = genesis.get("slotLength") or slot_length
    epoch_slot = tip.get("epoch_slot")
    secs_left = None
    if epoch_slot is not None:
        secs_left = (epoch_length - epoch_slot) * slot_length
    return {"epoch_no": tip.get("epoch_no"), "abs_slot": tip.get("abs_slot"),
            "epoch_slot": epoch_slot, "epoch_length_slots": epoch_length,
            "slot_length_seconds": slot_length,
            "block_height": tip.get("block_height"),
            "block_time_unix": tip.get("block_time"),
            "seconds_to_epoch_end_est": secs_left}


@endpoint('/cardano/health', 'Cardano Data Health',
          'Health of the Cardano data path: Koios tip freshness (seconds behind wall clock) and the x402 facilitator supported-kinds response. Use when diagnosing whether the Cardano data path and payment facilitator are current before relying on their responses.', 1.2)
async def cardano_health():
    tip = _first(await _koios_get("/tip"))
    fac = await _get_json("https://x402.mainnet.cardanofoundation.org/supported")
    lag = None
    if isinstance(tip, dict) and tip.get("block_time"):
        lag = int(time.time()) - int(tip["block_time"])
    return {"koios_tip_block_time": tip.get("block_time") if isinstance(tip, dict) else None,
            "koios_lag_seconds": lag,
            "koios_epoch": tip.get("epoch_no") if isinstance(tip, dict) else None,
            "facilitator_supported": fac}


@endpoint('/cardano/protocol', 'Protocol Snapshot',
          'Combined Cardano protocol snapshot: genesis parameters plus the current epoch protocol parameters from Koios. Use when checking Cardano’s genesis and current protocol parameters together before interpreting fees or chain rules.', 2.0)
async def cardano_protocol():
    genesis = _first(await _koios_get("/genesis"))
    ep = await _latest_epoch_no()
    params = _first(await _koios_get("/epoch_params", params={"_epoch_no": ep}))
    return {"epoch_no": ep, "genesis": genesis, "protocol_params": params}


# ===== accounts & addresses (14) =====

@endpoint('/cardano/address', 'Address Info',
          'Info for a Cardano payment address from Koios: balance, UTxO count, stake address, first/last activity. Query: address. Use when building a current account or address profile before analysing its holdings, state, or activity.', 1.2)
async def cardano_address(address: str):
    return _first(await _koios_post("/address_info", {"_addresses": [address]}))


@endpoint('/cardano/address/txs', 'Address Transactions',
          'Transactions involving a Cardano payment address from Koios. Query: address. Use when tracing an account’s recent activity or locating a transaction involving it.', 2.0)
async def cardano_address_txs(address: str):
    return _cap_list(await _koios_post("/address_txs", {"_addresses": [address]}))


@endpoint('/cardano/address/assets', 'Address Assets',
          'Native assets held by a Cardano payment address from Koios. Query: address. Use when inspecting a native asset’s identity, supply, or activity before a detailed review.', 1.2)
async def cardano_address_assets(address: str):
    return _cap_list(await _koios_post("/address_assets", {"_addresses": [address]}))


@endpoint('/cardano/address/utxos', 'Address UTxOs',
          'Current UTxOs at a Cardano payment address from Koios, with values and datum/script references. Query: address. Use when inspecting the UTxOs available at an address or script before analysing how funds can be spent.', 2.0)
async def cardano_address_utxos(address: str):
    return _cap_list(await _koios_post("/address_utxos", {"_addresses": [address]}))


@endpoint('/cardano/account', 'Stake Account Info',
          'Info for a Cardano stake account from Koios: status, delegated pool, total rewards, withdrawals, stake balance. Query: account (stake address). Use when building a current account or address profile before analysing its holdings, state, or activity.', 1.2)
async def cardano_account(account: str):
    return _first(await _koios_post("/account_info", {"_stake_addresses": [account]}))


@endpoint('/cardano/account/txs', 'Stake Account Transactions',
          'Transactions involving a Cardano stake account from Koios. Query: account (stake address). Use when tracing an account’s recent activity or locating a transaction involving it.', 2.0)
async def cardano_account_txs(account: str):
    return _cap_list(await _koios_get("/account_txs", params={"_stake_address": account}))


@endpoint('/cardano/account/assets', 'Stake Account Assets',
          'Native assets held across a stake account\u2019s payment addresses from Koios. Query: account (stake address). Use when inspecting a native asset\u2019s identity, supply, or activity before a detailed review.', 1.2)
async def cardano_account_assets(account: str):
    return _cap_list(await _koios_post("/account_assets", {"_stake_addresses": [account]}))


@endpoint('/cardano/account/rewards', 'Stake Account Rewards',
          'Staking reward history for a Cardano stake account from Koios, by epoch and pool. Query: account (stake address). Use when reviewing how staking reward history for a Cardano stake account changed over time rather than relying on a current snapshot.', 2.0)
async def cardano_account_rewards(account: str):
    return _cap_list(await _koios_post("/account_rewards", {"_stake_addresses": [account]}))


@endpoint('/cardano/account/updates', 'Stake Account Updates',
          'Registration, delegation, withdrawal and MIR updates for a Cardano stake account from Koios. Query: account (stake address). Use when reviewing registration, delegation, or retirement updates for a stake account.', 2.0)
async def cardano_account_updates(account: str):
    return _cap_list(await _koios_post("/account_updates", {"_stake_addresses": [account]}))


@endpoint('/cardano/account/addresses', 'Stake Account Addresses',
          'Payment addresses controlled by a Cardano stake account from Koios. Query: account (stake address). Use when finding the payment addresses associated with a stake account.', 1.2)
async def cardano_account_addresses(account: str):
    return _cap_list(await _koios_post("/account_addresses", {"_stake_addresses": [account]}))


@endpoint('/cardano/account/list', 'Stake Account List',
          'A page of registered Cardano stake accounts from Koios. Use when screening stake accounts before selecting one for a detailed review.', 2.0)
async def cardano_account_list():
    return _cap_list(await _koios_get("/account_list"))


@endpoint('/cardano/credential/txs', 'Payment Credential Transactions',
          'Transactions involving a Cardano payment credential from Koios. Query: credential (payment key/script hash, hex). Use when tracing an account’s recent activity or locating a transaction involving it.', 2.0)
async def cardano_credential_txs(credential: str):
    return _cap_list(await _koios_post("/credential_txs", {"_payment_credentials": [credential]}))


@endpoint('/cardano/account/history', 'Stake Account History',
          'Combined reward and update history for a Cardano stake account from Koios. Query: account (stake address). Use when reviewing how combined reward and update history for a Cardano stake account changed over time rather than relying on a current snapshot.', 2.0)
async def cardano_account_history(account: str):
    rewards = await _koios_post("/account_rewards", {"_stake_addresses": [account]})
    updates = await _koios_post("/account_updates", {"_stake_addresses": [account]})
    return {"account": account,
            "rewards": _cap_list(rewards, cap=50),
            "updates": _cap_list(updates, cap=50)}


@endpoint('/cardano/address/full', 'Address Full Report',
          'Full report for a Cardano payment address from Koios: address info plus its stake account info when delegated. Query: address. Use when a combined address and stake-account report is needed instead of separate lookups.', 2.0)
async def cardano_address_full(address: str):
    info = _first(await _koios_post("/address_info", {"_addresses": [address]}))
    out = {"address_info": info}
    if isinstance(info, dict) and info.get("stake_address"):
        out["account_info"] = _first(await _koios_post(
            "/account_info", {"_stake_addresses": [info["stake_address"]]}))
    return out


# ===== stake pools (16) =====

@endpoint('/cardano/pools', 'Stake Pool List',
          'List of Cardano stake pools from Koios: pool ids, tickers, status, and pool parameters. Use when screening Cardano stake pools by ticker, status, or parameters before selecting one for a detailed review.', 2.0)
async def cardano_pools():
    return _cap_list(await _koios_get("/pool_list"), cap=250)


@endpoint('/cardano/pool', 'Stake Pool Info',
          'Full info for one Cardano stake pool from Koios: live stake, delegators, fees, pledge, owners, relays. Query: pool (bech32 pool id). Use when retrieving one Cardano stake pool’s full record — live stake, delegators, fees, pledge, owners, and relays — before a detailed pool review.', 1.2)
async def cardano_pool(pool: str):
    return _first(await _koios_post("/pool_info", {"_pool_bech32_ids": [pool]}))


@endpoint('/cardano/pool/delegators', 'Pool Delegators',
          'Live delegators of a Cardano stake pool from Koios, with each delegator\u2019s stake. Query: pool (bech32 pool id). Use when listing a Cardano stake pool\u2019s live delegators and their stake before assessing its delegation base.', 2.0)
async def cardano_pool_delegators(pool: str):
    return _cap_list(await _koios_get("/pool_delegators_list", params={"_pool_bech32": pool}))


@endpoint('/cardano/pool/blocks', 'Pool Blocks',
          'Blocks minted by a Cardano stake pool from Koios. Query: pool (bech32 pool id); optional epoch. Use when reviewing the blocks minted by a Cardano stake pool before assessing its production record.', 2.0)
async def cardano_pool_blocks(pool: str, epoch: int = None):
    params = {"_pool_bech32": pool}
    if epoch is not None:
        params["_epoch_no"] = epoch
    return _cap_list(await _koios_get("/pool_blocks", params=params))


@endpoint('/cardano/pool/history', 'Pool History',
          'Per-epoch history of a Cardano stake pool from Koios: active stake, delegator count, blocks, fees and rewards. Query: pool (bech32 pool id); optional epoch. Use when reviewing a Cardano stake pool’s per-epoch history — active stake, delegators, blocks, fees, and rewards — instead of a current snapshot.', 2.0)
async def cardano_pool_history(pool: str, epoch: int = None):
    params = {"_pool_bech32": pool}
    if epoch is not None:
        params["_epoch_no"] = epoch
    return _cap_list(await _koios_get("/pool_history", params=params))


@endpoint('/cardano/pool/updates', 'Pool Updates',
          'Registration and retirement updates for a Cardano stake pool from Koios. Query: pool (bech32 pool id). Use when checking a Cardano stake pool’s registration and retirement updates.', 1.2)
async def cardano_pool_updates(pool: str):
    return _cap_list(await _koios_get("/pool_updates", params={"_pool_bech32": pool}))


@endpoint('/cardano/pool/relays', 'Pool Relays',
          'Relay nodes of a Cardano stake pool from Koios. Query: pool (bech32 pool id). Use when checking the relay nodes of a Cardano stake pool.', 1.2)
async def cardano_pool_relays(pool: str):
    # Koios pool_relays() now returns one row per pool with a nested
    # relays array; filter to the requested pool and unwrap the array.
    rows = await _koios_get("/pool_relays",
                            params={"pool_id_bech32": f"eq.{pool}"})
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict) and row.get("pool_id_bech32") == pool:
                return _cap_list(row.get("relays") or [])
        return _cap_list([])
    return rows


@endpoint('/cardano/pool/metadata', 'Pool Metadata',
          'Off-chain metadata of a Cardano stake pool from Koios: name, ticker, description, homepage. Query: pool (bech32 pool id). Use when checking a Cardano stake pool’s off-chain metadata — name, ticker, description, and homepage — before presenting it.', 1.2)
async def cardano_pool_metadata(pool: str):
    return _cap_list(await _koios_post("/pool_metadata", {"_pool_bech32_ids": [pool]}))


@endpoint('/cardano/pools/registered', 'Registered Stake Pools',
          'Cardano stake pools with status registered, filtered from the Koios pool list. Use when screening Cardano stake pools with registered status before selecting one for a detailed review.', 2.0)
async def cardano_pools_registered():
    data = await _koios_get("/pool_list")
    if isinstance(data, list):
        rows = [r for r in data if isinstance(r, dict)
                and r.get("pool_status") == "registered"]
        return {"count": len(rows), "items": rows[:250], "truncated": len(rows) > 250}
    return data


@endpoint('/cardano/pools/retiring', 'Retiring & Retired Pools',
          'Cardano stake pools that are retiring or retired, filtered from the Koios pool list. Use when screening Cardano stake pools that are retiring or retired before relying on their current status.', 2.0)
async def cardano_pools_retiring():
    data = await _koios_get("/pool_list")
    if isinstance(data, list):
        rows = [r for r in data if isinstance(r, dict)
                and r.get("pool_status") in ("retiring", "retired")]
        return {"count": len(rows), "items": rows[:250], "truncated": len(rows) > 250}
    return data


@endpoint('/cardano/pool/saturation', 'Pool Saturation',
          'Saturation analysis for a Cardano stake pool: live stake vs the epoch\u2019s optimal pool size derived from Koios pool info and epoch parameters. Query: pool (bech32 pool id). Use when checking a Cardano stake pool\u2019s saturation against the epoch\u2019s optimal pool size before assessing further delegation.', 2.0)
async def cardano_pool_saturation(pool: str):
    info = _first(await _koios_post("/pool_info", {"_pool_bech32_ids": [pool]}))
    if not isinstance(info, dict):
        return info
    ep = await _latest_epoch_no()
    epoch = _first(await _koios_get("/epoch_info", params={"_epoch_no": ep}))
    params = _first(await _koios_get("/epoch_params", params={"_epoch_no": ep}))
    def _i(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None
    live = _i(info.get("live_stake"))
    active_stake = _i(epoch.get("active_stake")) if isinstance(epoch, dict) else None
    k = _i(params.get("pool_count")) if isinstance(params, dict) else None
    optimal = (active_stake // k) if (active_stake and k) else None
    return {"pool": pool, "epoch_no": ep,
            "live_stake_ada": live / 1e6 if live is not None else None,
            "active_stake_ada": active_stake / 1e6 if active_stake is not None else None,
            "optimal_pool_size_ada": optimal / 1e6 if optimal else None,
            "saturation": (round(live / optimal, 4)
                           if (live is not None and optimal) else None),
            "live_delegators": info.get("live_delegators")}


@endpoint('/cardano/pool/rewards', 'Pool Reward Summary',
          'Reward summary for a Cardano stake pool derived from its Koios epoch history: recent pool and member rewards, fees, and block counts. Query: pool (bech32 pool id). Use when reviewing a Cardano stake pool’s reward summary — recent pool and member rewards, fees, and block counts.', 2.0)
async def cardano_pool_rewards(pool: str):
    hist = await _koios_get("/pool_history", params={"_pool_bech32": pool})
    if not isinstance(hist, list):
        return hist
    rows = hist[:12]
    def _f(r, k):
        try:
            return float(r.get(k) or 0)
        except (TypeError, ValueError):
            return 0.0
    return {"pool": pool, "epochs_returned": len(rows),
            "history": rows,
            "recent_pool_rewards_ada": sum(_f(r, "pool_reward") for r in rows) / 1e6,
            "recent_member_rewards_ada": sum(_f(r, "member_reward") for r in rows) / 1e6,
            "recent_blocks": sum(int(_f(r, "block_cnt")) for r in rows)}


@endpoint('/cardano/pool/delegator-summary', 'Pool Delegator Summary',
          'Delegator summary for a Cardano stake pool derived from Koios: delegator count, total live stake, largest delegators. Query: pool (bech32 pool id). Use when summarising a Cardano stake pool’s delegators — count, total live stake, and largest delegators — before a delegation review.', 2.0)
async def cardano_pool_delegator_summary(pool: str):
    dels = await _koios_get("/pool_delegators_list", params={"_pool_bech32": pool})
    if not isinstance(dels, list):
        return dels
    def _amt(r):
        try:
            return int(r.get("amount") or 0)
        except (TypeError, ValueError):
            return 0
    total = sum(_amt(r) for r in dels)
    top = sorted(dels, key=_amt, reverse=True)[:10]
    return {"pool": pool, "delegator_count": len(dels),
            "total_live_stake_ada": total / 1e6,
            "top_delegators": [{"stake_address": r.get("stake_address"),
                                "amount_ada": _amt(r) / 1e6,
                                "share_pct": round(_amt(r) / total * 100, 3) if total else None}
                               for r in top]}


@endpoint('/cardano/stake/epoch-summary', 'Epoch Stake Summary',
          'Stake summary for the current Cardano epoch derived from Koios epoch info: active stake, pool count, stake distribution fields. Use when inspecting chain timing, blocks, or ledgers before selecting a narrower lookup.', 2.0)
async def cardano_stake_epoch_summary():
    ep = await _latest_epoch_no()
    epoch = _first(await _koios_get("/epoch_info", params={"_epoch_no": ep}))
    if not isinstance(epoch, dict):
        return epoch
    keys = ("epoch_no", "blk_count", "tx_count", "total_fees", "first_block_time",
            "last_block_time", "active_stake", "nonce")
    out = {k: epoch.get(k) for k in keys if k in epoch}
    try:
        out["active_stake_ada"] = int(epoch["active_stake"]) / 1e6
    except Exception:
        pass
    return out


@endpoint('/cardano/pool/votes', 'Pool Governance Votes',
          'Governance votes cast by a Cardano stake pool (as voter) from Koios. Query: pool (pool id, bech32 or hex). Use when reviewing the governance votes a Cardano stake pool has cast as a voter.', 2.0)
async def cardano_pool_votes(pool: str):
    return _cap_list(await _koios_get("/vote_list", params={"voter_id": f"eq.{pool}"}))


@endpoint('/cardano/pool/gov-participation', 'Pool Governance Participation',
          'Governance participation analysis for a Cardano stake pool: its votes vs the full proposal list from Koios. Query: pool (pool id). Use when measuring how a pool or group participated across the available governance proposals.', 4.0)
async def cardano_pool_gov_participation(pool: str):
    import asyncio as _aio
    votes, proposals = await _aio.gather(
        _koios_get("/vote_list", params={"voter_id": f"eq.{pool}"}),
        _koios_get("/proposal_list"))
    nv = len(votes) if isinstance(votes, list) else None
    np_ = len(proposals) if isinstance(proposals, list) else None
    return {"pool": pool, "votes_cast": nv, "proposals_listed": np_,
            "participation_ratio": (round(nv / np_, 4) if (nv is not None and np_) else None),
            "recent_votes": votes[:25] if isinstance(votes, list) else votes}


# ===== native assets (14) =====

@endpoint('/cardano/assets', 'Native Asset List',
          'A page of Cardano native assets from Koios: policy id, asset name, fingerprint, total supply, creation time. Use when inspecting a native asset’s identity, supply, or activity before a detailed review.', 2.0)
async def cardano_assets():
    return _cap_list(await _koios_get("/asset_list"), cap=250)


@endpoint('/cardano/asset', 'Native Asset Info',
          'Info for one Cardano native asset from Koios. Query: policy (policy id hex), name (asset name hex, optional). Use when inspecting a native asset’s identity, supply, or activity before a detailed review.', 1.2)
async def cardano_asset(policy: str, name: str = ""):
    return _first(await _koios_get("/asset_info", params={
        "_asset_policy": policy, "_asset_name": name}))


@endpoint('/cardano/asset/txs', 'Native Asset Transactions',
          'Transactions involving a Cardano native asset from Koios. Query: policy, name (optional). Use when tracing an asset’s transaction or minting history.', 2.0)
async def cardano_asset_txs(policy: str, name: str = ""):
    return _cap_list(await _koios_get("/asset_txs", params={
        "_asset_policy": policy, "_asset_name": name}))


@endpoint('/cardano/asset/addresses', 'Native Asset Holders',
          'Addresses holding a Cardano native asset from Koios, with quantities. Query: policy, name (optional). Use when finding addresses that hold an asset before analysing its distribution.', 2.0)
async def cardano_asset_addresses(policy: str, name: str = ""):
    return _cap_list(await _koios_get("/asset_addresses", params={
        "_asset_policy": policy, "_asset_name": name}))


@endpoint('/cardano/asset/policy', 'Asset Policy Info',
          'Summary of all assets under one Cardano policy id from Koios. Query: policy. Use when inventorying or summarising all assets issued under one policy ID.', 2.0)
async def cardano_asset_policy(policy: str):
    return _first(await _koios_get("/policy_asset_info", params={"_asset_policy": policy}))


@endpoint('/cardano/asset/history', 'Native Asset History',
          'Mint/burn history of a Cardano native asset from Koios. Query: policy, name (optional). Use when reviewing how mint/burn history of a Cardano native asset changed over time rather than relying on a current snapshot.', 2.0)
async def cardano_asset_history(policy: str, name: str = ""):
    return _cap_list(await _koios_get("/asset_history", params={
        "_asset_policy": policy, "_asset_name": name}))


@endpoint('/cardano/asset/summary', 'Native Asset Summary',
          'Summary for a Cardano native asset from Koios: total supply, holder count, transaction count. Query: policy, name (optional). Use when reviewing a token’s holder base before assessing distribution or concentration.', 1.2)
async def cardano_asset_summary(policy: str, name: str = ""):
    return _first(await _koios_post("/asset_summary", {
        "_asset_policy": policy, "_asset_name": name}))


@endpoint('/cardano/policy/assets', 'Policy Assets (Full)',
          'Full asset list and totals for one Cardano policy id from Koios. Query: policy. Use when inventorying or summarising all assets issued under one policy ID.', 2.0)
async def cardano_policy_assets(policy: str):
    return _first(await _koios_get("/policy_asset_info", params={"_asset_policy": policy}))


@endpoint('/cardano/token-registry', 'Token Registry Metadata',
          'Off-chain token registry metadata for a Cardano asset from tokens.cardano.org. Query: subject (policy id + asset name hex). Use when checking off-chain registry metadata for a Cardano asset before displaying or cataloguing it.', 1.2)
async def cardano_token_registry(subject: str):
    return await _get_json(f"https://tokens.cardano.org/metadata/{subject}")


# --- CIP-14 asset fingerprint (pure local computation) ---

_BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _bech32_polymod(values):
    chk = 1
    gen = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3]
    for v in values:
        b = chk >> 25
        chk = ((chk & 0x1ffffff) << 5) ^ v
        for i in range(5):
            if (b >> i) & 1:
                chk ^= gen[i]
    return chk


def _bech32_hrp_expand(hrp):
    return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]


def _convertbits(data, frombits, tobits, pad=True):
    acc, bits, ret = 0, 0, []
    maxv = (1 << tobits) - 1
    for value in data:
        acc = (acc << frombits) | value
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if pad and bits:
        ret.append((acc << (tobits - bits)) & maxv)
    return ret


def _asset_fingerprint(policy_hex: str, name_hex: str) -> str:
    raw = bytes.fromhex(policy_hex) + bytes.fromhex(name_hex or "")
    digest = hashlib.blake2b(raw, digest_size=20).digest()
    data = _convertbits(digest, 8, 5)
    values = _bech32_hrp_expand("asset") + data
    polymod = _bech32_polymod(values + [0, 0, 0, 0, 0, 0]) ^ 1
    checksum = [(polymod >> 5 * (5 - i)) & 31 for i in range(6)]
    return "asset" + "1" + "".join(_BECH32_CHARSET[d] for d in data + checksum)


@endpoint('/cardano/asset/fingerprint', 'Asset Fingerprint (CIP-14)',
          'CIP-14 asset fingerprint for a Cardano native asset, computed locally (blake2b-160 + bech32). Query: policy, name (optional). Use when deriving or checking a Cardano asset fingerprint before using it as an identifier.', 1.2)
async def cardano_asset_fingerprint(policy: str, name: str = ""):
    try:
        fp = _asset_fingerprint(policy, name)
    except Exception as e:
        return {"error": f"invalid policy/name hex: {_safe_err(e)}"}
    return {"policy_id": policy, "asset_name_hex": name,
            "unit": policy + name, "fingerprint": fp, "standard": "CIP-14"}


@endpoint('/cardano/asset/mint-history', 'Asset Mint/Burn History',
          'Mint and burn events only, filtered from a Cardano native asset\u2019s Koios history. Query: policy, name (optional). Use when reviewing how mint and burn events only, filtered from a Cardano native asset\u2019s Koios history changed over time rather than relying on a current snapshot.', 2.0)
async def cardano_asset_mint_history(policy: str, name: str = ""):
    hist = await _koios_get("/asset_history", params={
        "_asset_policy": policy, "_asset_name": name})
    if isinstance(hist, list):
        rows = [r for r in hist if isinstance(r, dict)
                and str(r.get("quantity") or "0") not in ("0",)]
        return {"count": len(rows), "items": rows[:100], "truncated": len(rows) > 100}
    return hist


@endpoint('/cardano/usdm', 'USDM Asset Info',
          'On-chain info for USDM (Moneta), the Cardano stablecoin accepted by this service, from Koios. Use when checking on-chain information for USDM, the Cardano stablecoin accepted by this service.', 1.2)
async def cardano_usdm():
    return _first(await _koios_get("/asset_info", params={
        "_asset_policy": USDM_POLICY_ID, "_asset_name": USDM_ASSET_NAME_HEX}))


@endpoint('/cardano/usdm/supply', 'USDM Supply Summary',
          'Supply and holder summary for USDM from Koios. Use when reviewing a token’s holder base before assessing distribution or concentration.', 1.2)
async def cardano_usdm_supply():
    return _first(await _koios_post("/asset_summary", {
        "_asset_policy": USDM_POLICY_ID, "_asset_name": USDM_ASSET_NAME_HEX}))


@endpoint('/cardano/usdm/history', 'USDM Mint/Burn History',
          'Mint/burn history of USDM from Koios. Use when reviewing how mint/burn history of USDM changed over time rather than relying on a current snapshot.', 2.0)
async def cardano_usdm_history():
    return _cap_list(await _koios_get("/asset_history", params={
        "_asset_policy": USDM_POLICY_ID, "_asset_name": USDM_ASSET_NAME_HEX}))


# ===== transactions, scripts & governance (20) =====

@endpoint('/cardano/tx', 'Transaction Info',
          'Full info for a Cardano transaction from Koios: inputs, outputs, fees, certificates, withdrawals, metadata. Query: tx (transaction hash). Use when retrieving one Cardano transaction by hash before analysing its inputs, outputs, or status.', 1.2)
async def cardano_tx(tx: str):
    return _first(await _koios_post("/tx_info", {"_tx_hashes": [tx]}))


@endpoint('/cardano/tx/status', 'Transaction Status',
          'Confirmation status of a Cardano transaction from Koios. Query: tx (transaction hash). Use when checking the confirmation status of a Cardano transaction.', 1.2)
async def cardano_tx_status(tx: str):
    return _first(await _koios_post("/tx_status", {"_tx_hashes": [tx]}))


@endpoint('/cardano/tx/utxos', 'Transaction UTxOs',
          'Inputs and outputs of a Cardano transaction from Koios. Query: tx (transaction hash). Use when inspecting the inputs and outputs of a Cardano transaction before analysing its value flow.', 2.0)
async def cardano_tx_utxos(tx: str):
    return _first(await _koios_post("/tx_utxos", {"_tx_hashes": [tx]}))


@endpoint('/cardano/tx/metalabels', 'Transactions by Metadata Label',
          'Cardano transactions carrying a given metadata label from Koios. Query: label (metadata label integer). Use when finding Cardano transactions that carry a given metadata label.', 2.0)
async def cardano_tx_metalabels(label: int):
    return _cap_list(await _koios_get("/tx_by_metalabel", params={"_label": label}))


@endpoint('/cardano/tx/full', 'Transaction Full Report',
          'Full transaction report from Koios: info, UTxOs and confirmation status combined. Query: tx (transaction hash). Use when a full Cardano transaction report is needed instead of separate status and UTxO lookups.', 2.0)
async def cardano_tx_full(tx: str):
    import asyncio as _aio
    info, utxos, status = await _aio.gather(
        _koios_post("/tx_info", {"_tx_hashes": [tx]}),
        _koios_post("/tx_utxos", {"_tx_hashes": [tx]}),
        _koios_post("/tx_status", {"_tx_hashes": [tx]}))
    return {"tx_hash": tx, "info": _first(info), "utxos": _first(utxos),
            "status": _first(status)}


@endpoint('/cardano/scripts', 'Script List',
          'List of Cardano scripts (native and Plutus) from Koios: script hashes, types, sizes. Use when identifying or reviewing a script or datum before referencing it in a transaction analysis.', 2.0)
async def cardano_scripts():
    # Koios split script_list into native_script_list + plutus_script_list.
    import asyncio as _aio
    native, plutus = await _aio.gather(_koios_get("/native_script_list"),
                                       _koios_get("/plutus_script_list"))
    parts = [p for p in (native, plutus) if isinstance(p, list)]
    if not parts:
        return native if isinstance(native, dict) else plutus
    return _cap_list([r for part in parts for r in part], cap=250)


@endpoint('/cardano/script', 'Script Info',
          'Info for one Cardano script from Koios: type, serialized size, creation transaction. Query: hash (script hash). Use when identifying or reviewing a script or datum before referencing it in a transaction analysis.', 1.2)
async def cardano_script(hash: str):
    return _first(await _koios_post("/script_info", {"_script_hashes": [hash]}))


@endpoint('/cardano/script/redeemers', 'Script Redeemers',
          'Redeemers used with a Cardano script from Koios. Query: hash (script hash). Use when finding redeemers associated with a Cardano script before analysing its use.', 2.0)
async def cardano_script_redeemers(hash: str):
    return _cap_list(await _koios_get("/script_redeemers", params={"_script_hash": hash}))


@endpoint('/cardano/script/utxos', 'Script UTxOs',
          'UTxOs locked at a Cardano script address from Koios. Query: hash (script hash). Use when finding UTxOs held at a script address before analysing how they can be spent.', 2.0)
async def cardano_script_utxos(hash: str):
    return _cap_list(await _koios_get("/script_utxos", params={"_script_hash": hash}))


@endpoint('/cardano/datum', 'Datum Info',
          'Datum contents for a Cardano datum hash from Koios. Query: hash (datum hash). Use when resolving the contents behind a datum hash encountered in a Cardano transaction or UTxO.', 1.2)
async def cardano_datum(hash: str):
    return _first(await _koios_post("/datum_info", {"_datum_hashes": [hash]}))


@endpoint('/cardano/native-scripts', 'Native Script List',
          'List of Cardano native (timelock/multisig) scripts from Koios. Use when listing Cardano native (timelock/multisig) scripts before selecting one for inspection.', 2.0)
async def cardano_native_scripts():
    return _cap_list(await _koios_get("/native_script_list"), cap=250)


@endpoint('/cardano/gov/proposals', 'Governance Proposals',
          'Cardano governance action proposals from Koios: type, status, expiry, deposits, voting summaries. Use when screening current governance proposals before selecting one for a detailed review.', 2.0)
async def cardano_gov_proposals():
    return _cap_list(await _koios_get("/proposal_list"), cap=250)


@endpoint('/cardano/gov/proposal', 'Proposal Voting Summary',
          'Voting summary for one Cardano governance action from Koios. Query: gov_action (governance action id). Use when inspecting one governance proposal’s status and voting summary before summarising its outcome.', 2.0)
async def cardano_gov_proposal(gov_action: str):
    return _first(await _koios_get("/proposal_voting_summary",
                                   params={"_proposal_id": gov_action}))


@endpoint('/cardano/gov/committee', 'Constitutional Committee',
          'Cardano constitutional committee info from Koios: members, terms, quorum threshold. Use when checking the constitutional committee’s membership, terms, or quorum threshold.', 1.2)
async def cardano_gov_committee():
    return await _koios_get("/committee_info")


@endpoint('/cardano/gov/dreps', 'DRep List',
          'List of Cardano delegated representatives (DReps) from Koios: ids, amounts, status. Use when screening registered DReps before selecting one for a detailed review.', 2.0)
async def cardano_gov_dreps():
    return _cap_list(await _koios_get("/drep_list"), cap=250)


@endpoint('/cardano/gov/drep', 'DRep Info',
          'Info for one Cardano DRep from Koios: voting power, status, linked stake addresses count. Query: drep (DRep id). Use when inspecting one DRep’s voting power, status, and linked stake before relying on its governance role.', 1.2)
async def cardano_gov_drep(drep: str):
    return _first(await _koios_post("/drep_info", {"_drep_ids": [drep]}))


@endpoint('/cardano/gov/votes', 'Governance Votes',
          'Cardano governance votes from Koios; optionally filter by voter. Query: voter (optional: pool id, DRep id or committee hash). Use when reviewing who voted and how voting power was distributed on a governance item.', 2.0)
async def cardano_gov_votes(voter: str = None):
    params = {"voter_id": f"eq.{voter}"} if voter else None
    return _cap_list(await _koios_get("/vote_list", params=params))


@endpoint('/cardano/gov/voter-proposals', 'Voter Proposals',
          'Governance proposals a Cardano voter is eligible on / has acted on, from Koios. Query: voter. Use when tracing which governance proposals a voter has participated in.', 2.0)
async def cardano_gov_voter_proposals(voter: str):
    return _cap_list(await _koios_get("/voter_proposal_list", params={"_voter_id": voter}))


@endpoint('/cardano/gov/mir', 'MIR Certificates',
          'Move-instantaneous-rewards (MIR) certificates from Koios. Use when reviewing governance activity before summarising a proposal, voter, or decision.', 1.2)
async def cardano_gov_mir():
    # Koios has removed the MIR endpoints entirely (no mir_list function
    # in the current grest RPC tree); this returns the upstream error
    # until/unless Koios restores a MIR source. Flagged in the bugfix
    # report 2026-12-10 - no working replacement exists.
    return _cap_list(await _koios_get("/mir_list"))


@endpoint('/cardano/gov/summary', 'Governance Summary',
          'Cardano governance summary: proposal counts by status, DRep count, committee state, combined from Koios. Use when taking a governance-wide snapshot before drilling into individual proposals or voters.', 4.0)
async def cardano_gov_summary():
    import asyncio as _aio
    proposals, dreps, committee = await _aio.gather(
        _koios_get("/proposal_list"), _koios_get("/drep_list"),
        _koios_get("/committee_info"))
    by_status, by_type = {}, {}
    if isinstance(proposals, list):
        for p in proposals:
            if isinstance(p, dict):
                by_status[p.get("proposal_status")] = by_status.get(p.get("proposal_status"), 0) + 1
                by_type[p.get("proposal_type")] = by_type.get(p.get("proposal_type"), 0) + 1
    return {"proposals_total": len(proposals) if isinstance(proposals, list) else None,
            "proposals_by_status": by_status, "proposals_by_type": by_type,
            "dreps_total": len(dreps) if isinstance(dreps, list) else None,
            "committee": committee}
