#!/usr/bin/env python3
"""Generate real output schemas + examples for every Solana x402 route.

Imports server-solana.py, calls each registry handler directly with the
same sample arguments test-solana.py uses (live values fetched from the
real sources), captures the REAL response JSON, generalizes it to a
JSON Schema, and trims the example. Writes:

  output_schemas.json            path -> {output_schema, output_example[, fallback]}
  output_schema_fallbacks.json   every route that got the honest generic
                                 fallback (handler raised, or returned the
                                 service's {"error": ...} convention), with
                                 the reason. Fallback schemas are NEVER
                                 fabricated field-level schemas: they are
                                 {"type": "object"} plus the route
                                 description, with an empty example.

Usage: .venv/bin/python gen_output_schemas.py
"""
import asyncio
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

for _var in ("NO_PROXY", "no_proxy"):
    _val = os.environ.get(_var)
    if _val:
        _kept = [p.strip() for p in _val.split(",")
                 if p.strip() and "[" not in p and "]" not in p]
        os.environ[_var] = ",".join(_kept)


def load(name, fname):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, fname))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- trim
def trim(value, depth=0):
    if depth > 8:
        return "…"
    if isinstance(value, dict):
        return {k: trim(v, depth + 1) for k, v in list(value.items())[:50]}
    if isinstance(value, list):
        return [trim(v, depth + 1) for v in value[:3]]
    if isinstance(value, str):
        return value[:200]
    return value


# ---------------------------------------------------------------- schema
def schema_of(value):
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, int):
        return {"type": "integer"}
    if isinstance(value, float):
        return {"type": "number"}
    if isinstance(value, str):
        return {"type": "string"}
    if value is None:
        return {"type": "null"}
    if isinstance(value, list):
        items = {}
        for item in value[:10]:
            items = merge(items, schema_of(item)) if items else schema_of(item)
        out = {"type": "array"}
        if items:
            out["items"] = items
        return out
    if isinstance(value, dict):
        return {"type": "object",
                "properties": {k: schema_of(v) for k, v in value.items()},
                "required": sorted(value.keys())}
    return {}


def merge(a, b):
    if a == b:
        return a
    ta, tb = a.get("type"), b.get("type")
    if ta == "object" and tb == "object":
        props = dict(a.get("properties") or {})
        for k, v in (b.get("properties") or {}).items():
            props[k] = merge(props[k], v) if k in props else v
        req = sorted(set(a.get("required") or []) & set(b.get("required") or []))
        out = {"type": "object", "properties": props}
        if req:
            out["required"] = req
        return out
    if ta == "array" and tb == "array":
        ia, ib = a.get("items"), b.get("items")
        out = {"type": "array"}
        if ia and ib:
            out["items"] = merge(ia, ib)
        elif ia or ib:
            out["items"] = ia or ib
        return out
    types = set()
    for t in (ta, tb):
        if isinstance(t, list):
            types.update(t)
        elif t:
            types.add(t)
    return {"type": sorted(types)}


# ---------------------------------------------------------------- main
async def main():
    mod = load("server_solana", "server-solana.py")
    test = load("test_solana", "test-solana.py")
    samples = await test.sample_args(mod)
    print(f"samples ready: slot={samples.get('slot')} slug={samples.get('slug')} "
          f"pair={samples.get('pair')} pool={samples.get('pool')}", file=sys.stderr)

    sem = asyncio.Semaphore(6)
    results, fallbacks = {}, []

    async def run(entry):
        path = entry["path"]
        async with sem:
            try:
                kwargs = test.args_for(mod, entry, samples)
            except Exception as e:
                fallbacks.append({"path": path, "reason": f"no sample args: {e}"})
                results[path] = None
                return
            try:
                data = await asyncio.wait_for(entry["handler"](**kwargs), timeout=45)
            except Exception as e:
                fallbacks.append({"path": path, "reason": f"handler raised: {type(e).__name__}: {str(e)[:160]}"})
                results[path] = None
                return
            if isinstance(data, dict) and "error" in data:
                fallbacks.append({"path": path, "reason": f"handler returned error dict: {str(data.get('error'))[:160]}"})
                results[path] = None
                return
            results[path] = {
                "output_schema": schema_of(data),
                "output_example": trim(data),
            }

    await asyncio.gather(*(run(e) for e in mod.REGISTRY))

    out = {}
    for e in mod.REGISTRY:
        path = e["path"]
        if results.get(path):
            out[path] = results[path]
        else:
            out[path] = {
                "output_schema": {"type": "object", "description": e["description"]},
                "output_example": {},
                "fallback": True,
            }
    with open(os.path.join(HERE, "output_schemas.json"), "w") as f:
        json.dump(out, f, indent=1, sort_keys=True)
    with open(os.path.join(HERE, "output_schema_fallbacks.json"), "w") as f:
        json.dump(fallbacks, f, indent=1)
    real = sum(1 for v in out.values() if not v.get("fallback"))
    print(f"routes={len(out)} real={real} fallback={len(out) - real}")
    for fb in fallbacks:
        print(f"FALLBACK {fb['path']}: {fb['reason']}")


if __name__ == "__main__":
    asyncio.run(main())
