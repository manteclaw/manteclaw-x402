"""
Generator: real output schemas + examples for every Polygon x402
endpoint.

Phase A (discovery) — duplicates the Nansen/Bazaar pattern where
every 402 and the /.well-known/x402 manifest carry the response
shape so an agent can evaluate an endpoint before paying.

How it works (mirrors the Cardano rail's generator):
  1. Imports the full registry (server-polygon registers /status
     and /tools; catalog_a/b/c register the other 207).
  2. Seeds realistic example parameter values from live Polygon
     data (latest block + a tx hash via RPC, a validator id and
     checkpoint id from the Polygon APIs, a DexScreener pair) plus
     public constants (native USDC, the merchant address).
  3. Calls each handler directly with those params, captures the
     REAL response JSON, generalizes it to a JSON Schema, and trims
     the example (arrays capped at 3 items, strings at 200 chars,
     depth 6).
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
    "server_polygon", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "server-polygon.py"))
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)  # registers /status + /tools + catalogs

from polygon_lib import REGISTRY, PAY_TO, USDC, CURATED_BY_SYMBOL, _get_json  # noqa: E402

TOKENS = {"USDC": USDC,
          "WETH": CURATED_BY_SYMBOL["WETH"]["address"]}

OUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "output_schemas.json")
BY_PATH = {e["path"]: e for e in REGISTRY}
SEED = {}


# ---------- response helpers ----------

def is_error(resp):
    """Upstream-failure shapes the handlers return: {'error':...}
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
        return {k: trim(val, depth + 1)
                for k, val in list(v.items())[:60]}
    return v


# ---------- example parameter values ----------

async def seed():
    SEED["address"] = PAY_TO
    SEED["token"] = USDC
    SEED["contract"] = USDC
    try:
        from polygon_lib import _rpc
        raw = await _rpc("eth_getBlockByNumber", ["latest", True])
        if isinstance(raw, dict) and "error" not in raw:
            from polygon_lib import _hex_int
            SEED["number"] = max(1, (_hex_int(raw.get("number")) or 1) - 5)
            SEED["block_hash"] = raw.get("hash")
            txs = raw.get("transactions") or []
            if txs and isinstance(txs[0], dict):
                SEED["hash"] = txs[0].get("hash")
    except Exception:
        pass
    try:
        ck = await call("/staking/checkpoint/latest")
        SEED["checkpoint_id"] = find_key(ck, ["id"])
    except Exception:
        pass
    try:
        # Heimdall v2 milestone_id is a HASH; the by-number endpoint
        # wants the numeric height, which /milestones/count gives.
        cnt = await _get_json("https://heimdall-api.polygon.technology/milestones/count")
        n = int(cnt.get("count")) if isinstance(cnt, dict) else None
        if n:
            r = await call("/staking/milestone/{number}", number=n)
            if is_error(r):
                r = await call("/staking/milestone/{number}", number=n - 1)
                SEED["milestone"] = n - 1 if not is_error(r) else None
            else:
                SEED["milestone"] = n
    except Exception:
        pass
    try:
        y = await call("/defi/yields/top")
        SEED["pool_id"] = find_key(y, ["pool"])
    except Exception:
        pass
    try:
        sc = await call("/defi/stablecoins")
        SEED["stablecoin_id"] = find_key(sc, ["id"])
    except Exception:
        pass
    try:
        vals = await call("/staking/api/validators")
        SEED["validator_id"] = find_key(vals, ["id"])
    except Exception:
        pass
    try:
        bor = await call("/staking/validators")
        SEED["signer"] = find_key(bor, ["signer"])
    except Exception:
        pass
    try:
        trend = await call("/dex/pools/trending")
        pid = find_key(trend, ["id"])
        if isinstance(pid, str) and "_" in pid:
            SEED["pool"] = pid.rsplit("_", 1)[-1]
    except Exception:
        pass
    try:
        res = await call("/dex/search", query="USDC")
        SEED["pair"] = find_key(res, ["pairAddress"])
    except Exception:
        pass


def seed_for(name, path):
    if name == "address" and path.startswith("/tokens/"):
        return USDC  # token endpoints take a TOKEN address, not a wallet
    if name in ("address", "wallet", "owner", "spender", "account"):
        return PAY_TO
    if name in ("token", "contract", "collection"):
        return USDC
    if name == "signer":
        return SEED.get("signer")
    if name == "pool":
        return SEED.get("pool")
    if name == "number":
        if "milestone" in path:
            return SEED.get("milestone")
        return SEED.get("number")
    if name == "hash":
        if "/block/hash" in path:
            return SEED.get("block_hash")
        return SEED.get("hash")
    if name == "slot":
        return 0
    if name == "gas_units":
        return 21000
    if name == "token_a":
        return USDC
    if name == "token_b":
        return TOKENS["WETH"]
    if name == "addresses":
        return f"{USDC},{TOKENS['WETH']}"
    if name == "asset":
        return USDC
    if name == "project":
        return "aave-v3"
    if name == "pool_id":
        return SEED.get("pool_id")
    if name == "stablecoin_id":
        v = SEED.get("stablecoin_id")
        return int(v) if v is not None and str(v).isdigit() else v
    if name == "dex":
        return "quickswap"
    if name == "start":
        n = SEED.get("number")
        return n - 100 if n else None
    if name == "end":
        return SEED.get("number")
    if name == "from_block":
        n = SEED.get("number")
        return n - 10 if n else None
    if name == "to_block":
        return SEED.get("number")
    if name == "index":
        return 0
    if name == "checkpoint_id":
        return SEED.get("checkpoint_id")
    if name == "validator_id":
        v = SEED.get("validator_id")
        return int(v) if v is not None and str(v).isdigit() else v
    if name == "pair":
        return SEED.get("pair") or SEED.get("pool")
    if name == "root_token":
        # PoS bridge mapping calls take the ROOT (Ethereum) token.
        return "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
    if name == "child_token":
        return USDC
    if name in ("query", "q"):
        return "USDC"
    if name == "date":
        return "10-12-2026"
    if name in ("slug", "protocol"):
        if path.startswith("/defi/dexs"):
            return "quickswap"
        return "aave-v3"
    if name == "a":
        return "aave-v3"
    if name == "b":
        return "quickswap"
    if name == "coin_id":
        return "polygon-ecosystem-token"
    if name == "token_id":
        return 1
    if name == "from_token":
        return TOKENS["USDC"]
    if name == "to_token":
        return TOKENS["WETH"]
    if name == "amount":
        return 100.0
    if name == "days":
        return 30
    return None


def example_params(entry):
    kwargs = {}
    for pname, param in inspect.signature(entry["handler"]).parameters.items():
        if param.default is not inspect.Parameter.empty:
            continue  # optional — the default is the example
        v = seed_for(pname, entry["path"])
        if v is None:
            return None
        kwargs[pname] = v
    return kwargs


# ---------- main ----------

async def run():
    await seed()
    print(f"[gen] seeds: {SEED}", file=sys.stderr)
    results = {}
    fallbacks = []
    sem = asyncio.Semaphore(3)

    async def process(entry):
        path = entry["path"]
        kwargs = example_params(entry)
        resp, ok = None, False
        if kwargs is not None:
            try:
                async with sem:
                    resp = await asyncio.wait_for(
                        entry["handler"](**kwargs), timeout=45)
                if not is_error(resp):
                    ok = True
            except Exception:
                resp = None
            await asyncio.sleep(0.5)
        if ok:
            results[path] = {
                "output_schema": schema_of(resp),
                "output_example": trim(resp),
                "input_example": dict(kwargs),
                "source": "live",
            }
        else:
            results[path] = {
                "output_schema": {"type": "object",
                                  "description": entry["description"]},
                "output_example": None,
                "input_example": dict(kwargs or {}),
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
                "input_example": dict(kwargs),
                "source": "live",
            }
            fallbacks.remove(path)
        await asyncio.sleep(1)

    with open(OUT_PATH, "w") as f:
        json.dump(results, f, indent=1)
    live = sum(1 for r in results.values() if r["source"] == "live")
    print(f"[gen] wrote {OUT_PATH}: {live} live, "
          f"{len(results) - live} fallback of {len(results)}")
    if fallbacks:
        print("[gen] fallback paths:")
        for p in fallbacks:
            print(f"  {p}")


if __name__ == "__main__":
    asyncio.run(run())
