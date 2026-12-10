"""Generate output schemas + examples for every XRPL x402 endpoint.

Calls each registry handler directly with realistic example params,
captures the REAL response JSON, generalizes it to JSON Schema, and
trims the example. Writes output_schemas.json:
  { path: {"output_schema": {...}, "output_example": {...},
           "source": "observed" | "fallback"} }

Handlers that raise, time out, or return an error-only body get an
honest generic fallback derived from the endpoint description (never a
fabricated field-level schema) and are listed in the run report.

Run with the project venv and mainnet env, NO_PROXY cleared:
  env -u NO_PROXY -u no_proxy NO_PROXY= no_proxy= \
    XRPL_NETWORK=xrpl:0 XRPL_INCLUDE_RLUSD=1 \
    XRPL_PAY_TO=rPHoEiC7muKnc6AcyLw2xCLysethtVfdcM \
    .venv/bin/python gen_output_schemas.py
"""
import asyncio
import importlib.util
import inspect
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

XRPL_ADDR = "rPHoEiC7muKnc6AcyLw2xCLysethtVfdcM"       # service payTo (funded, real)
RLUSD_ISSUER = "rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De"    # official RLUSD issuer
EVM_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"  # Base USDC contract

STATIC_EXAMPLES = {
    "query": "ethereum",
    "chain": "base",
    "issuer": RLUSD_ISSUER,
    "currency": "RLUSD",
    "source": XRPL_ADDR,
    "destination": XRPL_ADDR,
    "taker": XRPL_ADDR,
    "authorized": XRPL_ADDR,
    "amm_account": XRPL_ADDR,
    "peer": XRPL_ADDR,
    "coin_id": "ripple",
    "feature": "AMM",
    "code": "USD",
    "iso": "2025-01-01T00:00:00Z",
    "ripple_time": 800000000,
    "hex": "524C555344000000000000000000000000000000",
    "drops": "1000000",
    "value": "1",
    "xrp": "1",
    "token": "RLUSD.rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De",  # currency.issuer (XRPLScan/DexScreener XRPL id)
    "seq": 0,
    "doc_id": 1,
    "ticket_seq": 0,
    "limit": 5,
}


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
        merged = None
        for item in v[:5]:
            s = schema_of(item, depth + 1)
            merged = s if merged is None else merge_schema(merged, s)
        return {"type": "array", "items": merged or {}}
    if isinstance(v, dict):
        if depth > 6:
            return {"type": "object"}
        return {"type": "object",
                "properties": {k: schema_of(x, depth + 1) for k, x in v.items()}}
    return {"type": "string"}


def merge_schema(a, b):
    if a == b:
        return a
    ta, tb = a.get("type"), b.get("type")
    if ta == "object" and tb == "object":
        props = dict(a.get("properties", {}))
        for k, s in b.get("properties", {}).items():
            props[k] = merge_schema(props[k], s) if k in props else s
        return {"type": "object", "properties": props}
    if ta == "array" and tb == "array":
        return {"type": "array", "items": merge_schema(a.get("items", {}), b.get("items", {}))}
    flat = set()
    for t in (ta, tb):
        if isinstance(t, list):
            flat.update(t)
        elif t:
            flat.add(t)
    types = sorted(flat)
    return {"type": types if len(types) > 1 else (types[0] if types else "string")}


def trim(v, depth=0):
    if isinstance(v, str):
        return v[:200]
    if isinstance(v, list):
        return [trim(x, depth + 1) for x in v[:3]] if depth <= 6 else []
    if isinstance(v, dict):
        return {k: trim(x, depth + 1) for k, x in v.items()} if depth <= 6 else {}
    return v


async def main():
    spec = importlib.util.spec_from_file_location("server_xrpl", os.path.join(HERE, "server-xrpl.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    from xrpl_lib import REGISTRY, _xrpl_rpc, _dex_pairs_for_token

    # Dynamic real values: current ledger index + a real tx hash + a real DEX pair.
    dyn = {}
    try:
        led = await _xrpl_rpc("ledger", {"ledger_index": "validated"})
        dyn["ledger_index"] = int(led.get("ledger", {}).get("ledger_index") or 0)
    except Exception:
        dyn["ledger_index"] = 0
    try:
        txs = await _xrpl_rpc("account_tx", {"account": XRPL_ADDR, "limit": 1})
        first = (txs.get("transactions") or [{}])[0]
        dyn["hash"] = (first.get("tx") or {}).get("hash") or (first.get("hash") or "")
    except Exception:
        dyn["hash"] = ""
    try:
        pairs = await _dex_pairs_for_token(EVM_USDC)
        dyn["pair"] = pairs[0].get("pairAddress") if isinstance(pairs, list) and pairs else EVM_USDC
    except Exception:
        dyn["pair"] = EVM_USDC
    print("dynamic:", {k: (v[:16] + "..." if isinstance(v, str) and len(v) > 16 else v) for k, v in dyn.items()})

    def kwargs_for(entry):
        kw = {}
        for name, p in inspect.signature(entry["handler"]).parameters.items():
            if name == "address":
                kw[name] = EVM_USDC if entry["path"].startswith("/tokens/") else XRPL_ADDR
            elif name in ("index", "min_ledger", "max_ledger", "ledger_index"):
                if dyn["ledger_index"]:
                    kw[name] = dyn["ledger_index"]
                elif p.default is inspect.Parameter.empty:
                    kw[name] = 0
            elif name == "hash":
                if dyn["hash"]:
                    kw[name] = dyn["hash"]
            elif name in ("pair", "pair_id"):
                kw[name] = dyn["pair"]
            elif name in ("channel_id", "check_id", "nft_id"):
                if dyn["hash"]:
                    kw[name] = dyn["hash"]
            elif name == "feature":
                pass  # omit: handler returns the full amendment list
            elif name == "currency" and entry["path"] == "/paths/generic":
                kw[name] = "XRP"  # RLUSD as a 5-char code is malformed in a path-find amount
            elif name in STATIC_EXAMPLES:
                kw[name] = STATIC_EXAMPLES[name]
            # else: omit -> handler default applies
        return kw

    sem = asyncio.Semaphore(8)
    results, fallbacks = {}, []

    async def run_one(entry):
        async with sem:
            try:
                out = await asyncio.wait_for(entry["handler"](**kwargs_for(entry)), timeout=30)
            except Exception as e:
                out, err = None, f"{type(e).__name__}: {e}"[:160]
            else:
                err = None
            if err or not isinstance(out, (dict, list)) or (isinstance(out, dict) and set(out) <= {"error", "url"}):
                fallbacks.append({"path": entry["path"], "reason": err or f"error-only response: {str(out)[:120]}"})
                results[entry["path"]] = {
                    "output_schema": {"type": "object", "description": entry["description"]},
                    "output_example": {},
                    "source": "fallback",
                }
            else:
                body = out if isinstance(out, dict) else {"items": out}
                results[entry["path"]] = {
                    "output_schema": schema_of(body),
                    "output_example": trim(body),
                    "source": "observed",
                }

    await asyncio.gather(*(run_one(e) for e in REGISTRY))
    with open(os.path.join(HERE, "output_schemas.json"), "w") as f:
        json.dump(results, f, indent=1, sort_keys=True)
    print(f"total={len(results)} observed={sum(1 for v in results.values() if v['source']=='observed')} fallback={len(fallbacks)}")
    for fb in fallbacks:
        print("FALLBACK", fb["path"], "-", fb["reason"])


if __name__ == "__main__":
    asyncio.run(main())
