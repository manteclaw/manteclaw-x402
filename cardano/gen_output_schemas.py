"""
Generator: real output schemas + examples for every Cardano x402 endpoint.

Phase A (discovery) — duplicates the Nansen/Bazaar pattern where every
402 and the /.well-known/x402 manifest carry the response shape so an
agent can evaluate an endpoint before paying.

How it works:
  1. Imports the full registry (server-cardano registers /status and
     /tools; catalog_a/b/c/d register the other 222).
  2. Seeds realistic example parameter values from live chain data
     (Koios tip/block/pool/asset responses, DexScreener pairs,
     DeFiLlama lists) plus documented public constants (the USDM policy
     id from cardano_lib, the merchant address via cardano_lib.PAY_TO).
  3. Calls each handler directly with those params (handlers are thin
     adapters over keyless public APIs), captures the REAL response
     JSON, generalizes it to a JSON Schema, and trims the example
     (arrays capped at 3 items, strings at 200 chars, depth 6).
  4. Handlers that fail locally (exception, timeout, upstream error
     dict, empty body) get an honest generic fallback schema built
     from the endpoint description — never a fabricated field-level
     schema — and are flagged "source": "fallback" in the output.

Output: output_schemas.json next to this file, keyed by path:
  {path: {"output_schema": {...}, "output_example": <trimmed real
          response or null>, "input_example": {param: value, ...},
          "source": "live" | "fallback"}}

Run with the project venv:
  NO_PROXY=localhost,127.0.0.1 .venv/bin/python gen_output_schemas.py
"""
import asyncio
import inspect
import json
import os
import sys

# The VM's raw NO_PROXY env crashes httpx env parsing in the SDK /
# facilitator client; pin it before anything imports those modules.
os.environ["NO_PROXY"] = "localhost,127.0.0.1"
os.environ["no_proxy"] = "localhost,127.0.0.1"

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "server_cardano", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "server-cardano.py"))
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)  # registers /status + /tools + catalogs

from cardano_lib import REGISTRY, PAY_TO, USDM_POLICY_ID, USDM_ASSET_NAME_HEX, _koios_post  # noqa: E402

USDM_UNIT = USDM_POLICY_ID + USDM_ASSET_NAME_HEX
OUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "output_schemas.json")

BY_PATH = {e["path"]: e for e in REGISTRY}
SEED = {}


# ---------- response helpers ----------

def is_error(resp):
    """Upstream-failure shapes the handlers return: {'error':..., ...}
    error dicts, None, or empty containers (no shape information)."""
    if resp is None:
        return True
    if isinstance(resp, dict):
        if not resp:
            return True
        if "error" in resp and len(resp) <= 3:
            return True
    if isinstance(resp, list) and not resp:
        return True
    return False


def find_key(obj, keys, _depth=0):
    """First value found for any of `keys`, searching dicts/lists."""
    if _depth > 6 or obj is None:
        return None
    if isinstance(obj, dict):
        for k in keys:
            v = obj.get(k)
            if isinstance(v, (str, int)) and v not in ("", None):
                return v
        for v in obj.values():
            r = find_key(v, keys, _depth + 1)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj[:5]:
            r = find_key(v, keys, _depth + 1)
            if r is not None:
                return r
    return None


async def call(path, **kwargs):
    handler = BY_PATH[path]["handler"]
    return await asyncio.wait_for(handler(**kwargs), timeout=45)


# ---------- schema generalization + example trimming ----------

def _merge(a, b):
    if a == b:
        return a
    ta, tb = a.get("type"), b.get("type")
    if ta == "object" and tb == "object":
        props = dict(a.get("properties", {}))
        for k, v in b.get("properties", {}).items():
            props[k] = _merge(props[k], v) if k in props else v
        return {"type": "object", "properties": props}
    if ta == "array" and tb == "array":
        ia, ib = a.get("items"), b.get("items")
        if ia and ib:
            return {"type": "array", "items": _merge(ia, ib)}
        return {"type": "array", "items": ia or ib or {}}
    if ta == tb:
        return a
    flat = set()
    for t in (ta, tb):
        if isinstance(t, list):
            flat.update(t)
        elif t is not None:
            flat.add(t)
    types = sorted(flat)
    return {"type": types if len(types) > 1 else types[0]}


def schema_of(v, depth=0):
    if isinstance(v, bool):
        return {"type": "boolean"}
    if isinstance(v, int):
        return {"type": "integer"}
    if isinstance(v, float):
        return {"type": "number"}
    if isinstance(v, str):
        return {"type": "string"}
    if v is None:
        return {"type": "null"}
    if isinstance(v, list):
        if not v or depth > 6:
            return {"type": "array", "items": {}}
        s = schema_of(v[0], depth + 1)
        for item in v[1:5]:
            s = _merge(s, schema_of(item, depth + 1))
        return {"type": "array", "items": s}
    if isinstance(v, dict):
        if depth > 6:
            return {"type": "object"}
        return {"type": "object",
                "properties": {k: schema_of(val, depth + 1)
                               for k, val in list(v.items())[:60]}}
    return {"type": "string"}


def trim(v, depth=0):
    if isinstance(v, str):
        return v[:200]
    if isinstance(v, list):
        if depth > 6:
            return []
        return [trim(x, depth + 1) for x in v[:3]]
    if isinstance(v, dict):
        if depth > 6:
            return {}
        return {k: trim(val, depth + 1) for k, val in list(v.items())[:60]}
    return v


# ---------- example parameter values ----------

async def seed():
    tip = await call("/cardano/tip")
    if isinstance(tip, dict):
        SEED["epoch"] = tip.get("epoch_no")
        SEED["block_hash"] = tip.get("hash")
        SEED["slot"] = tip.get("abs_slot")
    # The catalog's /cardano/block/txs handler GETs a Koios endpoint
    # Koios now serves POST-only, so harvest the tx hash for seeding
    # directly via the POST form (seed harvesting only — the server's
    # handlers are untouched).
    try:
        txs = await _koios_post("/block_txs",
                                {"_block_hashes": [SEED["block_hash"]]})
        SEED["tx"] = find_key(txs, ["tx_hash"])
    except Exception:
        pass
    if SEED.get("tx"):
        try:
            utxos = await call("/cardano/tx/utxos", tx=SEED["tx"])
            SEED["datum_hash"] = find_key(utxos, ["datum_hash"])
        except Exception:
            pass
    try:
        pools = await call("/cardano/pools")
        SEED["pool"] = find_key(pools, ["pool_id_bech32", "pool_id"])
    except Exception:
        pass
    try:
        props = await call("/cardano/gov/proposals")
        SEED["gov_action"] = find_key(
            props, ["proposal_id", "gov_action_id", "id"])
    except Exception:
        pass
    try:
        dreps = await call("/cardano/gov/dreps")
        SEED["drep"] = find_key(dreps, ["drep_id"])
    except Exception:
        pass
    try:
        scripts = await call("/cardano/scripts")
        SEED["script_hash"] = find_key(scripts, ["script_hash"])
    except Exception:
        pass
    # An active address: top USDM holder, then its stake account/cred.
    try:
        addrs = await call("/cardano/asset/addresses",
                           policy=USDM_POLICY_ID, name=USDM_ASSET_NAME_HEX)
        SEED["address"] = find_key(addrs, ["payment_address", "address"])
    except Exception:
        pass
    SEED.setdefault("address", PAY_TO)
    try:
        info = await call("/cardano/address", address=SEED["address"])
        if isinstance(info, dict):
            SEED["account"] = info.get("stake_address") or SEED.get("account")
            SEED["credential"] = info.get("payment_cred")
            if not SEED.get("address"):
                SEED["address"] = PAY_TO
    except Exception:
        pass
    try:
        pairs = await call("/dex/cardano/usdm-pairs")
        SEED["pair"] = find_key(pairs, ["pairAddress", "pair_address"])
    except Exception:
        pass
    try:
        protos = await call("/defi/cardano/protocols")
        SEED["slug"] = find_key(protos, ["slug"])
        items = protos.get("protocols") if isinstance(protos, dict) else protos
        SEED["slug_candidates"] = [i["slug"] for i in (items or [])[:12]
                                   if isinstance(i, dict) and i.get("slug")]
    except Exception:
        pass
    try:
        yields = await call("/defi/yields/cardano")
        SEED["yield_pool"] = find_key(yields, ["pool"])
    except Exception:
        pass
    try:
        stables = await call("/defi/stablecoins")
        SEED["stablecoin_id"] = find_key(stables, ["id"])
    except Exception:
        pass
    try:
        cats = await call("/market/categories")
        cid = find_key(cats, ["category_id", "id"])
        if isinstance(cid, str):
            SEED["category"] = cid
    except Exception:
        pass
    try:
        exs = await call("/exchanges")
        SEED["exchange_id"] = find_key(exs, ["id"])
    except Exception:
        pass
    print("SEED:", {k: (str(v)[:44] if v is not None else None)
                    for k, v in SEED.items()}, file=sys.stderr)


def example_params(entry):
    """Kwargs for one handler: resolved example values for every param
    we know how to fill; optional params without a value are omitted."""
    path = entry["path"]
    out = {}
    for name, p in inspect.signature(entry["handler"]).parameters.items():
        required = p.default is inspect.Parameter.empty
        val = _value_for(name, path)
        if val is not None:
            out[name] = val
        elif required:
            return None  # cannot call honestly -> fallback
    return out


def _value_for(name, path):
    if name == "epoch":
        return SEED.get("epoch")
    if name == "hash":
        if "script" in path:
            return SEED.get("script_hash")
        if "datum" in path:
            return SEED.get("datum_hash") or SEED.get("script_hash")
        return SEED.get("block_hash")
    if name == "address":
        return SEED.get("address")
    if name == "account":
        return SEED.get("account")
    if name == "credential":
        return SEED.get("credential")
    if name == "pool":
        if "yields" in path or "yield" in path:
            return SEED.get("yield_pool")
        return SEED.get("pool")
    if name == "policy":
        return USDM_POLICY_ID
    if name == "name":
        return USDM_ASSET_NAME_HEX if "asset" in path or "policy" in path else None
    if name in ("unit", "subject"):
        return USDM_UNIT
    if name == "tx":
        return SEED.get("tx")
    if name in ("drep", "voter"):
        return SEED.get("drep")
    if name == "gov_action":
        return SEED.get("gov_action")
    if name == "label":
        return 674
    if name == "category":
        return SEED.get("category") or "decentralized-finance-defi"
    if name in ("query", "q"):
        return "cardano"
    if name == "id":
        if path == "/defi/stablecoin":
            sid = SEED.get("stablecoin_id")
            return int(sid) if str(sid).isdigit() else 1
        if path.startswith("/exchanges"):
            return SEED.get("exchange_id") or "binance"
        return "cardano"
    if name == "a":
        return "cardano"
    if name == "b":
        return "ethereum"
    if name == "slug" and path.startswith("/predict"):
        return "will-satoshi-move-any-bitcoin-in-2026"
    if name in ("slug", "protocol"):
        return SEED.get("slug")
    if name == "source":
        return "taskmarket"
    if name == "coin":
        return "BTC"
    if name == "call_id":
        return "950f1a9f-7c02-4ddf-89ee-b5d37b254132"
    if name == "receipt":
        return "not-a-receipt"
    if name == "chain":
        return "cardano"
    if name == "token":
        return USDM_UNIT
    if name == "pair":
        return SEED.get("pair")
    if name == "amount":
        return 100.0
    if name == "slot":
        return SEED.get("slot")
    if name == "script_cbor":
        return "820080"  # CBOR of native script {all: []} — local computation
    if name == "tx_cbor":
        return "820080"  # any valid hex; handler measures size only
    return None


# ---------- main ----------

async def run():
    await seed()
    results = {}
    fallbacks = []
    sem = asyncio.Semaphore(3)

    async def process(entry):
        path = entry["path"]
        kwargs = example_params(entry)
        # Alt example values for endpoints whose first seed may not fit
        # (e.g. a protocol with no DeFiLlama fees overview).
        alt_kwargs = []
        if path == "/analytics/protocol-revenue" and kwargs:
            alt_kwargs = [{**kwargs, "protocol": s}
                          for s in SEED.get("slug_candidates", [])[1:10]]
        resp, ok = None, False
        if kwargs is not None:
            for attempt_kwargs in [kwargs, *alt_kwargs]:
                try:
                    async with sem:
                        resp = await asyncio.wait_for(
                            entry["handler"](**attempt_kwargs), timeout=45)
                    if not is_error(resp):
                        kwargs = attempt_kwargs
                        ok = True
                        break
                except Exception:
                    resp = None
                await asyncio.sleep(1)
        if ok:
            results[path] = {
                "output_schema": schema_of(resp),
                "output_example": trim(resp),
                "input_example": {k: v for k, v in kwargs.items()},
                "source": "live",
            }
        else:
            results[path] = {
                "output_schema": {"type": "object",
                                  "description": entry["description"]},
                "output_example": None,
                "input_example": {k: v for k, v in (kwargs or {}).items()},
                "source": "fallback",
            }
            fallbacks.append(path)

    await asyncio.gather(*(process(e) for e in REGISTRY))

    # Sequential retry pass for the fallbacks (transient upstream
    # failures — 429/503s under parallel load — get one calm retry).
    for entry in REGISTRY:
        path = entry["path"]
        if results[path]["source"] != "fallback":
            continue
        kwargs = example_params(entry)
        if kwargs is None:
            continue
        try:
            resp = await asyncio.wait_for(entry["handler"](**kwargs),
                                          timeout=45)
        except Exception:
            resp = None
        if resp is not None and not is_error(resp):
            results[path] = {
                "output_schema": schema_of(resp),
                "output_example": trim(resp),
                "input_example": {k: v for k, v in kwargs.items()},
                "source": "live",
            }
            fallbacks.remove(path)
        await asyncio.sleep(1)

    with open(OUT_PATH, "w") as f:
        json.dump(results, f, indent=1, sort_keys=True)
    live = sum(1 for v in results.values() if v["source"] == "live")
    print(f"total={len(results)} live={live} fallback={len(fallbacks)}")
    print("FALLBACKS:")
    for p in sorted(fallbacks):
        print(" ", p)


if __name__ == "__main__":
    asyncio.run(run())
