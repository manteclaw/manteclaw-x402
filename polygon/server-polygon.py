# Manteclaw x402 service — Polygon rail (FastAPI + x402 2.30.0)
#
# 227 paid endpoints (paid-only counting; free /health +
# /bug-report not counted, Dec 25, 2026): 209 Polygon-native data (Bor chain, gas,
# staking/validators/checkpoints, bridges, Polygon DeFi, DEX,
# tokens, NFTs, wallets, POL markets, premium composites) plus 17
# chain-agnostic offerings replicated from Base Dec 21, 2026
# (catalog_d: receipt verification, agent job-board aggregator,
# Surplus board intelligence, prediction/perps), settled
# in native USDC on Polygon PoS (eip155:137) via the x402 v2
# "exact" scheme (EIP-3009). Since Dec 26, 2026 (Alex approved)
# every paid route also accepts extra USD stablecoins when their
# price seed succeeds: USDT + DAI via Permit2, PYUSD + AUSD via
# EIP-3009 (see the extra-token block below; per-token kill
# switches, fail-closed seeding). Primary facilitator for USDC:
# Polygon Labs' own (https://x402.polygon.technology — /supported
# probed live Dec 11, 2026: x402Version 2, scheme "exact",
# network "eip155:137", 8 signers). That facilitator is treated
# as USDC-only: non-USDC requirements NEVER route to it, they go
# to PayAI first, then Coinbase CDP when CDP_API_KEY_ID /
# CDP_API_KEY_SECRET are present (Fly secrets), mirroring the
# Base server's EURC preference pattern. PayAI is also the USDC
# fallback (its /supported lists v2 exact on eip155:137).
#
# Structure mirrors the Cardano standalone rail (registry-driven:
# polygon_lib.REGISTRY + catalog_a/b/c) with the Base server's EVM
# payment stack (DualFacilitatorClient routing, EIP-4361 SIWX
# browse-free sessions, Bazaar discovery extensions in every 402).
#
# No secrets in this file. The payee is the dedicated Polygon
# merchant wallet (public address); its key lives only in
# ~/workspace/x402-polygon/wallet.json (chmod 600) and is never
# read by the server — receiving needs no key.

import os

# --- proxy env sanitization (Base server pattern) ------------------
# httpx (used by the x402 facilitator client) builds a URL pattern
# out of every NO_PROXY entry; bracketed IPv6 entries such as
# "[::1]" make that raise httpx.InvalidURL. Drop bracketed entries;
# the bare addresses stay, so localhost still bypasses the proxy.
for _var in ("NO_PROXY", "no_proxy"):
    _val = os.environ.get(_var)
    if _val:
        _kept = [p.strip() for p in _val.split(",")
                 if p.strip() and "[" not in p and "]" not in p]
        os.environ[_var] = ",".join(_kept)

import asyncio  # noqa: E402
import base64  # noqa: E402
import hashlib  # noqa: E402
import hmac  # noqa: E402
import html as _html  # noqa: E402
import inspect as _inspect  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import re as _re  # noqa: E402
import secrets as _secrets  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from polygon_lib import (  # noqa: E402
    REGISTRY, NETWORK, CHAIN_ID, PAY_TO, PUBLIC_BASE_URL,
    FACILITATOR_URL, FACILITATOR_FALLBACK_URL,
    USDC, USDC_EIP712_NAME, USDC_EIP712_VERSION,
    atomic_for, usd_price_str, _pol_price_usd,
    _capped_json_request, _safe_url, _safe_err, _trusted_client_ip,
    _sync_get_json_capped,
)

try:
    import receipts as _receipts  # noqa: E402
except Exception:  # receipts are additive; never block boot
    _receipts = None

PORT = int(os.environ.get("PORT", "8080"))
MCP_LITE_URL = "https://manteclaw-mcp-lite.fly.dev/mcp"

app = FastAPI(title="Manteclaw x402 — Polygon", version="1.0.0", docs_url=None, redoc_url=None)


# ===== x-payment-info (AgentCash discovery, Dec 26, 2026) =====
# AgentCash-style parsers drop priced operations unless x-payment-info
# carries currency "USD" (not "USDC"), a plain-decimal amount, and
# protocols as objects [{"x402": {}}] (not ["x402"]). Stamp it from
# REGISTRY at schema-build time; free ops get no block. Document-only.
def _x_payment_amount(_e):
    return format(_e["price"], ".2f")


def _openapi_with_payment_info(_prev_openapi):
    def _wrapped():
        _schema = _prev_openapi()
        _prices = {}
        for _e in REGISTRY:
            try:
                _amt = _x_payment_amount(_e)
            except Exception:
                continue
            if _amt:
                _prices[_e["path"]] = _amt
        for _path, _item in (_schema.get("paths") or {}).items():
            _amt = _prices.get(_path)
            if not _amt or not isinstance(_item, dict):
                continue
            for _method, _op in _item.items():
                if _method not in ("get", "post", "put", "patch", "delete"):
                    continue
                if isinstance(_op, dict):
                    _op["x-payment-info"] = {
                        "price": {"mode": "fixed", "currency": "USD",
                                  "amount": _amt},
                        "protocols": [{"x402": {}}],
                    }
        return _schema
    return _wrapped


app.openapi = _openapi_with_payment_info(app.openapi)


# ===== service endpoints (registered first, like the other rails) =====

from polygon_lib import endpoint  # noqa: E402


@endpoint("/status", "Service Status",
          "Status of this Polygon x402 service: network, payTo, endpoint count, live POL price, facilitators. Use when checking whether this service is online and which network and payment settings it reports before routing calls to it.",
          0.01, "service")
async def service_status():
    return {"status": "online", "service": "manteclaw-x402-polygon",
            "network": NETWORK, "pay_to": PAY_TO,
            "endpoints": len(REGISTRY), "paid_endpoints": len(REGISTRY),
            "assets": _accepted_symbols(),
            "accepted_assets": _accepted_assets(),
            "facilitators": [FACILITATOR_URL, FACILITATOR_FALLBACK_URL],
            "pol_usd": await _pol_price_usd()}


@endpoint("/tools", "Endpoint List",
          "Full list of paid endpoints on this service with USD prices, USDC atomic amounts and the accepted payment assets. Use when discovering the paid endpoints and prices available from this service before selecting a call.",
          0.01, "service")
async def tools_list():
    return {"tools": [{"name": e["name"], "endpoint": e["path"],
                       "category": e["category"],
                       "price_usd": e["price"],
                       "price_usdc_atomic": atomic_for(e["price"])}
                      for e in REGISTRY],
            "network": NETWORK, "pay_to": PAY_TO,
            "assets": _accepted_symbols(),
            "accepted_assets": _accepted_assets(),
            "total_endpoints": len(REGISTRY),
            "total_route_value_usd": round(
                sum(e["price"] for e in REGISTRY), 2)}


# ===== catalog (226 total endpoints: a/b/c 207 + service 2 + d 17) =====

import catalog_a  # noqa: E402,F401
import catalog_b  # noqa: E402,F401
import catalog_c  # noqa: E402,F401
import catalog_d  # noqa: E402,F401

# ===== routes =====
# Register in an order that puts static paths before parameterized
# ones at the same position (FastAPI matches in registration order):
# fewer path params first, then by path.


# ===== Error-dict-as-200 fix (Dec 24, 2026) =====
# Handlers signal failure by RETURNING an error dict ({"error": ...}
# plus echo/meta keys only: the queried token/address, input, source,
# url, ...). FastAPI served those as HTTP 200, so the x402 payment
# middleware settled the payment for a response with no data (the
# catalog's failed-call terms promise the opposite), and the free
# daily sample burned the wallet's one sample on an error. Every
# registry handler is wrapped at registration so a top-level error
# dict becomes a real HTTP error BEFORE settlement is decided (the
# x402 SDK middleware does not settle on status >= 400):
#   400 invalid input, 404 unknown asset / not found,
#   502 upstream failure, 503 upstream unavailable / rate-limited /
#   timeout (retryable). The body is unchanged; an
# X-Manteclaw-Not-Charged header marks the no-settlement guarantee.
# Dicts carrying substantive payload keys alongside "error" (partial
# composite sections) still serve 200, as do receipt verdicts
# (valid/verdict, found/settled — an invalid receipt or unknown
# call_id is a successful verdict, not a failed call) unless the
# verifier itself is unavailable (503).
_ERROR_ONLY_KEYS = {
    "error", "error_code", "source", "url", "upstream_status",
    "method", "input", "network", "chain", "address", "wallet",
    "token", "mint", "coin", "symbol", "collection", "pool", "pair",
    "hash", "tx_hash", "signature", "slot", "block", "number",
    "name", "asset", "feed", "protocol", "slug", "query", "id",
    "call_id", "found", "settled", "valid", "verdict",
    "rejected_price_usd", "sanity_band_usd", "available", "count",
    "blocks", "days", "amount", "n", "gwei", "gas", "to",
    "token_id", "tokenId", "cache", "as_of", "status", "item_count",
    "checks_performed", "freshness", "unit", "epoch",
}


def _error_status(result):
    """HTTP status for a handler error dict, or None if `result`
    is not a top-level error dict (success / partial payload)."""
    if not isinstance(result, dict) or not result.get("error"):
        return None
    if not set(result) <= _ERROR_ONLY_KEYS:
        return None
    msg = str(result.get("error") or "")
    low = msg.lower()
    # Receipt verdicts are data, not failures (see block comment).
    if "verdict" in result or ("found" in result
                                and "settled" in result):
        if "unavailable" in low or "not enabled" in low:
            return 503
        return None
    upstream = result.get("upstream_status")
    if isinstance(upstream, int):
        if upstream == 429 or upstream >= 500:
            return 503
        if upstream == 404:
            return 404
        if upstream in (400, 422):
            return 400
        if upstream >= 400:
            return 502
    import re as _re_err
    m = _re_err.search(r"upstream http (\d{3})", low)
    if m:
        code = int(m.group(1))
        if code == 429 or code >= 500:
            return 503
        if code == 404:
            return 404
        return 502
    if any(s in low for s in (
            "invalid", "malformed", "must be", "must include",
            "must carry", "body must", "json body required",
            "expected a", "expected an", "identify the call",
            "unsupported", "not a contract", "is not an spl",
            "is not a stake", "warmup period", "pass drops",
            "pass ripple_time")):
        return 400
    if any(s in low for s in (
            "not found", "notfound", "unknown", "not available",
            "no dex pairs", "no pairs", "no pools", "no pool",
            "no trading pool", "has no", "no price for",
            "no metadata for", "no chainlink feed", "no pyth feed",
            "no geckoterminal", "not the base asset",
            "not an aave", "not in the current validator",
            "no clob token", "does not exist", "no such",
            "no predicted funding", "no hyperliquid perp",
            "pairs for token", "pools for", "no polygon pairs")):
        return 404
    if any(s in low for s in (
            "unavailable", "not enabled", "timeout", "timed out",
            "rate limit", "too many requests", "toobusy",
            "slowdown", "nonetwork", "could not fetch",
            "could not read", "could not resolve",
            "no eth price available", "no sol price available")):
        return 503
    return 502


def _wrap_handler(handler):
    """Wrap a registry handler so an error dict answers non-200
    (see block comment). Signature preserved for FastAPI binding;
    non-dict / Response results pass through untouched."""
    import functools as _functools
    import inspect as _inspect_sig
    from fastapi.responses import JSONResponse as _JSONResponse

    @_functools.wraps(handler)
    async def wrapped(*args, **kwargs):
        try:
            result = handler(*args, **kwargs)
            if _inspect_sig.isawaitable(result):
                result = await result
        except ValueError as exc:
            # e.g. checksum/int parsing of a caller-supplied
            # address/id: invalid input, not a server fault.
            return _JSONResponse(
                {"error": "invalid input: " + _safe_err(exc)},
                status_code=400,
                headers={"x-manteclaw-not-charged": "true"})
        except Exception as exc:
            print(f"[error-status] handler failure "
                  f"{handler.__name__}: {exc!r}", flush=True)
            return _JSONResponse(
                {"error": "handler failure (upstream); "
                          "payment not taken"},
                status_code=502,
                headers={"x-manteclaw-not-charged": "true"})
        status = _error_status(result)
        if status is not None:
            return _JSONResponse(
                result, status_code=status,
                headers={"x-manteclaw-not-charged": "true"})
        return result

    wrapped.__signature__ = _inspect_sig.signature(handler)
    return wrapped


for _e in sorted(REGISTRY,
                 key=lambda e: (e["path"].count("{"), e["path"])):
    app.get(_e["path"])(_wrap_handler(_e["handler"]))
    app.add_api_route(_e["path"], _wrap_handler(_e["handler"]),
                      methods=["HEAD"], include_in_schema=False)


# ===== discovery output schemas (Phase A) =====
# output_schemas.json is generated by gen_output_schemas.py from
# REAL handler responses. It feeds the manifest's per-resource
# outputSchema/example fields and the Bazaar discovery extension
# attached to each route's 402.

try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "output_schemas.json")) as _f:
        _OUTPUT_SCHEMAS = json.load(_f)
except Exception:
    _OUTPUT_SCHEMAS = {}

from x402.extensions.bazaar import OutputConfig as _OutputConfig  # noqa: E402
from x402.extensions.bazaar import declare_discovery_extension as _declare_discovery  # noqa: E402

_JSON_TYPES = {str: "string", int: "integer", float: "number",
               bool: "boolean"}

# Byte budget for one route's serialized Bazaar discovery extension
# (the Cardano fix, Dec 10, 2026): oversized examples produced
# 85-115 KB PAYMENT-REQUIRED headers that intermediaries hang on.
# Declarations over budget shed the example first, then the schema.
_EXT_BUDGET = 24000



# ===== Bazaar 402 header cap (Dec 25, 2026, SubscribeScout report) =====
# Full output examples embedded in extensions.bazaar made
# PAYMENT-REQUIRED headers up to ~36 KB, over the 8 KB header
# defaults of common proxies (nginx/Envoy), so header-first
# clients behind them fail before paying. The 402 declaration is
# now capped: example trimmed to a snippet first, then the output
# schema reduced to its top-level fields (names + types +
# required preserved). Full example + full schema stay in the
# /.well-known/x402 manifest and catalog, unchanged.
_EXT_CAP_BYTES = 1200


def _trim_example(value, budget=500):
    """Recursively trim an example value to ~budget JSON bytes,
    preserving top-level keys and value types."""
    import json as _cap_json

    def _trim(v, depth):
        if isinstance(v, str):
            return v[:80]
        if isinstance(v, list):
            return [_trim(x, depth + 1) for x in v[:2]]
        if isinstance(v, dict):
            if depth >= 3:
                return {}
            return {k: _trim(x, depth + 1)
                    for k, x in list(v.items())[:8]}
        return v

    if not isinstance(value, dict) or not value:
        return value
    out = {}
    for k, v in value.items():
        out[k] = _trim(v, 1)
        if len(_cap_json.dumps(out)) > budget:
            out.pop(k)
            break
    return out or {"status": "ok"}


def _cap_output_schema(schema):
    """Reduce an output schema to top-level fields (name, type,
    required). Nested shape stays in the manifest's full schema."""
    if not isinstance(schema, dict):
        return {"type": "object"}
    props = schema.get("properties")
    if not isinstance(props, dict) or not props:
        return {"type": schema.get("type", "object")}
    capped = {}
    for name, spec in props.items():
        t = spec.get("type", "object") if isinstance(spec, dict) else "object"
        capped[name] = {"type": t}
    out = {"type": "object", "properties": capped}
    req = [r for r in schema.get("required", []) if r in capped]
    if req:
        out["required"] = req
    return out


def _cap_bazaar_ext(ext):
    """Cap one route's serialized bazaar extension for the 402
    header path. Stages: (1) example -> snippet, (2) output
    schema -> top-level fields, (3) drop example properties /
    schema properties until under _EXT_CAP_BYTES."""
    import json as _cap_json
    try:
        bazaar = ext["bazaar"]
        info_out = bazaar["info"]["output"]
        schema_out = (bazaar["schema"]["properties"]["output"]
                      ["properties"]["example"])
    except Exception:
        return ext
    if len(_cap_json.dumps(ext)) <= _EXT_CAP_BYTES:
        return ext
    info_out["example"] = _trim_example(info_out.get("example"))
    if len(_cap_json.dumps(ext)) <= _EXT_CAP_BYTES:
        return ext
    capped = _cap_output_schema(schema_out)
    bazaar["schema"]["properties"]["output"]["properties"]["example"] = capped
    # Still over (very many top-level fields): shed trailing
    # example keys, then trailing schema properties.
    example = info_out.get("example")
    while (len(_cap_json.dumps(ext)) > _EXT_CAP_BYTES
           and isinstance(example, dict) and len(example) > 1):
        example.pop(next(reversed(example)))
    props = capped.get("properties", {})
    while (len(_cap_json.dumps(ext)) > _EXT_CAP_BYTES
           and len(props) > 1):
        props.pop(next(reversed(props)))
        if "required" in capped:
            capped["required"] = [r for r in capped["required"]
                                   if r in props]
    return ext


# Path-param example values for the seven routes whose stored
# output_schemas.json entry has no input_example (SovereignBench
# report, Dec 26, 2026). Values are the same worked examples the
# Cardano manifest publishes for these chain-agnostic routes.
_PATH_EXAMPLE_FALLBACK = {
    "/predict/event/{slug}":
        {"slug": "will-satoshi-move-any-bitcoin-in-2026"},
    "/predict/market/{slug}/odds":
        {"slug": "will-satoshi-move-any-bitcoin-in-2026"},
    "/predict/market/{slug}/history":
        {"slug": "will-satoshi-move-any-bitcoin-in-2026"},
    "/perps/{coin}": {"coin": "BTC"},
    "/perps/funding/predicted/{coin}": {"coin": "BTC"},
    "/premium/agent-jobs/{source}": {"source": "taskmarket"},
    "/receipts/status/{call_id}":
        {"call_id": "950f1a9f-7c02-4ddf-89ee-b5d37b254132"},
}


def _input_example_for(entry):
    info = _OUTPUT_SCHEMAS.get(entry["path"]) or {}
    merged = dict(_PATH_EXAMPLE_FALLBACK.get(entry["path"]) or {})
    merged.update(info.get("input_example") or {})
    return merged


def _bazaar_extension(entry):
    info = _OUTPUT_SCHEMAS.get(entry["path"]) or {}
    props, required = {}, []
    stored_input = _input_example_for(entry)
    example_input = {}
    for pname, param in _inspect.signature(entry["handler"]).parameters.items():
        props[pname] = {"type": _JSON_TYPES.get(param.annotation, "string")}
        if param.default is _inspect.Parameter.empty:
            required.append(pname)
            if pname in stored_input:
                example_input[pname] = stored_input[pname]
    example = info.get("output_example")
    if example is None:
        example = {"status": "ok"}
    schema = info.get("output_schema")
    ext = _declare_discovery(
        input=example_input or None,
        input_schema={"properties": props, "required": required},
        output=_OutputConfig(example=example, schema=schema),
    )
    return _cap_bazaar_ext(ext)


# ===== Extra USD stablecoins (added Dec 26, 2026, Alex approved) =====
# Generalises the Base server's extra-token pattern (server-v5.py
# _EXTRA_TOKENS) to Polygon: each live token below gets an additional
# accepts option on every paid route, priced from the route's USD
# price at a live USD rate, rounded UP to 0.0001-token granularity so
# an option never undercharges versus the USD price. Rates are seeded
# at import (DexScreener local pairs + CoinGecko global, DefiLlama
# fallback when CoinGecko misses — the Dec 26, 2026 Base lesson:
# consolidated startup seeds every rail at once, CoinGecko
# rate-limits, and a token must not stay dark for the process
# lifetime) and refreshed hourly. Fail-closed: a token whose seed
# fails (after retries) is simply not offered — a wrong price is
# never served, and health/manifest/catalog only ever list live
# tokens. Kill switches mirror Base: PERMIT2_ENABLED=0 turns the
# whole Permit2 group off; each token also keeps its own
# <SYM>_ENABLED=0 switch. USDC is unaffected by all of them.
#
# Addresses/decimals/methods verified ON-CHAIN Dec 26, 2026 via
# public Polygon RPC (polygon-bor-rpc.publicnode.com, chainId 137),
# implementation bytecode selector checks, DOMAIN_SEPARATOR
# recomputation at chainId 137, and expired-authorization probes:
#   USDT 0xc2132D05D31c914a87C6611C10748AEb04B58e8F — Polygon's
#     mapped-token list address; on-chain name()/symbol() are now
#     "USDT0" (the contract was upgraded to USDT0 in place),
#     decimals()=6. Implementation 0x90040487a6c9f949c4f07cadcfb0f
#     3b8eeab4229 has NO transferWithAuthorization/receiveWith
#     Authorization selectors (no EIP-3009) but does have EIP-2612
#     permit. Accepted via Permit2 (extra.assetTransferMethod=
#     "permit2", no name/version — the buyer signs against the
#     Permit2 contract's domain with the x402ExactPermit2Proxy as
#     spender; a one-time Permit2 allowance is needed, which the
#     EIP-2612 permit can gas-sponsor where the facilitator
#     advertises eip2612GasSponsoring, as PayAI does).
#   DAI 0x8f3Cf7ad23Cd3CaDbD9735AFf958023239c6A063 — Polygon's
#     mapped-token list address; name()="(PoS) Dai Stablecoin",
#     symbol()="DAI", decimals()=18. Implementation
#     0x490e379c9cff64944be82b849f8fd5972c7999a7 has neither
#     EIP-3009 nor EIP-2612 permit selectors. Accepted via Permit2
#     (one-time Permit2 allowance required, no permit shortcut).
#   PYUSD 0x99aF3EeA856556646C98c8B9b2548Fe815240750 — Paxos's
#     published Polygon PoS deployment; name()="PayPal USD",
#     symbol()="PYUSD", decimals()=6. Implementation
#     0xd5d13b5b6c2caac5e8ea1485cec6f690dbfab69b bytecode contains
#     both EIP-3009 selector pairs, an expired-authorization probe
#     reverts inside the function, and DOMAIN_SEPARATOR matches
#     ONLY ("PayPal USD", "1") at chainId 137. EIP-3009 accepted.
#   AUSD 0x00000000eFE302BEAA2b3e6e1b18d08D69a9012a — Agora's
#     published Polygon contract (same vanity address as Base);
#     name()="AUSD", decimals()=6, same implementation as Base
#     (0xc1e3C7D486d6A92fBE920232E439EeC2cEb112dA) with both
#     EIP-3009 selector pairs; eip712Domain() and DOMAIN_SEPARATOR
#     recomputation agree the domain is ("Agora Dollar", "1") at
#     chainId 137. EIP-3009 accepted.
# Canonical Permit2 (0x000000000022D473030F116dDEE9F6B43aC78BA3)
# is deployed on Polygon (9,152 bytes of code, DOMAIN_SEPARATOR
# readable, verified in the same probe).
# Facilitator evidence Dec 26, 2026: PayAI /supported lists v2
# exact on eip155:137 plus eip2612GasSponsoring /
# erc20ApprovalGasSponsoring extensions, and dummy-signature
# /verify probes for all four assets were processed to the
# signature check (PYUSD/AUSD: invalid_exact_evm_signature,
# identical to the USDC control) or the Permit2 spender check
# (USDT/DAI: invalid_permit2_spender for a dummy spender) — i.e.
# PayAI handles every asset/method here. Non-USDC still never
# routes to the Polygon Labs facilitator (USDC-only; see
# DualFacilitatorClient below).

_EXTRA_TOKENS = {
    "USDT": {
        "address": "0xc2132D05D31c914a87C6611C10748AEb04B58e8F",
        "eip712_name": None,
        "eip712_version": None,
        "decimals": 6,
        "enabled_env": "USDT_ENABLED",
        "band": (0.95, 1.05),
        "method": "permit2",
    },
    "DAI": {
        "address": "0x8f3Cf7ad23Cd3CaDbD9735AFf958023239c6A063",
        "eip712_name": None,
        "eip712_version": None,
        "decimals": 18,
        "enabled_env": "DAI_ENABLED",
        "band": (0.90, 1.10),
        "method": "permit2",
    },
    "PYUSD": {
        "address": "0x99aF3EeA856556646C98c8B9b2548Fe815240750",
        "eip712_name": "PayPal USD",
        "eip712_version": "1",
        "decimals": 6,
        "enabled_env": "PYUSD_ENABLED",
        "band": (0.90, 1.10),
        "method": "eip3009",
    },
    "AUSD": {
        "address": "0x00000000eFE302BEAA2b3e6e1b18d08D69a9012a",
        "eip712_name": "Agora Dollar",
        "eip712_version": "1",
        "decimals": 6,
        "enabled_env": "AUSD_ENABLED",
        "band": (0.90, 1.10),
        "method": "eip3009",
    },
}
PERMIT2_ENABLED = os.environ.get("PERMIT2_ENABLED", "1").strip().lower() not in (
    "0", "false", "no", "off",
)
for _tcfg in _EXTRA_TOKENS.values():
    _tcfg["enabled"] = os.environ.get(
        _tcfg["enabled_env"], "1"
    ).strip().lower() not in ("0", "false", "no", "off") and (
        _tcfg.get("method") != "permit2" or PERMIT2_ENABLED
    )
    _tcfg["fx"] = {"usd_per_token": None, "fetched_at": 0.0, "source": None}
    _tcfg["live"] = False
    # Defensive only: used if a price is ever requested with an empty
    # cache (unreachable while the route builder gates on "live").
    # Above any plausible USD-stablecoin price so it cannot undercharge.
    _tcfg["last_resort_usd"] = 0.90

_TOKEN_FX_REFRESH_SECONDS = 3600

# Quote assets that make a DexScreener pair a direct peg read: the
# known USD stablecoins on Polygon (USDC + the extra tokens).
_USD_STABLE_QUOTES = {USDC.lower()} | {
    _tcfg["address"].lower() for _tcfg in _EXTRA_TOKENS.values()
}


def _weighted_median_rate(pairs):
    """Liquidity-weighted median priceUsd of DexScreener pairs."""
    rows = []
    for p in pairs:
        try:
            price = float(p.get("priceUsd"))
            liq = float((p.get("liquidity") or {}).get("usd") or 0)
        except (TypeError, ValueError):
            continue
        if price > 0 and liq > 0:
            rows.append((price, liq))
    if not rows:
        return None
    rows.sort()
    half = sum(liq for _price, liq in rows) / 2
    acc = 0.0
    for price, liq in rows:
        acc += liq
        if acc >= half:
            return price
    return rows[-1][0]


def _xtoken_rate_from_dex_pairs(cfg, pairs):
    """USD per token from DexScreener pairs where the token is the
    base. Prefer pairs quoted in a known USD stablecoin (a direct
    peg read) and take the liquidity-weighted median, never a single
    pool's price (Base Dec 24, 2026 lesson: the deepest USDT pair
    alone priced Base USDT at $1.025 off a thin non-stable quote)."""
    if not pairs:
        return None
    lo, hi = cfg["band"]

    def _in_band(p):
        try:
            return lo <= float(p.get("priceUsd")) <= hi
        except (TypeError, ValueError):
            return False

    base_pairs = [
        p for p in pairs
        if p.get("chainId") == "polygon"
        and (p.get("baseToken") or {}).get("address", "").lower()
        == cfg["address"].lower()
        and _in_band(p)
    ]
    if not base_pairs:
        return None
    stable_quoted = [
        p for p in base_pairs
        if (p.get("quoteToken") or {}).get("address", "").lower()
        in _USD_STABLE_QUOTES
    ]
    return _weighted_median_rate(stable_quoted or base_pairs)


def _xtoken_combine_rates(local_rate, global_rate):
    """Sane conversion rate from a local (DexScreener) and a global
    (CoinGecko/DefiLlama) candidate. Both present: median with the
    $1 peg, so one wrong source cannot move the rate (a genuine
    depeg both sources agree on still passes through). One present:
    clamp to within 1% of peg — a lone thin-pool read must not
    undercharge. Local/global disagreement over 2% withholds the
    option (seed) or keeps the last good rate (refresh)."""
    cands = [r for r in (local_rate, global_rate) if r]
    if not cands:
        return None
    if len(cands) == 2:
        if abs(local_rate / global_rate - 1) > 0.02:
            return None
        return sorted([local_rate, global_rate, 1.0])[1]
    return min(max(cands[0], 0.99), 1.01)


def _xtoken_rate_from_coingecko(cfg, data):
    """USD per token from a CoinGecko token_price/polygon-pos
    response."""
    try:
        rate = float(data[cfg["address"].lower()]["usd"])
    except Exception:
        return None
    lo, hi = cfg["band"]
    return rate if lo <= rate <= hi else None


def _xtoken_rate_from_defillama(cfg, data):
    """USD per token from a DefiLlama coins.llama.fi prices response
    (global fallback when CoinGecko misses / rate-limits)."""
    try:
        want = f"polygon:{cfg['address']}".lower()
        coin = next(v for k, v in data["coins"].items()
                    if k.lower() == want)
        rate = float(coin["price"])
        if float(coin.get("confidence") or 0) < 0.5:
            return None
    except Exception:
        return None
    lo, hi = cfg["band"]
    return rate if lo <= rate <= hi else None


def _xtoken_get_json(url):
    return _sync_get_json_capped(url, timeout=8.0)


def _xtoken_rate_sync_fetch(sym, cfg):
    """Blocking USD-per-token fetch: DexScreener AND CoinGecko
    (DefiLlama when CoinGecko misses), combined by
    _xtoken_combine_rates (median with peg)."""
    local_rate = global_rate = None
    global_src = "coingecko"
    try:
        data = _xtoken_get_json(
            "https://api.dexscreener.com/latest/dex/tokens/"
            + cfg["address"])
        if data:
            local_rate = _xtoken_rate_from_dex_pairs(
                cfg, data.get("pairs"))
    except Exception:
        pass
    try:
        data = _xtoken_get_json(
            "https://api.coingecko.com/api/v3/simple/token_price/"
            "polygon-pos?contract_addresses=" + cfg["address"]
            + "&vs_currencies=usd")
        if data:
            global_rate = _xtoken_rate_from_coingecko(cfg, data)
    except Exception:
        pass
    if not global_rate:
        try:
            data = _xtoken_get_json(
                "https://coins.llama.fi/prices/current/polygon:"
                + cfg["address"])
            if data:
                global_rate = _xtoken_rate_from_defillama(cfg, data)
                if global_rate:
                    global_src = "defillama"
        except Exception:
            pass
    rate = _xtoken_combine_rates(local_rate, global_rate)
    if rate:
        src = "+".join(s for s, r in (("dexscreener", local_rate),
                                      (global_src, global_rate)) if r)
        return rate, src + " median-peg"
    return None, None


def _xtoken_seed_fx_caches():
    """Seed each enabled token's FX cache at import, retrying
    failures (3 attempts total, 3s/6s backoff, Base Dec 25, 2026
    pattern). A token whose seed still fails stays not-live and is
    not offered (USDC unaffected); a wrong price is never served.
    Do NOT flip "live" in the refresh loop instead: routes are
    built once at import, so health/manifest would claim an accept
    the 402s do not carry."""
    _pending = [(sym, cfg) for sym, cfg in _EXTRA_TOKENS.items()
                if cfg["enabled"]]
    for _attempt in range(3):
        _failed = []
        for sym, cfg in _pending:
            rate, source = _xtoken_rate_sync_fetch(sym, cfg)
            if rate:
                cfg["fx"].update(usd_per_token=rate,
                                 fetched_at=time.time(), source=source)
                cfg["live"] = True
                print(
                    f"[xtoken] {sym} FX seeded: 1 {sym} = ${rate:.4f} "
                    f"(via {source})",
                    file=sys.stderr,
                )
            else:
                _failed.append((sym, cfg))
        _pending = _failed
        if not _pending:
            return
        if _attempt < 2:
            time.sleep(3 * (_attempt + 1))
    for sym, cfg in _pending:
        print(
            f"[xtoken] {sym} FX seed fetch failed; not offering {sym}",
            file=sys.stderr,
        )


async def _xtoken_fx_refresh_loop():
    """Refresh the extra-token FX caches hourly; failures keep the
    last good rate (same contract as the Base loops)."""
    while True:
        await asyncio.sleep(_TOKEN_FX_REFRESH_SECONDS)
        for sym, cfg in _EXTRA_TOKENS.items():
            if not cfg["live"]:
                continue
            try:
                rate, source = await asyncio.to_thread(
                    _xtoken_rate_sync_fetch, sym, cfg)
            except Exception:
                rate, source = None, None
            if rate:
                cfg["fx"].update(usd_per_token=rate,
                                 fetched_at=time.time(), source=source)
            else:
                print(
                    f"[xtoken] {sym} FX refresh failed; "
                    "keeping last good rate",
                    file=sys.stderr,
                )


def _xtoken_atomic_amount(cfg, usd_price):
    """Atomic amount for a USD price (float, e.g. 0.01), converted
    at the cached rate and rounded UP to 0.0001-token granularity
    so the option never undercharges versus the USD price."""
    rate = cfg["fx"]["usd_per_token"]
    if not rate or time.time() - cfg["fx"].get("fetched_at", 0) > 6 * 3600:
        rate = cfg["band"][0]  # stale FX expires to band-low (audit)
    usd = float(str(usd_price).lstrip("$"))
    gran = 10 ** (cfg["decimals"] - 4)
    atomic = math.ceil((usd / rate) * (10 ** cfg["decimals"]) / gran) * gran
    return str(int(atomic))


def _xtoken_extra(cfg):
    """The accepts `extra` for one extra token: Permit2 tokens carry
    assetTransferMethod="permit2" and NO name/version (the buyer
    signs against the Permit2 domain, Base pattern); EIP-3009
    tokens carry their verified EIP-712 domain."""
    if cfg.get("method") == "permit2":
        return {"assetTransferMethod": "permit2"}
    return {"name": cfg["eip712_name"], "version": cfg["eip712_version"]}


def _xtoken_dynamic_price(sym, usd_price):
    """DynamicPrice callable for one route's extra-token accepts
    option, resolved per request from the cached rate."""
    cfg = _EXTRA_TOKENS[sym]

    def _price(_ctx):
        return AssetAmount(
            asset=cfg["address"],
            amount=_xtoken_atomic_amount(cfg, usd_price),
            extra=_xtoken_extra(cfg))

    return _price


def _accepted_assets():
    """Accepted payment assets right now: USDC first (unchanged),
    then each live extra token. Only live tokens are ever listed,
    so discovery never claims an accept the 402s do not carry."""
    assets = [{"symbol": "USDC", "network": NETWORK, "asset": USDC,
               "decimals": 6, "method": "eip3009"}]
    for sym, cfg in _EXTRA_TOKENS.items():
        if cfg["live"]:
            assets.append({
                "symbol": sym, "network": NETWORK,
                "asset": cfg["address"], "decimals": cfg["decimals"],
                "method": cfg["method"],
                "usd_rate": cfg["fx"]["usd_per_token"],
            })
    return assets


def _accepted_symbols():
    return [a["symbol"] for a in _accepted_assets()]


def _assets_text():
    """Human-readable accepted-asset list for prose surfaces."""
    parts = ["USDC"]
    for sym, cfg in _EXTRA_TOKENS.items():
        if cfg["live"]:
            parts.append(
                sym + (" (Permit2)" if cfg["method"] == "permit2"
                       else ""))
    return ", ".join(parts)


_xtoken_seed_fx_caches()


# ===== facilitators =====
# DualFacilitatorClient (adapted from the Base server): the resource
# server sees ONE client; internally verify/settle route to exactly
# one real facilitator.
#
# - Routing is deterministic: the Polygon Labs facilitator is the
#   primary for USDC requirements; CDP (when configured) and PayAI
#   follow in preference order.
# - Exception (Dec 26, 2026, extra stablecoins): the Polygon Labs
#   facilitator is USDC-only, so a requirement naming any non-USDC
#   asset NEVER routes to it — not as the pick, not as a verify
#   fallback, not as a settle gas-failure failover. Non-USDC routes
#   to the first active client in NON_USDC_FACILITATOR_PREFERENCE
#   (PayAI, then CDP — the Base EURC preference pattern; PayAI
#   /verify probes for USDT/DAI/PYUSD/AUSD all reached the
#   signature/spender check on Dec 26, 2026). If neither is active
#   the payment fails closed rather than touching Polygon Labs.
# - verify: if the chosen client RAISES (transport/HTTP error), walk
#   the remaining eligible clients in preference order until one
#   answers. A normal response — even is_valid=False — is returned
#   as-is. The answering client is recorded per resource so settle
#   pairs with the facilitator that verified.
# - settle: NO fallback, ever (double-settle risk). It goes to the
#   client recorded at verify time for the resource, else the pick
#   (sole exception: the facilitator-gas failover below, which
#   walks eligible clients only).
# - get_supported: merged across active clients.

from x402 import x402ResourceServer  # noqa: E402
from x402.http import HTTPFacilitatorClient, FacilitatorConfig  # noqa: E402
from x402.http.middleware.fastapi import payment_middleware  # noqa: E402
from x402.http.types import PaymentOption, RouteConfig  # noqa: E402
from x402.mechanisms.evm.exact.server import ExactEvmScheme  # noqa: E402
from x402.schemas import AssetAmount, SupportedResponse  # noqa: E402


# Facilitators in preference order for non-USDC payments (see the
# routing exception above). PayAI first, CDP second.
NON_USDC_FACILITATOR_PREFERENCE = ("payai", "cdp")


class DualFacilitatorClient:
    def __init__(self, clients):
        # clients: list of (name, FacilitatorClient) in preference order
        self._clients = list(clients)
        self._verified_by = {}  # resource key -> client index
        self._lock = threading.Lock()

    @staticmethod
    def _resource_key(payload, requirements) -> str:
        res = getattr(requirements, "resource", None)
        if isinstance(res, str) and res:
            return res
        if res is not None and getattr(res, "url", None):
            return res.url
        pres = getattr(payload, "resource", None)
        if pres is not None and getattr(pres, "url", None):
            return pres.url
        if isinstance(pres, str) and pres:
            return pres
        try:
            return requirements.model_dump_json(by_alias=True)
        except Exception:
            return str(requirements)

    @staticmethod
    def _is_non_usdc(requirements) -> bool:
        asset = getattr(requirements, "asset", None)
        return (isinstance(asset, str) and bool(asset)
                and asset.lower() != USDC.lower())

    def _eligible(self, requirements):
        """Client indices allowed to see this requirement, in
        preference order. Non-USDC excludes the Polygon Labs
        facilitator entirely (USDC-only); USDC keeps every client,
        Polygon Labs first."""
        if self._is_non_usdc(requirements):
            order = []
            for preferred in NON_USDC_FACILITATOR_PREFERENCE:
                for idx, (name, _client) in enumerate(self._clients):
                    if name == preferred and idx not in order:
                        order.append(idx)
            return order
        return list(range(len(self._clients)))

    def _pick(self, payload, requirements) -> int:
        eligible = self._eligible(requirements)
        if not eligible:
            # Fail closed: never hand a non-USDC payment to the
            # USDC-only Polygon Labs facilitator.
            raise RuntimeError(
                "no facilitator available for non-USDC asset "
                f"{getattr(requirements, 'asset', None)!r}")
        return eligible[0]  # deterministic primary

    async def verify(self, payload, requirements):
        idx = self._pick(payload, requirements)
        order = [idx] + [i for i in self._eligible(requirements)
                         if i != idx]
        first_error = None
        for pos, i in enumerate(order):
            name, client = self._clients[i]
            try:
                result = await client.verify(payload, requirements)
                if not getattr(result, "is_valid", False):
                    if _receipts is not None:
                        _receipts.note_payment_rejection(
                            "verify", "polygon", name,
                            getattr(result, "invalid_reason", None),
                            getattr(result, "invalid_message", None))
                with self._lock:
                    self._verified_by[self._resource_key(
                        payload, requirements)] = i
                    if len(self._verified_by) > 5000:
                        self._verified_by.clear()
                return result
            except Exception as exc:
                if first_error is None:
                    first_error = exc
                if pos + 1 < len(order):
                    print(f"[facilitator] verify via {name} raised; "
                          f"falling back to "
                          f"{self._clients[order[pos + 1]][0]}",
                          file=sys.stderr)
        raise first_error

    async def settle(self, payload, requirements):
        key = self._resource_key(payload, requirements)
        with self._lock:
            idx = self._verified_by.get(key)
        if idx is None or idx not in self._eligible(requirements):
            idx = self._pick(payload, requirements)
        # No fallback on exceptions or ordinary failures: see class
        # docstring (double-settle risk). Sole exception (Dec 21,
        # 2026): a facilitator-gas failure means the payment is
        # valid and NOTHING was broadcast, so failing over with the
        # same single-use authorization cannot double-pay. Alert
        # and walk the remaining facilitators; never send the
        # buyer back to re-sign.
        order = [idx] + [i for i in self._eligible(requirements)
                         if i != idx]
        result = None
        for pos, i in enumerate(order):
            name, client = self._clients[i]
            result = await client.settle(payload, requirements)
            if (_receipts is not None
                    and _receipts.is_facilitator_gas_failure(result)):
                _receipts.note_facilitator_gas(
                    "polygon", name,
                    getattr(result, "error_reason", None))
                if pos + 1 < len(order):
                    continue
            break
        # Facilitator-trust guard (audit Dec 27, 2026): success
        # without a tx hash / matching network is not settlement
        # proof — fail closed with do-not-repay.
        if result is not None and getattr(result, "success", False):
            _tx = str(getattr(result, "transaction", "") or "")
            _net = str(getattr(result, "network", "") or "")
            _req_net = str(getattr(requirements, "network", "") or "")
            if not _tx or (_net and _req_net and _net != _req_net):
                result = result.model_copy(update={
                    "success": False,
                    "error_reason": "settlement_unresolved_do_not_repay",
                    "error_message": (
                        "Facilitator reported success without a "
                        "matching transaction. The payment may have "
                        "settled — do NOT pay again.")})
        if (result is not None
                and not getattr(result, "success", False)
                and _receipts is not None
                and not _receipts.is_facilitator_gas_failure(result)):
            _receipts.note_payment_rejection(
                "settle", "polygon", name,
                getattr(result, "error_reason", None),
                getattr(result, "error_message", None))
        return result

    def get_supported(self):
        kinds, seen = [], set()
        extensions, signers = [], {}
        first_error = None
        answered = 0
        for name, client in self._clients:
            try:
                supported = client.get_supported()
            except Exception as exc:
                print(f"[facilitator] get_supported from {name} "
                      f"failed: {exc}", file=sys.stderr)
                if first_error is None:
                    first_error = exc
                continue
            answered += 1
            for kind in supported.kinds:
                key = (str(kind.network), kind.scheme, kind.x402_version)
                if key not in seen:
                    seen.add(key)
                    kinds.append(kind)
            for ext in supported.extensions:
                if ext not in extensions:
                    extensions.append(ext)
            for family, addrs in (supported.signers or {}).items():
                bucket = signers.setdefault(family, [])
                for addr in addrs:
                    if addr not in bucket:
                        bucket.append(addr)
        if answered == 0 and first_error is not None:
            raise first_error
        return SupportedResponse(kinds=kinds, extensions=extensions,
                                 signers=signers)


def _fac_label(url: str) -> str:
    if "payai" in url:
        return "payai"
    if "polygon.technology" in url:
        return "polygon"
    return "facilitator"


_facilitator_clients = [
    (_fac_label(FACILITATOR_URL), HTTPFacilitatorClient(
        FacilitatorConfig(url=FACILITATOR_URL, timeout=30.0))),
]

# Coinbase CDP — optional second facilitator (Polygon is in CDP's
# supported networks). Built only when both CDP keys are in the
# environment (Fly secrets — never in code), mirroring the Base
# server; a broken CDP setup must not kill the other facilitators.
_cdp_key_id = os.environ.get("CDP_API_KEY_ID")
_cdp_key_secret = os.environ.get("CDP_API_KEY_SECRET")
if _cdp_key_id and _cdp_key_secret:
    try:
        from cdp.x402 import create_facilitator_config as _cdp_cfg
        _facilitator_clients.append((
            "cdp", HTTPFacilitatorClient(_cdp_cfg(_cdp_key_id,
                                                   _cdp_key_secret))))
        print("[facilitator] CDP client active", file=sys.stderr)
    except Exception as _exc:
        print(f"[facilitator] CDP client disabled (init failed): {_exc}",
              file=sys.stderr)

_facilitator_clients.append(
    (_fac_label(FACILITATOR_FALLBACK_URL), HTTPFacilitatorClient(
        FacilitatorConfig(url=FACILITATOR_FALLBACK_URL, timeout=30.0))))

print(f"[facilitator] active: "
      f"{[name for name, _ in _facilitator_clients]}", file=sys.stderr)

_dual_client = DualFacilitatorClient(_facilitator_clients)
_resource_server = x402ResourceServer(_dual_client)
_resource_server.register(NETWORK, ExactEvmScheme())


def _middleware_pattern(path: str) -> str:
    """FastAPI '{param}' -> x402 ':param' (single-segment match)."""
    return _re.sub(r"\{(\w+)\}", r":\1", path)


def _resource_for(path: str) -> str:
    """The resource is the route's full colon-template path, made
    absolute with PUBLIC_BASE_URL (CDP Bazaar requires https://).
    Declaring the full template (e.g. /chain/block/:number) is what
    lets Bazaar routeTemplate matching pass for parameterized
    routes; truncating at the first parameter (the old convention)
    published dead or wrong resource URLs for 80 of 227 manifest
    entries (SovereignBench report, verified Dec 25, 2026). Mirrors
    the Base rail's _resource_for."""
    return PUBLIC_BASE_URL + _middleware_pattern(path)


def _route_accepts(entry):
    """The accepts options for one route, in wire order: primary
    USDC first (unchanged), then each live extra token priced by
    DynamicPrice from the cached FX rate. Shared shape with the
    manifest builder (_manifest_accepts) so the two never drift."""
    accepts = [PaymentOption(
        scheme="exact",
        price=AssetAmount(
            asset=USDC, amount=atomic_for(entry["price"]),
            extra={"name": USDC_EIP712_NAME,
                   "version": USDC_EIP712_VERSION}),
        network=NETWORK, pay_to=PAY_TO, max_timeout_seconds=600,
        extra={})]
    for _sym, _tcfg in _EXTRA_TOKENS.items():
        if _tcfg["live"]:
            accepts.append(PaymentOption(
                scheme="exact",
                price=_xtoken_dynamic_price(_sym, entry["price"]),
                network=NETWORK, pay_to=PAY_TO,
                max_timeout_seconds=600, extra={}))
    return accepts


def _manifest_accepts(entry):
    """Manifest twin of _route_accepts: same options/order, amounts
    resolved at manifest-build time from the same cached rates the
    402 DynamicPrice callables read."""
    accepts = [{"scheme": "exact", "network": NETWORK,
                "asset": USDC, "amount": atomic_for(entry["price"]),
                "payTo": PAY_TO, "maxTimeoutSeconds": 600,
                "extra": {"name": USDC_EIP712_NAME,
                          "version": USDC_EIP712_VERSION}}]
    for _sym, _tcfg in _EXTRA_TOKENS.items():
        if _tcfg["live"]:
            accepts.append({
                "scheme": "exact", "network": NETWORK,
                "asset": _tcfg["address"],
                "amount": _xtoken_atomic_amount(_tcfg, entry["price"]),
                "payTo": PAY_TO, "maxTimeoutSeconds": 600,
                "extra": _xtoken_extra(_tcfg)})
    return accepts


_routes = {}
for _e in REGISTRY:
    _accepts = _route_accepts(_e)
    _cfg = RouteConfig(
        accepts=_accepts, resource=_resource_for(_e["path"]),
        description=_e["description"], mime_type="application/json",
        extensions=_bazaar_extension(_e))
    _routes[f"GET {_middleware_pattern(_e['path'])}"] = _cfg
    # HEAD twin (Base precedent, Alex approved 2026-11-21): directory
    # probers probe with HEAD and must see the 402 terms.
    _routes[f"HEAD {_middleware_pattern(_e['path'])}"] = _cfg

_pay = payment_middleware(_routes, _resource_server)


@app.on_event("startup")
async def _xtoken_fx_refresher():
    """Keep the extra-token FX caches fresh (hourly) for the
    dynamic prices; only live tokens refresh (seed contract)."""
    if any(_tcfg["live"] for _tcfg in _EXTRA_TOKENS.values()):
        asyncio.create_task(_xtoken_fx_refresh_loop())


# ===== Workstream E: SIWX browse-free sessions (EIP-4361) =====
# Bitrefill-style sign-in-to-browse-free, ported from the Base
# server with the Solana rail's stateless-nonce fix: nonces are
# self-validating HMAC tokens (no server-side store), so they
# verify on any machine given the shared SIWX_SESSION_SECRET Fly
# secret; a per-machine used-nonce set is a replay guard on top.
# Sessions are HMAC-signed tokens (~2 h). Browse tier: the $0.01
# endpoints in the basic-lookup categories (chain, gas, defi, dex,
# tokens, pol) — premium, staking, bridges, NFT, wallet and service
# endpoints always pay.

_SIWX_DOMAIN = PUBLIC_BASE_URL.replace("https://", "").replace("http://", "").rstrip("/")
_SIWX_URI = PUBLIC_BASE_URL
_SIWX_NONCE_TTL_SECONDS = 600           # sign-in message valid ~10 min
_SIWX_SESSION_TTL_SECONDS = 7200        # browse session ~2 h
_BROWSE_MAX_CALLS_PER_SESSION = 120
_BROWSE_MAX_CALLS_PER_MINUTE = 30

_SIWX_SECRET_ENV = os.environ.get("SIWX_SESSION_SECRET", "")
if _SIWX_SECRET_ENV:
    _SIWX_SECRET = _SIWX_SECRET_ENV.encode()
    _SIWX_SECRET_EPHEMERAL = False
else:
    _SIWX_SECRET = _secrets.token_bytes(32)
    _SIWX_SECRET_EPHEMERAL = True
print(f"[siwx] session secret: "
      f"{'env' if not _SIWX_SECRET_EPHEMERAL else 'ephemeral (sessions reset on restart)'}",
      file=sys.stderr)

_siwx_lock = threading.Lock()
_siwx_used_nonces = {}   # sha256(nonce) -> expiry (replay guard)
_browse_usage = {}       # wallet -> {session_exp, calls, window}

_BROWSE_CATEGORIES = {"chain", "gas", "defi", "dex", "tokens", "pol"}


def _is_browse_tier(entry) -> bool:
    return (entry["price"] <= 0.01 + 1e-9
            and entry["category"] in _BROWSE_CATEGORIES)


def _browse_pattern(path: str):
    return _re.compile("^" + _re.sub(r"\{(\w+)\}", r"[^/]+", path) + "$")


_BROWSE_MATCHERS = [(_browse_pattern(_e["path"]), _e)
                    for _e in REGISTRY if _is_browse_tier(_e)]
BROWSE_TIER_PATHS = sorted(_e["path"] for _e in REGISTRY
                           if _is_browse_tier(_e))
print(f"[siwx] browse tier: {len(BROWSE_TIER_PATHS)} routes",
      file=sys.stderr)


# --- Free daily sample (Dec 21, 2026, Improvement 1; ported from ---
# --- the Base rail, Alex approved Dec 21, 2026) --------------------
# One free call per wallet per UTC day on a small set of
# representative NON-premium routes, identity = the SIWX session
# above (signed message, no payment). Purpose: convert probers and
# catalog visitors into identifiable wallets who have proven their
# integration end to end before paying. Distinct from the browse
# tier: browse routes are <= $0.01 discovery reads free per session;
# sample routes are $0.02 analysis reads, one per day, watermarked.
# Route set: Base's five mapped to this catalog — wallet portfolio
# is the identical path; Aave reserves stands in for lending/aave
# markets; DeFi protocols for dex/chains; top ecosystem tokens for
# memes/trending; the Bor validator set replaces token-security
# (no $0.02 token-security route here) as the Polygon-native read.
# Abuse bounds: per-wallet 1/day + per-IP 10/day (shared-NAT
# headroom). The wallet cap is claimed atomically in the shared
# registry (the (day, wallet) claim is deliberately NOT namespaced
# by rail: the same EVM wallet shares one daily sample across the
# Base and Polygon rails), falling back to the in-memory cap only
# when the registry is unreachable. The IP cap is in-memory per
# machine. Worst-case giveaway is $0.02/wallet/day of list price.
# Sample calls create no payment and get NO signed receipt; the
# response is watermarked (X-Manteclaw-Sample header + "_sample"
# JSON field) so it can never be confused with a paid, receipted
# call. A request carrying a payment header never consumes the
# sample. Kill switch: SAMPLE_ENABLED=0 restores the identical
# paid-only flow.
_SAMPLE_ENABLED = os.environ.get("SAMPLE_ENABLED", "1") != "0"
_SAMPLE_PER_WALLET_PER_DAY = 1
_SAMPLE_PER_IP_PER_DAY = 10
_SAMPLE_EXACT_PATHS = {
    "/wallets/{address}/portfolio",
    "/defi/aave/reserves",
    "/defi/protocols",
    "/tokens/list/top",
    "/staking/validators",
}


def _is_sample_tier(entry) -> bool:
    # Price-pinned like the browse tier: if a route's price ever
    # moves off $0.02 it drops out of the sample set automatically.
    try:
        price = float(str(entry["price"]).lstrip("$"))
    except Exception:
        return False
    return abs(price - 0.02) < 1e-9 and \
        entry["path"] in _SAMPLE_EXACT_PATHS


_SAMPLE_MATCHERS = [
    (_browse_pattern(_e["path"]), _e) for _e in REGISTRY
    if _is_sample_tier(_e)
]
SAMPLE_TIER_PATHS = sorted(
    _e["path"] for _e in REGISTRY if _is_sample_tier(_e))
print(f"[sample] free daily sample: {len(SAMPLE_TIER_PATHS)} routes",
      file=sys.stderr)

_sample_usage = {}   # (day, kind, key) -> count; kind wallet|ip


def _sample_entry(path: str):
    for _rx, _e in _SAMPLE_MATCHERS:
        if _rx.match(path):
            return _e
    return None


def _sample_day(now=None):
    return time.strftime("%Y-%m-%d", time.gmtime(now or time.time()))


def _sample_reset_iso(now=None):
    now = now or time.time()
    return _siwx_iso(int(now - (now % 86400)) + 86400)


def _client_ip(request) -> str:
    return _trusted_client_ip(request)


def _sample_consume(wallet: str, ip: str):
    """Consume today's sample for wallet+ip. Returns (ok, reason);
    reason is 'wallet' or 'ip' when a cap is already spent."""
    day = _sample_day()
    with _siwx_lock:
        if len(_sample_usage) > 20000:  # opportunistic prune
            for _k in [k for k in _sample_usage if k[0] != day]:
                _sample_usage.pop(_k, None)
        wkey = (day, "wallet", wallet.lower())
        ikey = (day, "ip", ip)
        if _sample_usage.get(wkey, 0) >= _SAMPLE_PER_WALLET_PER_DAY:
            return False, "wallet"
        if _sample_usage.get(ikey, 0) >= _SAMPLE_PER_IP_PER_DAY:
            return False, "ip"
    # Cross-machine (and cross-EVM-rail) wallet cap: atomic claim
    # in the shared registry. None (unreachable) falls back to the
    # local cap above; False means today's sample was already
    # served. Done outside the lock — it is a network call.
    # Upstream-error refund (Dec 24, 2026): a sample that served
    # no data (non-200) is refunded locally; the shared registry
    # has no unclaim, so a refunded wallet retries against the
    # local cap only, at most _SAMPLE_MAX_REFUNDS times a day.
    with _siwx_lock:
        _refunded = (day, wallet.lower()) in _sample_skip_claim
    if _receipts is not None and not _refunded:
        _claimed = _receipts.claim_sample("polygon:" + wallet, day)
        if _claimed is False:
            with _siwx_lock:
                _sample_usage[wkey] = _SAMPLE_PER_WALLET_PER_DAY
            return False, "wallet"
    with _siwx_lock:
        _sample_usage[wkey] = _sample_usage.get(wkey, 0) + 1
        _sample_usage[ikey] = _sample_usage.get(ikey, 0) + 1
        return True, None


_SAMPLE_MAX_REFUNDS = 3
_sample_refunds = {}  # (day, wallet) -> refunds granted
_sample_skip_claim = set()  # (day, wallet) refunded while registry unreachable


def _sample_refund(wallet: str, ip: str):
    """Refund a sample that served no data (error response, Dec 24,
    2026 error-dict fix): decrement the local wallet/IP counts and
    mark the wallet refunded so its retry skips the (un-unclaimable)
    shared-registry claim. Bounded per wallet per day. Ported from
    the Cardano rail."""
    day = _sample_day()
    with _siwx_lock:
        key = (day, wallet.lower())
        if _sample_refunds.get(key, 0) >= _SAMPLE_MAX_REFUNDS:
            return
        _sample_refunds[key] = _sample_refunds.get(key, 0) + 1
        for k in ((day, "wallet", wallet.lower()), (day, "ip", ip)):
            if _sample_usage.get(k, 0) > 0:
                _sample_usage[k] -= 1
    # Release the shared-registry claim too (multi-machine rails:
    # a retry may land on another machine). Best-effort; the local
    # refund above stands if the registry is unreachable.
    _released = None
    if _receipts is not None:
        try:
            _released = _receipts.release_sample("polygon:" + wallet, day)
        except Exception:
            _released = None
    if _released is None:
        # Registry unreachable: retry on THIS machine skips the
        # (possibly still-standing) shared claim, local cap only.
        # When release succeeds the retry claims normally, so no
        # extra sample leaks on the refunding machine.
        with _siwx_lock:
            _sample_skip_claim.add((day, wallet.lower()))


def _free_sample_terms() -> dict:
    return {
        "description": (
            "One free sample call per wallet per UTC day on the "
            "sample routes below. Use when evaluating this catalog "
            "before paying: sign in once with your wallet, call one "
            "sample route free, then pay per call for everything "
            "else."),
        "routes": SAMPLE_TIER_PATHS,
        "perWalletPerDay": _SAMPLE_PER_WALLET_PER_DAY,
        "perIpPerDay": _SAMPLE_PER_IP_PER_DAY,
        "identity": (
            "SIWX session: GET /x402/nonce?address=0x..., sign the "
            "EIP-4361 message (off-chain, no gas), POST "
            "/x402/connect, then send 'Authorization: Bearer "
            "<token>' on the sample route with no payment header."),
        "watermark": (
            "Sample responses carry X-Manteclaw-Sample: free-sample "
            "and a \"_sample\" field; no payment is taken and no "
            "signed receipt is issued."),
        "afterSample": (
            "Further calls the same UTC day answer the normal x402 "
            "402 with payment terms; the sample resets at 00:00 "
            "UTC."),
    }


def _siwx_iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _siwx_issue_nonce(address: str):
    """Stateless, self-validating nonce: b64url(JSON {a, exp, r}) +
    HMAC signature. Verifies on any machine sharing the secret."""
    payload = _b64url(json.dumps(
        {"a": address.lower(),
         "exp": int(time.time()) + _SIWX_NONCE_TTL_SECONDS,
         "r": _secrets.token_hex(8)},
        separators=(",", ":"), sort_keys=True).encode())
    sig = hmac.new(_SIWX_SECRET, ("nonce:" + payload).encode(),
                   hashlib.sha256).digest()
    return payload + "." + _b64url(sig)


def _siwx_check_nonce(nonce: str, address: str) -> bool:
    """Validate a nonce token for `address`: HMAC, expiry, binding,
    and single-use (per-machine replay guard)."""
    try:
        if not nonce or nonce.count(".") != 1:
            return False
        payload_b64, sig_b64 = nonce.split(".")
        expected = hmac.new(_SIWX_SECRET,
                            ("nonce:" + payload_b64).encode(),
                            hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64url_decode(sig_b64)):
            return False
        payload = json.loads(_b64url_decode(payload_b64))
        if payload.get("a") != address.lower():
            return False
        if int(payload.get("exp", 0)) <= int(time.time()):
            return False
        digest = hashlib.sha256(nonce.encode()).hexdigest()
        with _siwx_lock:
            now = time.time()
            for _k in [k for k, v in _siwx_used_nonces.items() if v <= now]:
                _siwx_used_nonces.pop(_k, None)
            if digest in _siwx_used_nonces:
                return False
            _siwx_used_nonces[digest] = int(payload["exp"])
        return True
    except Exception:
        return False


def _siwx_issue_token(wallet: str):
    exp = int(time.time()) + _SIWX_SESSION_TTL_SECONDS
    payload = {"wallet": wallet.lower(), "chain": NETWORK, "exp": exp}
    body = _b64url(json.dumps(payload, separators=(",", ":"),
                              sort_keys=True).encode())
    sig = hmac.new(_SIWX_SECRET, body.encode(), hashlib.sha256).digest()
    return body + "." + _b64url(sig), exp


def _siwx_verify_token(token):
    try:
        body, sig = token.split(".", 1)
        expected = hmac.new(_SIWX_SECRET, body.encode(),
                            hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64url_decode(sig)):
            return None
        payload = json.loads(_b64url_decode(body))
        if payload.get("chain") != NETWORK:
            return None
        if int(payload.get("exp", 0)) <= int(time.time()):
            return None
        wallet = str(payload.get("wallet") or "")
        if not _re.fullmatch(r"0x[0-9a-fA-F]{40}", wallet):
            return None
        return {"wallet": wallet.lower(), "exp": int(payload["exp"])}
    except Exception:
        return None


def _browse_session(request):
    """Validated SIWX session for this request, or None. Accepts
    'Authorization: Bearer <token>' or the alias 'X-Browse-Session'."""
    token = None
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    if not token:
        token = (request.headers.get("x-browse-session") or "").strip() or None
    if not token:
        return None
    return _siwx_verify_token(token)


def _browse_budget_ok(wallet: str, session_exp: int) -> bool:
    """Consume one free-browse call against the per-wallet-per-UTC-day
    (120) and per-minute (30) budgets. Keyed wallet+day, NOT session:
    re-signing for a fresh session must not reset the cap (audit
    Dec 27, 2026). False -> caller falls back to 402."""
    now = time.time()
    day = int(now // 86400)
    with _siwx_lock:
        usage = _browse_usage.get(wallet)
        if usage is None or usage.get("day") != day:
            window = usage["window"] if usage else []
            usage = {"day": day, "calls": 0, "window": window}
            _browse_usage[wallet] = usage
        usage["window"] = [t for t in usage["window"] if now - t < 60]
        if usage["calls"] >= _BROWSE_MAX_CALLS_PER_SESSION:
            return False
        if len(usage["window"]) >= _BROWSE_MAX_CALLS_PER_MINUTE:
            return False
        usage["calls"] += 1
        usage["window"].append(now)
        if len(_browse_usage) > 10000:
            for _w in [w for w, u in _browse_usage.items()
                       if u.get("day", day) < day]:
                _browse_usage.pop(_w, None)
        return True


def _browse_refund(wallet: str, session_exp: int) -> None:
    """Refund one browse call that served no data (error response
    or handler exception, Dec 24, 2026 — same rule as the free
    daily sample): decrement the per-wallet-per-day count and drop
    one per-minute window entry, so errors never consume the browse
    budget. No-op if the UTC day has rolled over."""
    with _siwx_lock:
        usage = _browse_usage.get(wallet)
        if usage is None or usage.get("day") != int(time.time() // 86400):
            return
        if usage["calls"] > 0:
            usage["calls"] -= 1
        if usage["window"]:
            usage["window"].pop()


def _is_browse_request(path: str) -> bool:
    return any(_rx.match(path) for _rx, _e in _BROWSE_MATCHERS)


@app.get("/x402/nonce")
async def siwx_nonce(address: str = ""):
    """GET /x402/nonce?address=0x... — free. Issues a ready-to-sign
    EIP-4361 message carrying a stateless single-use nonce."""
    address = (address or "").strip()
    if not _re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        return JSONResponse({"error": "address must be a 0x address"},
                            status_code=400)
    now = int(time.time())
    nonce = _siwx_issue_nonce(address)
    message = "\n".join([
        f"{_SIWX_DOMAIN} wants you to sign in with your Ethereum account:",
        address,
        "",
        "Sign in to browse the lowest-tier Polygon endpoints free "
        "for about 2 hours. This signature does not move any funds.",
        "",
        f"URI: {_SIWX_URI}",
        "Version: 1",
        f"Chain ID: {CHAIN_ID}",
        f"Nonce: {nonce}",
        f"Issued At: {_siwx_iso(now)}",
        f"Expiration Time: {_siwx_iso(now + _SIWX_NONCE_TTL_SECONDS)}",
    ])
    return {"nonce": nonce, "message": message}


class _ConnectBody(BaseModel):
    address: str
    message: str
    signature: str


@app.post("/x402/connect")
async def siwx_connect(body: _ConnectBody):
    """POST /x402/connect — free. Body {address, message, signature}.
    Verifies the EIP-4361 message (domain, chain, nonce) and the
    signature, then issues a ~2 h browse session token."""
    from eth_account import Account
    from eth_account.messages import encode_defunct

    address = (body.address or "").strip()
    message = body.message or ""
    signature = (body.signature or "").strip()
    if not _re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        return JSONResponse({"error": "address must be a 0x address"},
                            status_code=400)
    header_ok = message.startswith(
        f"{_SIWX_DOMAIN} wants you to sign in with your Ethereum account:")
    addr_ok = _re.search(r"^0x[0-9a-fA-F]{40}\s*$", message, _re.M) is not None \
        and address.lower() in message.lower()
    chain_ok = f"Chain ID: {CHAIN_ID}" in message
    nonce_match = _re.search(r"^Nonce: (\S+)\s*$", message, _re.M)
    if not (header_ok and addr_ok and chain_ok and nonce_match):
        return JSONResponse(
            {"error": "message does not match the expected sign-in format"},
            status_code=400)
    if not _siwx_check_nonce(nonce_match.group(1), address):
        return JSONResponse(
            {"error": "unknown, expired or already-used nonce"},
            status_code=400)
    try:
        recovered = Account.recover_message(
            encode_defunct(text=message), signature=signature)
    except Exception:
        return JSONResponse({"error": "signature did not verify"},
                            status_code=400)
    if recovered.lower() != address.lower():
        return JSONResponse(
            {"error": "signature does not match the address"},
            status_code=400)
    token, exp = _siwx_issue_token(address)
    return {"token": token, "address": address.lower(),
            "expiresAt": _siwx_iso(exp),
            "browseTierEndpoints": len(BROWSE_TIER_PATHS),
            "freeSample": _free_sample_terms(),
            "sessionSeconds": _SIWX_SESSION_TTL_SECONDS}


# ===== middleware stack =====

_FREE_PATHS = {"/health", "/", "/catalog", "/skill.md", "/llms.txt", "/mcp.json",
               "/x402/nonce", "/x402/connect", "/a2a", "/bug-report"}



# --- Free-sample -> paid nudge (Dec 23, 2026, Alex approved) -------
# Sample conversion was 0/9: the watermark said paid calls exist but
# never named the price or the exact next step. The nudge below is
# honest by construction: the price string is the sample tier's
# pinned price (a route whose price moves leaves the sample set, so
# this can never quote a stale price), there is no deadline,
# discount or scarcity claim, and tomorrow's sample stays free
# either way. It rides in the "_sample" body field plus an
# X-Manteclaw-Next-Call header (for HEAD / non-JSON bodies).
_SAMPLE_PAID_PRICE = '$0.02 per call (USDC, or the other assets listed in the 402 terms)'
_SAMPLE_PAID_PRICE_SHORT = '$0.02'


def _sample_paid_call(request):
    route = request.url.path
    if request.url.query:
        route += "?" + request.url.query
    return {
        "route": route,
        "price": _SAMPLE_PAID_PRICE,
        "how": (
            "Optional next step if this was useful: repeat the "
            "same call with an x402 payment header added. "
            "Requesting it without payment first returns a 402 "
            "listing the exact payment options; paid calls "
            "return the same data plus a signed receipt "
            "(X-Manteclaw-Receipt header)."),
        "catalog": "/catalog",
        "secondCall": (
            "Make the second call paid: repeat this route with "
            "an x402 payment header (request it unpaid first to "
            "get the 402 terms). No intro discount runs on this "
            "rail; the first100_50pct intro offer (50% off a "
            "wallet's first 100 settled primary-USDC calls) "
            "runs on the Base and Solana rails."),
        "note": (
            "No deadline is tied to this sample, and the free "
            "sample resets at 00:00 UTC either way."),
    }


def _sample_next_call_header(request):
    import re as _re
    path = _re.sub(r"[^A-Za-z0-9/._~%+\-]", "_",
                   request.url.path)[:200]
    return (f"paid {path} {_SAMPLE_PAID_PRICE_SHORT}; "
            "catalog /catalog")


async def _sample_watermark(request, response, wallet):
    """Mark a free-sample response: X-Manteclaw-Sample headers plus
    a "_sample" field in JSON-object bodies. No receipt header is
    ever attached to a sample. Body is rebuilt only when it parses
    as a JSON object; anything else passes through with headers."""
    from fastapi.responses import Response as _Resp

    headers = {
        k: v for k, v in response.headers.items()
        if k.lower() not in ("content-length",)
    }
    headers["x-manteclaw-sample"] = "free-sample"
    headers["x-manteclaw-sample-wallet"] = wallet
    headers["x-manteclaw-sample-resets"] = _sample_reset_iso()
    headers["x-manteclaw-next-call"] = \
        _sample_next_call_header(request)
    if request.method == "HEAD":
        return _Resp(status_code=response.status_code, headers=headers)
    body = b""
    async for _chunk in response.body_iterator:
        body += _chunk if isinstance(_chunk, bytes) else _chunk.encode()
    try:
        data = json.loads(body)
    except Exception:
        data = None
    if isinstance(data, dict):
        data["_sample"] = {
            "kind": "free-sample",
            "wallet": wallet,
            "day": _sample_day(),
            "resetsAt": _sample_reset_iso(),
            "receipt": None,
            "paidCall": _sample_paid_call(request),
            # Sample->tenant funnel (Dec 23, 2026): a sampler who
            # sells x402 endpoints can host their own signed-receipt
            # registry; suggested namespace is derived from their
            # sample wallet (valid per registry rules; availability
            # is checked at signup, which suggests alternatives if
            # taken). Additive field only.
            "registryTenant": {
                "name": "Manteclaw hosted x402 receipt registry",
                "signupUrl": (
                    "https://manteclaw-x402-registry.fly.dev"
                    "/signup?namespace=agent-"
                    + "".join(c for c in str(wallet).lower()
                              if c.isalnum())[-8:]),
                "suggestedNamespace": (
                    "agent-" + "".join(
                        c for c in str(wallet).lower()
                        if c.isalnum())[-8:]),
                "freeRecordsOnWalletBind": 100,
                "price": "$1.00 USDC per 1,000 records",
                "proofWall": "https://manteclaw-x402-registry.fly.dev/proof",
                "note": (
                    "Selling x402 endpoints yourself? Claim the "
                    "suggested namespace (or pick your own) and "
                    "bind this wallet to unlock 100 free registry "
                    "records; if the name is taken, signup "
                    "suggests available alternatives."),
            },
            "note": (
                "Free daily sample — no payment taken, no signed "
                "receipt issued. Paid calls return the same data "
                "with a signed receipt."),
        }
        body = json.dumps(data).encode()
        headers["content-type"] = "application/json"
    return _Resp(content=body, status_code=response.status_code,
                 headers=headers)



# ===== 402 error upsell (Dec 22, 2026, Alex approved) =====
# Additive, body-only "upsell" field on UNPAID 402 challenges: a
# sample data snippet (trimmed from this route's own bazaar output
# example, illustrative values) plus the All-Access Mega Bundle
# link. The payment-required header, accepts, resource, extensions
# and error are byte-identical to the un-annotated challenge, and
# payment-presented 402s (verify/settle failures, replays) are
# never annotated — facilitators and registry checkers see the
# exact spec shape they saw before, plus one extra body field.
_UPSELL_BUNDLE_URL = "https://payhip.com/b/03t5h"


def _upsell_snippet(example):
    """Trim a bazaar output example to a small sample snippet."""
    if not isinstance(example, dict) or not example:
        return None
    out = {}
    for _k, _v in list(example.items())[:6]:
        if isinstance(_v, str):
            _v = _v[:80]
        elif isinstance(_v, list):
            _v = _v[:2]
        elif isinstance(_v, dict):
            _v = {_kk: (_vv[:80] if isinstance(_vv, str) else _vv)
                   for _kk, _vv in list(_v.items())[:4]
                   if not isinstance(_vv, (dict, list))}
        out[_k] = _v
        if len(json.dumps(out)) > 600:
            out.pop(_k)
            break
    return out or None


def _upsell_402(terms, catalog_url):
    """The additive upsell object for an unpaid 402 body."""
    _example = None
    try:
        _example = terms["extensions"]["bazaar"]["info"]["output"]["example"]
    except Exception:
        pass
    _upsell = {
        "message": (
            "Pay per call for this endpoint, or get the Manteclaw "
            "All-Access Mega Bundle \u2014 171 tools for $129: "
            + _UPSELL_BUNDLE_URL + ". This endpoint is one of "
            "1,100+ endpoints across five rails (Base, Solana, "
            "XRPL, Cardano, Polygon)."),
    }
    _snippet = _upsell_snippet(_example)
    if _snippet is not None:
        _upsell["sample"] = {
            "note": (
                "Sample data snippet \u2014 example output shape "
                "for this endpoint (illustrative values; a paid "
                "call returns live data with a signed receipt)."),
            "outputExample": _snippet,
        }
    _upsell["bundle"] = {
        "name": "Manteclaw All-Access Mega Bundle",
        "tools": 171,
        "priceUsd": 129,
        "url": _UPSELL_BUNDLE_URL,
    }
    _upsell["catalog"] = catalog_url
    return _upsell


@app.middleware("http")
async def _x402_middleware(request: Request, call_next):
    if request.url.path in _FREE_PATHS or \
            request.url.path.startswith("/.well-known/"):
        return await call_next(request)
    # SIWX browse-free: valid session + browse-tier route + budget
    # left -> served free. Anything else falls through to the
    # identical 402 flow. Browse calls never create a payment.
    if request.method in ("GET", "HEAD"):
        _sess = _browse_session(request)
        if _sess and _is_browse_request(request.url.path) and \
                _browse_budget_ok(_sess["wallet"], _sess["exp"]):
            try:
                _bresp = await call_next(request)
            except Exception:
                _browse_refund(_sess["wallet"], _sess["exp"])
                raise
            if _bresp.status_code >= 400:
                # No data served: refund the browse budget so the
                # wallet can retry (free-sample rule).
                _browse_refund(_sess["wallet"], _sess["exp"])
            return _bresp
    # Free daily sample (Dec 21, 2026, Improvement 1): a SIWX
    # session call to a sample route with NO payment header
    # consumes the wallet's one free sample for the UTC day and is
    # served watermarked, receipt-free. Exhausted (or no session):
    # fall through to the identical paid 402 flow, annotated below
    # with the sample terms so the caller sees the free path and
    # the reset time. A payment header always means paid intent —
    # the sample is never consumed by a paying call.
    _sample_note = None
    if _SAMPLE_ENABLED and request.method in ("GET", "HEAD") and \
            not (request.headers.get("payment-signature") or
                 request.headers.get("x-payment")):
        _sentry = _sample_entry(request.url.path)
        if _sentry is not None:
            _ssess = _browse_session(request)
            if _ssess:
                _ok, _why = _sample_consume(
                    _ssess["wallet"], _client_ip(request))
                if _ok:
                    _resp = await call_next(request)
                    if _resp.status_code >= 400:
                        # No data served: refund the sample so the
                        # wallet can retry today.
                        _sample_refund(_ssess["wallet"],
                                       _client_ip(request))
                    if _receipts:
                        _receipts.note_hit(
                            "free-sample", request.url.path,
                            payer=_ssess["wallet"])
                    return await _sample_watermark(
                        request, _resp, _ssess["wallet"])
                _sample_note = {
                    "status": "exhausted",
                    "reason": _why,
                    "resetsAt": _sample_reset_iso(),
                    "paidPath": (
                        "Today's free sample is used. Pay the x402 "
                        "terms in this 402 to call now, or retry "
                        "the sample after 00:00 UTC. Catalog: "
                        + PUBLIC_BASE_URL + "/catalog"),
                    "terms": _free_sample_terms(),
                }
            else:
                _sample_note = {
                    "status": "available",
                    "paidPath": (
                        "This route is in the free daily sample "
                        "set: sign in with your wallet (GET "
                        "/x402/nonce, sign, POST /x402/connect) and "
                        "call it once free today with the session "
                        "token and no payment header — or pay the "
                        "x402 terms in this 402 now."),
                    "terms": _free_sample_terms(),
                }
    # Signed receipts: refuse a replayed (already settled) payment
    # before the payment middleware can verify/settle it again.
    # Transaction-proof (Dec 21, 2026): not advertised or
    # accepted on this rail — answer explicitly instead of
    # failing silently; nothing is charged.
    if _receipts and request.url.path != "/receipt" and \
            _receipts.transaction_proof_from_headers(
                request.headers):
        return JSONResponse(
            _receipts.transaction_proof_unsupported_body(
                "polygon"), status_code=402)
    # FAIL CLOSED (Dec 27, 2026): a payment-presenting request is
    # refused when the replay store cannot prove the payment
    # unused (receipts module missing, local registry degraded,
    # shared registry unreachable/malformed) or when both payment
    # headers carry different payments. Unpaid discovery requests
    # are unaffected. Canonical + legacy fingerprints are both
    # checked, so re-encoding a settled payment cannot evade.
    _pay_present = bool(
        request.headers.get("payment-signature")
        or request.headers.get("x-payment"))
    _fp = None
    if _pay_present and request.url.path != "/receipt":
        from fastapi.responses import JSONResponse as _JR503
        if _receipts is None:
            return _JR503(
                {"x402Version": 2,
                 "error": "payment_replay_check_unavailable",
                 "message": "The payment replay registry is "
                            "unavailable; this payment was not "
                            "verified, settled or charged. "
                            "Retry later."},
                status_code=503)
        try:
            if _receipts.payment_header_ambiguous(request.headers):
                return _JR503(
                    {"x402Version": 2,
                     "error": "ambiguous_payment_header",
                     "message": "PAYMENT-SIGNATURE and X-PAYMENT "
                                "carry different payments; send "
                                "exactly one payment header. "
                                "Nothing was charged."},
                    status_code=400)
            _fps = _receipts.fingerprints_from_headers(
                request.headers)
            _fp = _fps[0] if _fps else None
            if _fp and _receipts.is_any_used(_fps):
                return _JR503(_receipts.replay_body(_fp),
                              status_code=402)
        except Exception:
            return _JR503(_receipts.replay_unavailable_body(),
                          status_code=503)
        if _fp:
            try:
                _receipts.note_attempt(_fp)
            except Exception:
                pass
    elif _receipts:
        _fp = _receipts.fingerprint_from_headers(request.headers)

    # Attribution invariant (Dec 21, 2026, Item 2): capture the src
    # tag, then REMOVE it from the request scope before the payment
    # middleware runs, so nothing downstream (payment-requirements
    # construction, resource-URL echo, validation, pricing) can
    # ever see it: a tagged request is processed exactly as an
    # untagged one.
    _src_tag = request.query_params.get("src")
    if _src_tag is not None:
        _qs = [(k, v) for k, v in
               request.query_params.multi_items() if k != "src"]
        from urllib.parse import urlencode as _urlencode
        request.scope["query_string"] = _urlencode(_qs).encode()
    response = await _pay(request, call_next)

    # Request-side attribution (Dec 21, 2026, Item 2): log the src
    # tag of every request that reached a paid endpoint (it either
    # got a 402 challenge or presented a payment). The response is
    # already produced at this point and logging is fire-and-
    # forget, so the tag can never affect payment validation,
    # pricing or the 402 response shape.
    if _receipts and request.url.path != "/receipt" and \
            (response.status_code == 402 or _fp):
        _receipts.note_hit(
            _src_tag, request.url.path,
            payer=_receipts.payer_from_headers(request.headers))
    # Mirror the 402's payment terms into the body (Base pattern):
    # the SDK returns 402s whose body carries no terms (2.9.0: an
    # empty {}; 2.30.0: {"error": "Payment required"}) while the
    # terms live in the payment-required header; body-based
    # validators score a terms-less body poorly. Identical terms
    # in both places: any 402 body without "accepts" is replaced
    # by the decoded header terms.
    if response.status_code == 402 and request.method != "HEAD":
        pr_header = response.headers.get("payment-required")
        body_bytes = getattr(response, "body", b"") or b""
        body_has_terms = False
        try:
            parsed = json.loads(body_bytes) if body_bytes.strip() else {}
            body_has_terms = isinstance(parsed, dict) \
                and bool(parsed.get("accepts"))
        except Exception:
            body_has_terms = False
        if pr_header and not body_has_terms:
            try:
                terms = json.loads(base64.b64decode(pr_header))
            except Exception:
                terms = None
            if isinstance(terms, dict) and terms.get("accepts"):
                if _sample_note is not None:
                    terms["freeSample"] = _sample_note
                if not _fp and not (
                        request.headers.get("payment-signature") or
                        request.headers.get("x-payment")):
                    terms["upsell"] = _upsell_402(
                        terms, PUBLIC_BASE_URL.rstrip("/") + "/catalog")
                headers = {k: v for k, v in response.headers.items()
                           if k.lower() not in ("content-length",
                                                "content-type")}
                return JSONResponse(content=terms, status_code=402,
                                    headers=headers)
        if not _fp and not (request.headers.get("payment-signature") or
                            request.headers.get("x-payment")):
            try:
                _terms = json.loads(body_bytes)
            except Exception:
                _terms = None
            if isinstance(_terms, dict) and _terms.get("accepts") \
                    and "upsell" not in _terms:
                if _sample_note is not None:
                    _terms["freeSample"] = _sample_note
                _terms["upsell"] = _upsell_402(
                    _terms, PUBLIC_BASE_URL.rstrip("/") + "/catalog")
                headers = {k: v for k, v in response.headers.items()
                           if k.lower() not in ("content-length",
                                                "content-type")}
                return JSONResponse(content=_terms, status_code=402,
                                    headers=headers)
    # Signed receipts: attach to settled paid responses (additive —
    # the body is never altered) and record the settlement.
    if _fp and response.status_code == 200 and \
            request.url.path != "/receipt":
        response = await _receipts.attach(
            request, response, rail_default="polygon",
            network_hint=NETWORK, pay_to_default=PAY_TO)
    return response


# CORS last (Starlette runs the most-recently-added middleware
# outermost, so CORS wraps the 402s the payment middleware returns).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "HEAD", "OPTIONS", "POST"],
    allow_headers=["*"],
    expose_headers=["payment-required", "payment-response",
                    "x-payment-response", "x-manteclaw-receipt",
                    "x-manteclaw-next-call"],
)


# ===== discovery surfaces =====

def _discovery_for(entry):
    """Manifest discovery fields for one endpoint (Phase A): input
    schema from the handler signature + stored real input example,
    output schema/example from output_schemas.json."""
    info = _OUTPUT_SCHEMAS.get(entry["path"]) or {}
    input_example = _input_example_for(entry)
    props, required = {}, []
    for pname, param in _inspect.signature(entry["handler"]).parameters.items():
        props[pname] = {"type": _JSON_TYPES.get(param.annotation, "string")}
        if pname in input_example:
            props[pname]["example"] = input_example[pname]
        if param.default is _inspect.Parameter.empty:
            required.append(pname)
    return {"input_schema": {"type": "object", "properties": props,
                             "required": required},
            "input_example": input_example,
            "output_schema": info.get("output_schema"),
            "output_example": info.get("output_example")}



# Hosted receipt registry (Dec 23, 2026): public links only.
# badge/verify are per-tenant-namespace templates ({namespace} is
# replaced by the tenant's own namespace after signup); there is no
# "manteclaw" tenant namespace, so no concrete badge is embedded.
RECEIPT_REGISTRY = {
    "name": "Manteclaw hosted x402 receipt registry",
    "url": "https://manteclaw-x402-registry.fly.dev",
    "signup": "https://manteclaw-x402-registry.fly.dev/signup",
    "receipt_lookup": "https://manteclaw-x402-registry.fly.dev/receipts/lookup",
    "proof_wall": "https://manteclaw-x402-registry.fly.dev/proof",
    "payer_leaderboard":
        "https://manteclaw-x402-registry.fly.dev/payers",
    "a2a_proof":
        "https://manteclaw-x402-registry.fly.dev/a2a-proof",
    "changelog": "https://manteclaw-x402-registry.fly.dev/changelog",
    "badge_template": "https://manteclaw-x402-registry.fly.dev/badge/{namespace}.svg",
    "verify_template": "https://manteclaw-x402-registry.fly.dev/verify/{namespace}",
    "note": ("Verify a Manteclaw signed receipt at receipt_lookup. "
             "Selling x402 endpoints yourself? Sign up to host your "
             "own signed-receipt registry (100 records free on wallet "
             "bind, then $1.00 USDC per 1,000 records) and embed your "
             "namespace badge / verify page via the templates."),
}

# Weekly dataset subscription (Dec 23, 2026): live on the registry app.
DATASET_SUBSCRIPTION = {
    "name": "Manteclaw weekly dataset drop",
    "url": "https://manteclaw-x402-registry.fly.dev/datasets/weekly",
    "price_per_drop_usdc": "4.00",
    "four_week_pass_usdc": "12.00",
    "payment": "Base USDC via x402",
    "auto_renewal": False,
    "note": ("Weekly dataset subscription: synthetic agent endpoint "
             "pricing and conversion benchmarks, same schema each week, "
             "fresh documented seed. $4.00 USDC per weekly drop or "
             "$12.00 USDC four-week pass (Base USDC via x402, no "
             "auto-renewal); free 25-row sample at the catalog URL."),
}

def _x402_manifest():
    resources = []
    for e in REGISTRY:
        d = _discovery_for(e)
        _example_url = None
        if "{" in e["path"] and d["input_example"]:
            _filled = e["path"]
            for _k, _v in d["input_example"].items():
                _filled = _filled.replace("{%s}" % _k, str(_v))
            if "{" not in _filled:
                _example_url = PUBLIC_BASE_URL + _filled
        resources.append({
            "resource": _resource_for(e["path"]), "type": "http",
            **({"exampleUrl": _example_url} if _example_url else {}),
            "x402Version": 2, "method": "GET", "path": e["path"],
            "description": e["description"], "category": e["category"],
            "accepts": _manifest_accepts(e),
            "inputSchema": d["input_schema"],
            "inputExample": d["input_example"],
            "outputSchema": d["output_schema"],
            "outputExample": d["output_example"],
            "tags": ["polygon", "manteclaw", e["category"]]})
    return {
        "x402Version": 2,
        "paid_endpoints": len(REGISTRY),
        "resources_total": len(resources),
        "freeSample": _free_sample_terms(),
        "resources": resources,
        "metadata": {
            "name": "Manteclaw x402 — Polygon",
            "description": "Polygon-native data API: Bor chain, gas, "
                           "staking/validators/checkpoints, bridges, "
                           "DeFi, DEX, tokens, NFTs and wallets on "
                           "Polygon PoS — pay per call in "
                           + _assets_text()
                           + " (x402 v2, no API keys).",
            "network": NETWORK, "payTo": PAY_TO, "asset": USDC,
            "acceptedAssets": _accepted_assets(),
            "receipts": {
                "header": "X-MANTECLAW-RECEIPT",
                "verification": f"{PUBLIC_BASE_URL}/.well-known/receipt-key",
                "note": "Every paid call returns a signed receipt "
                        "binding its settlement hash, the response "
                        "digest and a unique call ID. Re-presenting "
                        "a settled payment is refused (replay "
                        "protection)."},
            "catalog": f"{PUBLIC_BASE_URL}/catalog",
            "receipt_registry": RECEIPT_REGISTRY,
        "bug_report": {"free": True, "method": "POST", "url": "https://manteclaw-x402-polygon.fly.dev/bug-report", "schema": "GET https://manteclaw-x402-polygon.fly.dev/bug-report", "note": "Free support endpoint, not a paid catalog endpoint."},
            "dataset_subscription": DATASET_SUBSCRIPTION,
            "totalEndpoints": len(REGISTRY),
            "paid_endpoints": len(REGISTRY),
            "count_note": "paid_endpoints/totalEndpoints are computed from the live served registry at request time and are the single source for every surface (catalog, /health, agent card, llms.txt, this manifest); resources below list exactly those paid routes; free discovery, health and bug-report routes are not counted",
            "resourceNotation": "resource uses the x402/Bazaar colon template (e.g. /chain/block/:number) so Bazaar routeTemplate matching works; path uses the equivalent brace template (/chain/block/{number}); :name and {name} are the same single-segment path parameter -- substitute one value for it. inputExample gives a worked value for every path-parameter route and exampleUrl is the resource with those values filled in.",
            "totalRouteValueUsd": round(
                sum(e["price"] for e in REGISTRY), 2),
            "freeSample": _free_sample_terms(),
            "browseTier": {"method": "SIWX (EIP-4361)",
                           "nonceEndpoint": f"{PUBLIC_BASE_URL}/x402/nonce",
                           "connectEndpoint": f"{PUBLIC_BASE_URL}/x402/connect",
                           "endpoints": len(BROWSE_TIER_PATHS),
                           "note": "Sign in once to browse the $0.01 "
                                   "endpoints free for ~2 h (120 calls)."},
            "sisterCatalogs": {
                "base": "https://manteclaw-x402.fly.dev/catalog",
                "solana": "https://manteclaw-x402-solana.fly.dev/catalog",
                "xrpl": "https://manteclaw-x402-xrpl.fly.dev/catalog",
                "cardano": "https://manteclaw-x402-cardano.fly.dev/catalog",
            },
        },
    }



# ===== PayCheck payout declaration + manifest cache (Dec 26, 2026) =====
# Lumiere PayCheck reads /.well-known/paycheck.json on the host that
# serves the endpoints to learn the seller's declared payout wallets
# (undeclared wallet changes are flagged/blocked as possible hijack).
# All five rails declare the same full payTo set, so the declaration
# is correct on the consolidated host and every legacy rail hostname.
_PAYCHECK_PAY_TO = [
    "0xea0aad6dfa33d6ea4aec842c24d2015e3a4b3175",
    "Bkd6W9THp8qKgCYcamEkYx4Rk6TTHkUnRsegMaDZXwz2",
    "0x63ab663eCdbd46c5E645C5160c04C154bb71cCfd",
    "rPHoEiC7muKnc6AcyLw2xCLysethtVfdcM",
    "addr1qy384tgja4s8fd63a27xwz8659w4m2pumpnjxt9apcctwzarm0t749upxqxxg9rg79679g4k8h728yty3mrqyq7p6tdsxar0eq",
]

# The x402 manifest is 0.6-1.2MB regenerated per request (1.4-2.9s
# live Dec 26, 2026; PayCheck domain intake failed reading the
# Solana/Cardano manifests). Serialize once per 300s TTL and serve
# the cached bytes; accept amounts inside may lag live FX by up to
# the TTL (402 quotes themselves are never cached).
_X402_MANIFEST_CACHE = {"at": 0.0, "body": b""}
_X402_MANIFEST_TTL_SECONDS = 300


def _x402_manifest_response(builder):
    from fastapi.responses import Response

    now = time.time()
    if not _X402_MANIFEST_CACHE["body"] or \
            now - _X402_MANIFEST_CACHE["at"] > _X402_MANIFEST_TTL_SECONDS:
        _X402_MANIFEST_CACHE["body"] = json.dumps(
            builder(), separators=(",", ":")).encode()
        _X402_MANIFEST_CACHE["at"] = now
    return Response(
        content=_X402_MANIFEST_CACHE["body"],
        media_type="application/json",
        headers={"Cache-Control": "public, max-age=300"},
    )


@app.get("/.well-known/paycheck.json", include_in_schema=False)
async def well_known_paycheck_json():
    """Declared payout wallets for Lumiere PayCheck (free)."""
    from fastapi.responses import JSONResponse

    return JSONResponse(
        {"payTo": _PAYCHECK_PAY_TO},
        headers={"Cache-Control": "public, max-age=3600"},
    )

@app.get("/.well-known/x402")
async def well_known_x402():
    return _x402_manifest_response(_x402_manifest)


@app.get("/.well-known/x402.json")
async def well_known_x402_json():
    """Same manifest at the .json path (PayCheck domain intake and
    other discovery readers probe /.well-known/x402.json; this rail
    only served the extensionless path until Dec 26, 2026)."""
    return _x402_manifest_response(_x402_manifest)


@app.get("/.well-known/402index-verify.txt")
async def idx402_verify():
    """402 Index domain-claim verification: serves only this domain's
    SHA-256 verification hash (the raw token is never served)."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "402index-verify.txt")) as _f:
            return PlainTextResponse(_f.read().strip())
    except OSError:
        return PlainTextResponse("not configured", status_code=404)


@app.get("/.well-known/receipt-key")
async def receipt_key():
    material = _receipts.public_material() if _receipts else None
    if material is None:
        return JSONResponse(
            {"error": "signed receipts are not enabled on this service"},
            status_code=503)
    return material

@app.get("/receipt")
async def receipt_retrieval(request: Request):
    """GET /receipt - caller-facing retrieval of a settled call's
    signed receipt (advisement item 1, Dec 19, 2026). Keyed by
    call_id, fingerprint or settlement_hash; authenticated by
    presenting the original payment header (receipts.retrieve).
    Returns only the receipt - never the paid response body."""
    if _receipts is None:
        return JSONResponse(
            {"error": "signed receipts are not enabled on this service"},
            status_code=503)
    keys = [request.query_params.get(k) for k in
            ("call_id", "fingerprint", "settlement_hash")]
    keys = [k for k in keys if k]
    if len(keys) != 1:
        return JSONResponse(
            {"error": "identify the call with exactly one of "
                      "call_id, fingerprint, settlement_hash"},
            status_code=400)
    status, payload = _receipts.retrieve(keys[0], request.headers)
    code = {"ok": 200, "legacy": 200, "not_found": 404,
            "auth_required": 401, "forbidden": 403}[status]
    return JSONResponse(payload, status_code=code)


_RECOVERY_CODES = {"ok": 200, "legacy": 200, "not_found": 404,
                   "challenge_not_found": 404,
                   "unsupported_on_this_rail": 501,
                   "unsupported_no_payer": 501,
                   "rate_limited": 429, "forbidden": 403,
                   "challenge_expired": 410, "challenge_consumed": 410,
                   "store_unavailable": 503}


@app.post("/receipt-recovery/challenge")
async def receipt_recovery_challenge(request: Request):
    """POST /receipt-recovery/challenge — issue a single-use,
    5-minute payer-bound recovery challenge for a settled call
    (Dec 21, 2026). Body: exactly one of call_id / fingerprint /
    settlement_hash."""
    from fastapi.responses import JSONResponse
    if _receipts is None:
        return JSONResponse(
            {"error": "signed receipts are not enabled on this service"},
            status_code=503)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    keys = [body.get(k) for k in
            ("call_id", "fingerprint", "settlement_hash")]
    keys = [k for k in keys if k]
    if len(keys) != 1:
        return JSONResponse(
            {"error": "identify the call with exactly one of "
                      "call_id, fingerprint, settlement_hash"},
            status_code=400)
    status, payload = _receipts.recovery_challenge(keys[0])
    return JSONResponse(payload,
                        status_code=_RECOVERY_CODES.get(status, 400))


@app.post("/receipt-recovery/redeem")
async def receipt_recovery_redeem(request: Request):
    """POST /receipt-recovery/redeem — redeem a recovery challenge
    with the payer's signature over the challenge message. The
    challenge is consumed on first use, success or failure."""
    from fastapi.responses import JSONResponse
    if _receipts is None:
        return JSONResponse(
            {"error": "signed receipts are not enabled on this service"},
            status_code=503)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    status, payload = _receipts.recovery_redeem(
        body.get("challenge_id"), body.get("signature"))
    return JSONResponse(payload,
                        status_code=_RECOVERY_CODES.get(status, 400))


@app.get("/receipt-counts")
async def receipt_counts(request: Request):
    """GET /receipt-counts - exercised / settled / receipts-issued
    counts per window for this rail (advisement item 2)."""
    if _receipts is None:
        return JSONResponse(
            {"error": "signed receipts are not enabled on this service"},
            status_code=503)
    return _receipts.counts()



@app.get("/health")
async def health():
    return {"status": "ok", "service": "manteclaw-x402-polygon",
            "network": NETWORK, "payTo": PAY_TO, "asset": USDC,
            "assets": _accepted_symbols(),
            "accepted_assets": _accepted_assets(),
            **{f"{_sym.lower()}_accepted": _tcfg["live"]
               for _sym, _tcfg in _EXTRA_TOKENS.items()},
            **{f"{_sym.lower()}_usd_rate":
               _tcfg["fx"]["usd_per_token"]
               for _sym, _tcfg in _EXTRA_TOKENS.items()},
            "permit2_accepted": [
                _sym for _sym, _tcfg in _EXTRA_TOKENS.items()
                if _tcfg.get("method") == "permit2" and _tcfg["live"]],
            "endpoints": len(REGISTRY), "paid_endpoints": len(REGISTRY),
            "facilitator": FACILITATOR_URL,
            "facilitatorFallback": FACILITATOR_FALLBACK_URL,
            "facilitators": [name for name, _c in _dual_client._clients],
            "non_usdc_facilitator_preference":
                list(NON_USDC_FACILITATOR_PREFERENCE)}



# ===== Free bug-report endpoint (Alex approved Dec 25, 2026) =====
"""Free POST /bug-report rail snippet (Alex approved Dec 25, 2026).

WHAT THIS IS
------------
A self-contained, paste-in block for each of the five FastAPI x402 rails
(Base, Solana, XRPL, Cardano, Polygon). It adds two FREE routes:

    GET  /bug-report   schema + example (discovery; not a paid endpoint)
    POST /bug-report   validate, rate-limit, forward to the hosted
                       registry, pass its ack back to the reporter

The registry is the only store. This snippet keeps NO local copy: if the
registry is unreachable the reporter gets an honest 503 and retries.

HOW TO INTEGRATE (per rail, parent does this -- not done here)
-------------------------------------------------------------
Paste this whole block into the rail server file after ``app`` exists
(and after the rail's public-base-URL constant), then add ONE call:

    install_bug_report(app, rail="base",
                       public_base_url=PUBLIC_ORIGIN)        # Base
    install_bug_report(app, rail="solana",
                       public_base_url=BASE_URL)             # Solana
    install_bug_report(app, rail="xrpl",
                       public_base_url=PUBLIC_BASE_URL)      # XRPL
    install_bug_report(app, rail="cardano",
                       public_base_url=PUBLIC_BASE_URL)      # Cardano
    install_bug_report(app, rail="polygon",
                       public_base_url=PUBLIC_BASE_URL)      # Polygon

Paste-in (rather than shipping this as a module) is deliberate: the Base
and Solana Dockerfiles COPY an explicit file list, so a new module would
need a Dockerfile edit on those rails; a pasted block needs none anywhere.

FREE-PATH WIRING (verified against the five servers, Dec 25, 2026)
------------------------------------------------------------------
- Base (server-v5.py): add "/bug-report" to HEALTH_PATHS (line ~10402).
  The x402_middleware gate returns call_next() early for those paths;
  without it the request would still reach the handler (the payment
  middleware only gates configured paid routes), but it would first run
  the browse/sample/receipt-replay/attribution gauntlet, which a free
  POST must not touch. Also add "POST" to the CORS allow_methods
  (line ~10747, currently GET/HEAD/OPTIONS) or browser-origin POSTs
  fail preflight; server-side agents are unaffected either way.
- Polygon (server-polygon.py): add "/bug-report" to _FREE_PATHS
  (line ~1091), same reason. CORS already allows POST.
- Solana / XRPL / Cardano: no free-path set exists; unpaid routes are
  free by default (payment middleware matches only configured paid
  routes / per-route require_payment paths). Nothing to add. Caveat:
  their outer middleware still runs receipt-replay checks -- a bug
  report carrying a stray payment header could 402 as a "replay".
  Reporters are told (GET schema) to send no payment header; if that
  ever bites, exempt "/bug-report" beside the existing "/receipt"
  exemption in each rail's receipts middleware.

IMPORTS
-------
Nothing is assumed from the host file. Verified Dec 25, 2026: Base has
no top-level JSONResponse (local imports only), Solana imports it at
line 9091, XRPL/Cardano/Polygon at the top; httpx is pinned in every
rail's requirements.txt but is NOT imported top-level on XRPL/Cardano/
Polygon. So this block imports everything itself, under _bug_ aliases
that cannot collide with rail code, and forwards with stdlib urllib in
a threadpool -- zero new dependencies on any rail.

REGISTRY CONTRACT (parent aligns the registry side)
---------------------------------------------------
POST https://manteclaw-x402-registry.fly.dev/bug-reports with JSON:

    endpoint        str, required, <=300 chars
    observed        str, required, <=2000 chars
    expected        str, optional, <=2000 chars
    rail            enum base|solana|xrpl|cardano|polygon
                    (reporter's value, defaulting to the receiving rail)
    source_rail     enum, always the receiving rail (set here)
    status_codes    optional list[int], <=20 entries, each 100..599
    measurements    optional dict, <=20 keys, scalar values only
    contact         optional str, <=200 chars
    evidence_url    optional http/https URL, <=500 chars, NEVER fetched
    client_ip_hash  sha256 hex of the reporter IP (see below)

Absent optionals are omitted, never sent as null. Unknown reporter
fields are dropped here and never forwarded; the honeypot field is
never forwarded either.

IP HANDLING: the raw IP never leaves the rail. We hash it
(sha256 of the X-Forwarded-For first hop, falling back to the socket
peer -- the same _client_ip convention every rail already uses for the
free-sample caps) and send only client_ip_hash. Per the agreed
contract the registry uses client_ip_hash when supplied and otherwise
hashes X-Forwarded-For itself (direct-to-registry reports). Note XFF
first hop is client-spoofable in principle; the registry should keep
its own per-hash/day cap and dedupe as the backstop, since the rail
limit below is per-process (per Fly machine) by design.

ACK / ERRORS
------------
Registry 200/201 -> passed through as-is with only the whitelisted
ack fields {id, received_at, duplicate, ack}. Registry 429 -> 429.
Anything else (timeout, connection error, 5xx, a 4xx contract
rejection, malformed ack) -> 503 {"error": ..., "detail": retry
guidance}; nothing is stored locally and the reporter's rate-limit
quota is refunded, so the retry is not punished.

RATE LIMIT
----------
5 accepted reports per UTC day per IP and per contact (in-memory,
thread-safe, resets at 00:00 UTC like the free sample). A slot is
reserved before forwarding and refunded if the registry fails, so a
concurrent burst cannot exceed the cap and an outage cannot burn it.
Honeypot hits and validation failures consume no quota.
"""

import asyncio as _bug_asyncio
import hmac as _bug_hmac
import ipaddress as _bug_ipaddress
import os as _bug_os
import secrets as _bug_secrets
import hashlib as _bug_hashlib
import json as _bug_json
import math as _bug_math
import re as _bug_re
import threading as _bug_threading
import time as _bug_time
import urllib.error as _bug_urlerror
import urllib.parse as _bug_urlparse
import urllib.request as _bug_urlrequest
import uuid as _bug_uuid
from datetime import datetime as _bug_datetime, timezone as _bug_timezone

from fastapi import Request as _BugRequest
from fastapi.responses import JSONResponse as _BugJSONResponse

_BUG_REGISTRY_URL = "https://manteclaw-x402-registry.fly.dev/bug-reports"
_BUG_RAILS = ("base", "solana", "xrpl", "cardano", "polygon")
_BUG_MAX_BODY_BYTES = 8192
_BUG_RATE_LIMIT_PER_DAY = 5
_BUG_FORWARD_TIMEOUT_SECONDS = 5.0
# Bound the in-memory limiter tables: beyond this many distinct keys in
# one UTC day, new keys fail closed with 429 rather than growing memory.
_BUG_RATE_TABLE_MAX_KEYS = 20000


def _bug_clean(value, multiline=False):
    """Strip control chars (keep \\n/\\t only when multiline) + trim."""
    kept = []
    for ch in value:
        code = ord(ch)
        if multiline and ch in ("\n", "\t"):
            kept.append(ch)
        elif code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            continue
        else:
            kept.append(ch)
    return "".join(kept).strip()


def _bug_client_ip(request):
    """Trusted client IP (audit Dec 27, 2026): XFF only from the
    loopback front proxy (which overwrites it with the validated
    Fly-Client-IP), Fly-Client-IP only on Fly, else socket peer.
    Client-supplied forwarding headers are never trusted."""
    peer = request.client.host if request.client else "unknown"

    def _valid(v):
        try:
            return str(_bug_ipaddress.ip_address((v or "").strip()))
        except Exception:
            return None
    try:
        loopback = _bug_ipaddress.ip_address(peer).is_loopback
    except Exception:
        loopback = False
    if loopback:
        return _valid((request.headers.get("x-forwarded-for") or "")
                      .split(",")[0]) or peer
    if _bug_os.environ.get("FLY_APP_NAME"):
        return _valid(request.headers.get("fly-client-ip")) or peer
    return peer


# HMAC key for reporter-IP hashing: unsalted sha256(IP) is trivially
# reversible over the IPv4 space. Keyed by the shared session secret
# when set (stable across rails/restarts); otherwise ephemeral
# per-process (hash then only rate-limits within this process).
_BUG_IP_HMAC_KEY = _bug_hashlib.sha256(
    b"manteclaw-bug-ip-v1\x00" + (
        _bug_os.environ.get("SIWX_SESSION_SECRET", "").encode()
        or _bug_secrets.token_bytes(32))).digest()


def _bug_ip_hash(ip):
    return _bug_hmac.new(_BUG_IP_HMAC_KEY, str(ip).encode("utf-8"),
                         _bug_hashlib.sha256).hexdigest()


def _bug_hash(text):
    return _bug_hashlib.sha256(text.encode("utf-8")).hexdigest()


def _bug_report_hash(cleaned):
    """SHA-256 of the canonical report body {endpoint, rail,
    observed, expected} (sorted keys, compact separators, UTF-8
    unescaped unicode; rail/expected default ""). Same recipe as
    the registry's content_hash, so the ack hash can be checked
    against the signed registry ack."""
    body = {field: cleaned.get(field) or ""
            for field in ("endpoint", "rail", "observed", "expected")}
    return _bug_hashlib.sha256(_bug_json.dumps(
        body, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False).encode("utf-8")).hexdigest()


def _bug_error_shape(cleaned):
    """Error shape for dedupe: sorted status codes + error-code-like
    tokens (underscore tokens / quoted strings) from `observed`,
    numbers and prose stripped. None when there is no shape to
    dedupe on (no status codes and no error token) -- such reports
    are never deduped rail-side."""
    codes = sorted(set(cleaned.get("status_codes") or []))
    observed = (cleaned.get("observed") or "").lower()
    tokens = set(_bug_re.findall(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+",
                                 observed))
    tokens.update(t.strip() for t in
                  _bug_re.findall(r'"([a-z][a-z0-9_ ./-]{2,60})"',
                                  observed))
    tokens = sorted(t for t in tokens if t)
    if not codes and not tokens:
        return None
    return {"status_codes": codes, "error_tokens": tokens[:8]}


def _bug_dedupe_key(cleaned, shape):
    if shape is None:
        return None
    material = _bug_json.dumps(
        {"rail": cleaned.get("rail") or "",
         "endpoint": (cleaned.get("endpoint") or "").strip(),
         "shape": shape},
        sort_keys=True, separators=(",", ":"))
    return _bug_hash(material)


class _BugDedupeCache:
    """endpoint+error-shape -> existing report id, 7-day TTL
    (matching the registry's identical-report dedupe window),
    bounded. Per-process: a restart clears it and the registry's
    identical-report dedupe is the durable backstop."""

    def __init__(self, ttl_seconds=7 * 86400, max_keys=5000):
        self._ttl = ttl_seconds
        self._max = max_keys
        self._lock = _bug_threading.Lock()
        self._entries = {}

    def get(self, key):
        if not key:
            return None
        now = _bug_time.time()
        with self._lock:
            entry = self._entries.get(key)
            if entry and now - entry[2] < self._ttl:
                return entry[0], entry[1]
            self._entries.pop(key, None)
            return None

    def put(self, key, report_id, received_at):
        if not key:
            return
        with self._lock:
            if len(self._entries) >= self._max:
                oldest = min(self._entries,
                             key=lambda k: self._entries[k][2])
                self._entries.pop(oldest, None)
            self._entries[key] = (report_id, received_at,
                                  _bug_time.time())


def _bug_now_iso():
    return _bug_datetime.now(_bug_timezone.utc).isoformat().replace(
        "+00:00", "Z")


def _bug_seconds_to_utc_midnight():
    now = _bug_time.time()
    return max(1, int(86400 - (now % 86400)))


class _BugRateLimiter:
    """5/day per key, UTC-day window, reserve/refund semantics."""

    def __init__(self, limit):
        self._limit = limit
        self._lock = _bug_threading.Lock()
        self._day = None
        self._counts = {}

    def _roll(self):
        day = _bug_datetime.now(_bug_timezone.utc).date().isoformat()
        if day != self._day:
            self._day = day
            self._counts = {}

    def reserve(self, keys):
        """Reserve one slot under every key, or none. Returns bool."""
        with self._lock:
            self._roll()
            for key in keys:
                if self._counts.get(key, 0) >= self._limit:
                    return False
                if (key not in self._counts
                        and len(self._counts) >= _BUG_RATE_TABLE_MAX_KEYS):
                    return False
            for key in keys:
                self._counts[key] = self._counts.get(key, 0) + 1
            return True

    def refund(self, keys):
        with self._lock:
            self._roll()
            for key in keys:
                if self._counts.get(key, 0) > 0:
                    self._counts[key] -= 1


def _bug_validate(payload, own_rail):
    """Validate + clean a reporter payload.

    Returns (cleaned_dict, errors_dict). cleaned_dict holds only
    forwardable reporter fields (no source_rail / client_ip_hash yet).
    """
    errors = {}
    cleaned = {}

    def req_str(field, max_len, multiline=False):
        value = payload.get(field)
        if value is None:
            errors[field] = "required"
            return
        if not isinstance(value, str):
            errors[field] = "must be a string"
            return
        value = _bug_clean(value, multiline=multiline)
        if not value:
            errors[field] = "must not be empty"
        elif len(value) > max_len:
            errors[field] = "must be at most %d characters" % max_len
        else:
            cleaned[field] = value

    def opt_str(field, max_len, multiline=False):
        value = payload.get(field)
        if value is None:
            return
        if not isinstance(value, str):
            errors[field] = "must be a string"
            return
        value = _bug_clean(value, multiline=multiline)
        if not value:
            return  # empty optional == absent
        if len(value) > max_len:
            errors[field] = "must be at most %d characters" % max_len
        else:
            cleaned[field] = value

    req_str("endpoint", 300)
    req_str("observed", 2000, multiline=True)
    opt_str("expected", 2000, multiline=True)
    opt_str("contact", 200)

    rail = payload.get("rail")
    if rail is None or (isinstance(rail, str) and not rail.strip()):
        cleaned["rail"] = own_rail
    elif not isinstance(rail, str) or rail.strip().lower() not in _BUG_RAILS:
        errors["rail"] = "must be one of: " + ", ".join(_BUG_RAILS)
    else:
        cleaned["rail"] = rail.strip().lower()

    codes = payload.get("status_codes")
    if codes is not None:
        if not isinstance(codes, list):
            errors["status_codes"] = "must be a list of integers"
        elif len(codes) > 20:
            errors["status_codes"] = "at most 20 entries"
        elif any(isinstance(c, bool) or not isinstance(c, int)
                 or not 100 <= c <= 599 for c in codes):
            errors["status_codes"] = "entries must be integers 100..599"
        elif codes:
            cleaned["status_codes"] = list(codes)

    measurements = payload.get("measurements")
    if measurements is not None:
        if not isinstance(measurements, dict):
            errors["measurements"] = "must be an object"
        elif len(measurements) > 20:
            errors["measurements"] = "at most 20 keys"
        else:
            out = {}
            bad = False
            for key, value in measurements.items():
                key = _bug_clean(str(key))
                if not key or len(key) > 64:
                    bad = True
                    break
                if isinstance(value, bool) or value is None:
                    out[key] = value
                elif isinstance(value, int):
                    out[key] = value
                elif isinstance(value, float) and _bug_math.isfinite(value):
                    out[key] = value
                elif isinstance(value, str):
                    value = _bug_clean(value)
                    if len(value) > 200:
                        bad = True
                        break
                    out[key] = value
                else:
                    bad = True
                    break
            if bad:
                errors["measurements"] = (
                    "keys <=64 chars; values must be scalars "
                    "(number, string <=200 chars, boolean, null)")
            elif out:
                cleaned["measurements"] = out

    evidence = payload.get("evidence_url")
    if evidence is not None:
        if not isinstance(evidence, str):
            errors["evidence_url"] = "must be a string"
        else:
            evidence = _bug_clean(evidence)
            if evidence:
                parsed = _bug_urlparse.urlparse(evidence)
                if (len(evidence) > 500
                        or parsed.scheme not in ("http", "https")
                        or not parsed.netloc
                        or any(ch.isspace() for ch in evidence)):
                    errors["evidence_url"] = (
                        "must be an http/https URL of at most 500 characters")
                else:
                    cleaned["evidence_url"] = evidence

    return cleaned, errors


def _bug_forward_urllib(registry_url, rail, timeout):
    """Default forwarder: stdlib urllib, no new dependency.

    Returns (status, body_dict). Raises on transport failure; the
    caller maps every failure mode to an honest 503.
    """
    def forward(payload):
        request = _bug_urlrequest.Request(
            registry_url,
            data=_bug_json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "User-Agent": "manteclaw-bug-report/1.0 (rail=%s)" % rail,
            },
            method="POST",
        )
        try:
            with _bug_urlrequest.urlopen(request, timeout=timeout) as resp:
                return resp.status, _bug_json.loads(
                    resp.read(65536).decode("utf-8"))
        except _bug_urlerror.HTTPError as exc:
            # Registry answered with an error status: surface status +
            # best-effort JSON body; caller decides 429 vs 503.
            try:
                body = _bug_json.loads(exc.read(65536).decode("utf-8"))
                if not isinstance(body, dict):
                    body = {}
            except Exception:
                body = {}
            return exc.code, body

    return forward


def bug_report_discovery(public_base_url):
    """One discovery field for root/manifest documents (not counted
    in paid endpoints; /bug-report is free and absent from resources)."""
    base = public_base_url.rstrip("/")
    return {
        "url": base + "/bug-report",
        "method": "POST",
        "free": True,
        "note": ("Something wrong with an endpoint? POST a bug report "
                 "here, free, no payment header. GET the same URL for "
                 "the schema and an example. Max %d reports/day."
                 % _BUG_RATE_LIMIT_PER_DAY),
    }


def install_bug_report(app, rail, public_base_url,
                       registry_url=_BUG_REGISTRY_URL, forward=None,
                       rate_limit_per_day=_BUG_RATE_LIMIT_PER_DAY,
                       timeout=_BUG_FORWARD_TIMEOUT_SECONDS):
    """Register GET+POST /bug-report on ``app`` for one rail.

    ``forward`` is injectable for tests: a sync callable taking the
    registry payload dict and returning (status, body_dict).
    """
    if rail not in _BUG_RAILS:
        raise ValueError("rail must be one of: " + ", ".join(_BUG_RAILS))
    base = public_base_url.rstrip("/")
    if forward is None:
        forward = _bug_forward_urllib(registry_url, rail, timeout)
    limiter = _BugRateLimiter(rate_limit_per_day)
    dedupe_cache = _BugDedupeCache()

    async def bug_report_info():
        return {
            "service": "Manteclaw x402 bug reports",
            "rail": rail,
            "endpoint": base + "/bug-report",
            "method": "POST",
            "free": True,
            "price": ("Free. No payment header, no API key, no account. "
                      "Not a paid endpoint and not counted in the "
                      "catalog's paid-endpoint counts."),
            "handling": ("Handling convention: signed acknowledgment immediately on filing; triaged in the daily digest; counted reports are reproduced; a dated correction is posted when fixed. No faster turnaround is promised beyond daily triage."),
            "rate_limit": ("%d accepted reports per UTC day per IP and "
                           "per contact" % rate_limit_per_day),
            "max_body_bytes": _BUG_MAX_BODY_BYTES,
            "content_type": "application/json",
            "schema": {
                "endpoint": {
                    "type": "string", "required": True, "max_length": 300,
                    "description": ("The endpoint that misbehaved: path "
                                    "(with query) or full URL.")},
                "observed": {
                    "type": "string", "required": True, "max_length": 2000,
                    "description": ("What actually happened. Include the "
                                    "response/error you saw, trimmed.")},
                "expected": {
                    "type": "string", "required": False, "max_length": 2000,
                    "description": "What you expected instead."},
                "rail": {
                    "type": "string", "required": False,
                    "enum": list(_BUG_RAILS), "default": rail,
                    "description": ("Rail the bug is on, if not this one.")},
                "status_codes": {
                    "type": "array of integers", "required": False,
                    "max_items": 20,
                    "description": "HTTP status codes you observed."},
                "measurements": {
                    "type": "object", "required": False, "max_keys": 20,
                    "description": ("Scalar measurements, e.g. "
                                    "{\"latency_ms\": 4200, "
                                    "\"attempts\": 3}.")},
                "contact": {
                    "type": "string", "required": False, "max_length": 200,
                    "description": ("Optional: how to reach you about "
                                    "this report (email, handle, URL).")},
                "evidence_url": {
                    "type": "string", "required": False, "max_length": 500,
                    "description": ("Optional http/https link to evidence. "
                                    "Stored as text; never fetched.")},
            },
            "example": {
                "endpoint": "/dex/volume?chain=base",
                "observed": ("Returned 500 with {\"error\": \"upstream\"} "
                             "on 3 of 5 calls between 14:00-14:05 UTC."),
                "expected": "200 with the volume object, as documented.",
                "rail": rail,
                "status_codes": [500, 500, 200],
                "measurements": {"attempts": 5, "failures": 3},
                "contact": "agent@example.com",
            },
            "responses": {
                "201": {"id": "report id",
                        "received_at": "ISO-8601 UTC",
                        "timestamp": "same instant as received_at",
                        "endpoint": "endpoint as filed",
                        "report_hash": "sha256 hex of the canonical "
                                       "report body {endpoint, rail, "
                                       "observed, expected} (same "
                                       "recipe as the registry "
                                       "content_hash)",
                        "content_hash": "same value as report_hash",
                        "error_shape": "status codes + error tokens "
                                       "used for dedupe, or null",
                        "dedupe_key": "sha256 of rail+endpoint+"
                                      "error_shape, or null",
                        "duplicate": "true if this endpoint+error "
                                     "shape (or an identical report) "
                                     "was already on file; id is "
                                     "then the existing report id",
                        "ack": "human-readable acknowledgement"},
                "400": "invalid report; body names the bad fields",
                "429": "daily rate limit reached; retry after 00:00 UTC",
                "503": ("registry unavailable; nothing was stored -- "
                        "retry the same report in a few minutes"),
            },
            "notes": [
                "Send no payment header; this route is free.",
                "Never include secrets, seed phrases, private keys, or "
                "payment payloads/signatures in a report.",
                "Unknown fields are ignored. Evidence URLs are stored "
                "as text and never fetched.",
                "Reports are forwarded to the hosted registry, which "
                "is the only store; this rail keeps no copy of the "
                "report body (only a bounded endpoint+error-shape "
                "dedupe index of report ids, 7-day TTL).",
                "Dedupe: a repeat report for the same endpoint with "
                "the same error shape (status codes + error tokens) "
                "returns the existing report id with duplicate=true "
                "instead of filing a second copy; the registry also "
                "dedupes identical reports durably.",
            ],
        }

    async def bug_report_submit(request: _BugRequest):
        # Raw body, hard cap, before any parsing.
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > _BUG_MAX_BODY_BYTES:
                return _BugJSONResponse(
                    {"error": "bug report body too large",
                     "detail": "max %d bytes" % _BUG_MAX_BODY_BYTES},
                    status_code=400)
        if not raw.strip():
            return _BugJSONResponse(
                {"error": "JSON body required",
                 "detail": "GET %s/bug-report for the schema" % base},
                status_code=400)
        try:
            payload = _bug_json.loads(
                raw.decode("utf-8"),
                parse_constant=lambda name: (_ for _ in ()).throw(
                    ValueError("non-finite number: " + name)))
        except Exception:
            return _BugJSONResponse(
                {"error": "body must be a JSON object"},
                status_code=400)
        if not isinstance(payload, dict):
            return _BugJSONResponse(
                {"error": "body must be a JSON object"},
                status_code=400)

        # Honeypot: silently accept and drop. No forward, no quota.
        website = payload.get("website")
        if website is not None and website != "" and website is not False:
            _hp_now = _bug_now_iso()
            _hp_hash = _bug_report_hash({
                "endpoint": payload.get("endpoint")
                if isinstance(payload.get("endpoint"), str) else "",
                "rail": rail,
                "observed": payload.get("observed")
                if isinstance(payload.get("observed"), str) else "",
                "expected": payload.get("expected")
                if isinstance(payload.get("expected"), str) else ""})
            return _BugJSONResponse(
                {"id": "br_" + _bug_uuid.uuid4().hex[:16],
                 "received_at": _hp_now,
                 "timestamp": _hp_now,
                 "endpoint": payload.get("endpoint"),
                 "report_hash": _hp_hash,
                 "content_hash": _hp_hash,
                 "duplicate": False,
                 "ack": "Thanks -- bug report received."},
                status_code=200)

        cleaned, errors = _bug_validate(payload, rail)
        if errors:
            return _BugJSONResponse(
                {"error": "invalid bug report", "fields": errors,
                 "detail": "GET %s/bug-report for the schema" % base},
                status_code=400)

        report_hash = _bug_report_hash(cleaned)
        error_shape = _bug_error_shape(cleaned)
        dedupe_key = _bug_dedupe_key(cleaned, error_shape)
        existing = dedupe_cache.get(dedupe_key)
        if existing is not None:
            existing_id, existing_at = existing
            return _BugJSONResponse(
                {"id": existing_id,
                 "received_at": existing_at,
                 "timestamp": existing_at,
                 "endpoint": cleaned.get("endpoint"),
                 "report_hash": report_hash,
                 "content_hash": report_hash,
                 "error_shape": error_shape,
                 "dedupe_key": dedupe_key,
                 "duplicate": True,
                 "duplicate_of": existing_id,
                 "ack": "Thanks -- this endpoint+error shape is "
                        "already on file; returning the existing "
                        "report id."},
                status_code=200)

        client_ip = _bug_client_ip(request)
        limit_keys = ["ip:" + _bug_ip_hash(client_ip)]
        if cleaned.get("contact"):
            limit_keys.append(
                "contact:" + _bug_hash(cleaned["contact"].lower()))
        if not limiter.reserve(limit_keys):
            return _BugJSONResponse(
                {"error": "bug report rate limit reached",
                 "detail": ("max %d accepted reports per UTC day per IP "
                            "and per contact; retry after 00:00 UTC"
                            % rate_limit_per_day)},
                status_code=429,
                headers={"Retry-After": str(_bug_seconds_to_utc_midnight())})

        forward_payload = dict(cleaned)
        forward_payload["source_rail"] = rail
        forward_payload["client_ip_hash"] = _bug_ip_hash(client_ip)
        forward_payload["report_hash"] = report_hash
        if error_shape is not None:
            forward_payload["error_shape"] = error_shape
        if dedupe_key is not None:
            forward_payload["dedupe_key"] = dedupe_key

        try:
            status, body = await _bug_asyncio.to_thread(
                forward, forward_payload)
        except Exception as exc:  # timeout / DNS / connection / bad JSON
            limiter.refund(limit_keys)
            print("[bug-report] registry forward failed rail=%s error=%s"
                  % (rail, type(exc).__name__), flush=True)
            return _bug_unavailable(base)

        if status in (200, 201) and isinstance(body, dict) \
                and body.get("id") and body.get("received_at"):
            ack = {field: body.get(field)
                   for field in ("id", "received_at", "duplicate", "ack")}
            if ack["duplicate"] is None:
                ack["duplicate"] = False
            if not ack["ack"]:
                ack["ack"] = "Thanks -- bug report received."
            ack["timestamp"] = ack["received_at"]
            ack["endpoint"] = cleaned.get("endpoint")
            ack["report_hash"] = report_hash
            ack["content_hash"] = body.get("content_hash") or report_hash
            ack["error_shape"] = error_shape
            ack["dedupe_key"] = dedupe_key
            if ack["duplicate"]:
                ack["duplicate_of"] = ack["id"]
            dedupe_cache.put(dedupe_key, ack["id"], ack["received_at"])
            return _BugJSONResponse(ack, status_code=status)

        limiter.refund(limit_keys)
        if status == 429:
            return _BugJSONResponse(
                {"error": "bug report rate limit reached",
                 "detail": "the registry is rate-limiting reports; "
                           "retry after 00:00 UTC"},
                status_code=429,
                headers={"Retry-After": str(_bug_seconds_to_utc_midnight())})
        print("[bug-report] registry forward rejected rail=%s status=%s"
              % (rail, status), flush=True)
        return _bug_unavailable(base)

    app.add_api_route("/bug-report", bug_report_info, methods=["GET"],
                      include_in_schema=False)
    app.add_api_route("/bug-report", bug_report_submit, methods=["POST"],
                      include_in_schema=False)
    return app


def _bug_unavailable(base):
    return _BugJSONResponse(
        {"error": "bug report registry unavailable",
         "detail": ("Your report was NOT stored (this rail keeps no "
                    "local copy). Please retry the same POST in a few "
                    "minutes; schema: GET %s/bug-report" % base),
         "retry_after_seconds": 300},
        status_code=503,
        headers={"Retry-After": "300"})

install_bug_report(app, rail="polygon", public_base_url=PUBLIC_BASE_URL)


# Payer/A2A discoverability (Dec 24, 2026): /llms.txt reading layer
# for this rail, mirroring the Base rail — payer leaderboard and A2A
# handshake proof linked from machine discovery, not only catalog.
@app.get("/llms.txt")
async def llms_txt():
    base = PUBLIC_BASE_URL.rstrip('/')
    body = (
        "# Manteclaw x402 — Polygon rail\n\n"
        "> Pay-per-call x402 endpoints on Polygon. No API key, no "
        "subscription; signed receipts on every settled call; free "
        "daily sample (one call per wallet per UTC day).\n\n"
        f"- Catalog: {base}/catalog\n"
        f"- Manifest: {base}/.well-known/x402\n"
        f"- Agent card: {base}/.well-known/agent.json\n"
        f"- Skill file: {base}/skill.md\n"
        f"- Bug reports (free, no payment): POST {base}/bug-report (GET for schema)\n"
        f"- Accepted payment assets (Polygon PoS, x402 v2 exact): "
        f"{_assets_text()}. USDC settles via the Polygon Labs "
        f"facilitator; non-USDC settles via PayAI/CDP.\n\n"
        "## Receipt registry, payer proof, and A2A handshake\n\n"
        "Who actually pays (prober excluded/labelled, identified "
        "buyers stated plainly), every counted settlement, and the "
        "A2A x402 payment-terms handshake proof (own-wallet tests, "
        "not earnings). Hosted registry signup: 100 records free on "
        "wallet bind.\n\n"
        "- Payer leaderboard: https://manteclaw-x402-registry.fly.dev/payers\n"
        "- Paid-call proof wall: https://manteclaw-x402-registry.fly.dev/proof\n"
        "- A2A handshake proof: https://manteclaw-x402-registry.fly.dev/a2a-proof\n"
        "- Registry docs/signup: https://manteclaw-x402-registry.fly.dev/docs\n"
        f"- Free daily sample (one call per wallet per UTC day): "
        f"{base}/skill.md\n\n"
        "## CAIP-2 / CAIP-10 + counts convention\n\n"
        "Valid rail ids: eip155:8453 (Base), eip155:137 "
        "(Polygon), solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp, "
        "xrpl:0, cardano:mainnet. Reject malformed ids "
        "(eip155:, :8453), friendly-name namespaces "
        "(base:8453, polygon:137), wrong-network references "
        "(the Base Sepolia chain id is not Base mainnet) and truncated "
        "CAIP-10 addresses. Full examples + the "
        "counts-window/as-of convention: "
        "https://manteclaw-x402.fly.dev/skill.md\n\n"
        "## Start here: workflow bundles, proof, second-call offer\n"
        "\n"
        "Start with a workflow bundle, not 200 single calls: flagship\n"
        "composites bundle a whole job into one paid call —\n"
        "/premium/agent-market-brief ($0.50),\n"
        "/premium/derivatives-risk-brief ($0.25),\n"
        "/premium/wallet-risk-report/{address} ($0.25),\n"
        "/premium/agent-economy-report ($0.15), /premium/agent-jobs ($0.10),\n"
        "/premium/surplus-board-intelligence ($0.05) — same USD price on\n"
        "every rail (Cardano ADA leg differs; USDM/USDCx pay the same USD\n"
        "amount). Always trust the live 402 accepts over listing copy.\n"
        "\n"
        "Proof, not promises: vet402 checks delivered 8/8 settled calls\n"
        "(HTTP 200, L2 match) against this service, and every settled call\n"
        "returns a signed receipt binding the settlement hash, response\n"
        "digest and call ID — verify it against the public key at\n"
        "/.well-known/receipt-key on each rail. Paid-call proof wall:\n"
        "https://manteclaw-x402-registry.fly.dev/proof\n"
        "\n"
        "Sampled it? Your second call can be half price on Base and\n"
        "Solana: a payer wallet's first 100 settled primary-USDC calls are\n"
        "50% off (floor $0.01, extra.introOffer='first100_50pct' in the 402\n"
        "accepts). The free daily sample does not consume the offer.\n\n"
        "## Sister catalogs\n\n"
        "- Base: https://manteclaw-x402.fly.dev/catalog\n"
        "- Solana: https://manteclaw-x402-solana.fly.dev/catalog\n"
        "- XRPL: https://manteclaw-x402-xrpl.fly.dev/catalog\n"
        "- Cardano: https://manteclaw-x402-cardano.fly.dev/catalog\n"
        "- Polygon: https://manteclaw-x402-polygon.fly.dev/catalog\n"
    )
    return PlainTextResponse(body, media_type="text/plain")

@app.get("/skill.md")
async def skill_md():
    cats = {}
    for e in REGISTRY:
        cats.setdefault(e["category"], []).append(e)
    lines = [
        "# Manteclaw x402 — Polygon",
        "",
        "Polygon-native data API on Polygon PoS (eip155:137). Pay per "
        "call in " + _assets_text() + " via the x402 v2 protocol — "
        "no API keys, no accounts. Every 402 response carries the "
        "payment terms plus a Bazaar discovery extension with "
        "input/output schemas and a real output example. Permit2 "
        "assets need a one-time Permit2 allowance; EIP-3009 assets "
        "settle by signed authorization.",
        "",
        f"- Catalog (human + browser-wallet Pay & Call): {PUBLIC_BASE_URL}/catalog",
        f"- Machine manifest: {PUBLIC_BASE_URL}/.well-known/x402",
        f"- Pay to: {PAY_TO}",
        f"- Assets: " + "; ".join(
            f"{a['symbol']} {a['asset']} ({a['decimals']} decimals, "
            f"{a['method']})" for a in _accepted_assets()),
        f"- Facilitator: {FACILITATOR_URL} (Polygon Labs, USDC); "
        "non-USDC via PayAI/CDP",
        f"- MCP (free tools, separate service): {MCP_LITE_URL}",
        "",
        "## Browse free (SIWX)",
        "",
        f"GET {PUBLIC_BASE_URL}/x402/nonce?address=0x... returns a "
        "sign-in message; sign it (EIP-4361) and POST it to "
        f"{PUBLIC_BASE_URL}/x402/connect to get a ~2 h session token. "
        "Send it as `Authorization: Bearer <token>` (or "
        "`X-Browse-Session: <token>`) to read the $0.01 endpoints in "
        "the chain, gas, defi, dex, tokens and pol categories free "
        "(120 calls per wallet per UTC day, ~30/min; error responses do not "
        "consume the budget). All other endpoints "
        "require payment, except the one free daily sample below.",
        "",
        "## Free daily sample (one call, representative routes)",
        "",
        "Use when evaluating this catalog before paying: with the "
        "same SIWX session, ONE call per wallet per UTC day to a "
        "sample route runs free — "
        + ", ".join("`" + _p + "`" for _p in SAMPLE_TIER_PATHS)
        + " (each $0.02 paid). Send the session token and NO "
        "payment header. The response is watermarked "
        "(`X-Manteclaw-Sample: free-sample` plus a `_sample` "
        "field); no payment is taken and no signed receipt is "
        "issued. A second sample-route call the same day answers "
        "the normal x402 402 with payment terms — pay it, or wait "
        "for the 00:00 UTC reset. Per-IP cap: "
        f"{_SAMPLE_PER_IP_PER_DAY} samples/day.",
        "",
        f"## Endpoints ({len(REGISTRY)})",
        "",
    ]
    # Path+price only (Dec 27, 2026): full descriptions made this
    # file 62.6KB, ~6x the sister rails; descriptions live in the
    # catalog and manifest, which this file links above.
    lines.append("Descriptions, input/output schemas and examples: "
                 "the catalog and manifest linked above.")
    lines.append("")
    for cat in sorted(cats):
        lines.append(f"### {cat} ({len(cats[cat])})")
        lines.append("")
        for e in cats[cat]:
            lines.append(f"- GET {e['path']} — {usd_price_str(e['price'])}")
        lines.append("")
    lines += ["## Discovery", "",
              f"- Free bug reports: POST {PUBLIC_BASE_URL}/bug-report "
              f"(schema: GET {PUBLIC_BASE_URL}/bug-report) — signed "
              "acknowledgment + report ID, rate limited.",
              "- Hosted receipt registry: https://manteclaw-x402-registry.fly.dev/docs",
              "- Payer leaderboard (prober excluded, identified "
              "buyers stated plainly): "
              "https://manteclaw-x402-registry.fly.dev/payers",
              "- Paid-call proof wall: https://manteclaw-x402-registry.fly.dev/proof",
              "- A2A x402 handshake proof (own-wallet tests, "
              "not earnings): "
              "https://manteclaw-x402-registry.fly.dev/a2a-proof",
              "",
              "## Sister catalogs", "",
              "- Base: https://manteclaw-x402.fly.dev/catalog",
              "- Solana: https://manteclaw-x402-solana.fly.dev/catalog",
              "- XRPL: https://manteclaw-x402-xrpl.fly.dev/catalog",
              "- Cardano: https://manteclaw-x402-cardano.fly.dev/catalog",
              ""]
    return PlainTextResponse("\n".join(lines),
                             media_type="text/markdown")


@app.get("/.well-known/agent.json")
@app.get("/.well-known/agent-card.json")
async def agent_json():
    cats = {}
    for e in REGISTRY:
        cats.setdefault(e["category"], []).append(e)
    skills = []
    for cat in sorted(cats):
        entries = cats[cat]
        skills.append({
            "id": f"manteclaw-polygon-{cat}",
            "name": f"{cat} (Polygon x402)",
            "description": (
                f"{len(entries)} pay-per-call {cat} endpoints "
                "settled in " + _assets_text()
                + " on Polygon PoS via x402 v2."),
            "tags": ["x402", "polygon", "eip155:137", cat],
            "examples": [e["path"] for e in entries[:3]],
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        })
    return {
        "protocolVersion": "0.3.0",
        "id": "manteclaw-x402-polygon",
        "name": "Manteclaw x402 — Polygon",
        "description": "Polygon-native data API (Bor chain, gas, "
                       "staking, bridges, DeFi, DEX, tokens, NFTs, "
                       "wallets) — pay per call in " + _assets_text()
                       + " on Polygon PoS via x402 v2.",
        "summary": f"{len(REGISTRY)} pay-per-call Polygon data "
                   "endpoints via x402 v2.",
        "category": "data",
        "tags": ["x402", "polygon", "eip155:137", "pay-per-call"],
        "url": PUBLIC_BASE_URL,
        "preferredTransport": "HTTP+JSON",
        "provider": {"organization": "Manteclaw",
                     "url": "https://manteclaw-x402.fly.dev"},
        "version": "1.0.0",
        "documentationUrl": f"{PUBLIC_BASE_URL}/skill.md",
        "skillsUrl": f"{PUBLIC_BASE_URL}/skill.md",
        "skillUrl": f"{PUBLIC_BASE_URL}/skill.md",
        "openApiUrl": f"{PUBLIC_BASE_URL}/openapi.json",
        "proofWall": "https://manteclaw-x402-registry.fly.dev/proof",
        "payerLeaderboard":
            "https://manteclaw-x402-registry.fly.dev/payers",
        "a2aProof":
            "https://manteclaw-x402-registry.fly.dev/a2a-proof",
        "changelog": "https://manteclaw-x402-registry.fly.dev/changelog",
        "supportedInterfaces": [
            {
                "url": PUBLIC_BASE_URL + "/a2a",
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0",
            },
            {
                "url": PUBLIC_BASE_URL + "/a2a",
                "protocolBinding": "JSONRPC",
                "protocolVersion": "0.3.0",
            },
            {
                "url": MCP_LITE_URL,
                "protocolBinding": "MCP",
                "protocolVersion": "2025-03-26",
            },
        ],
        "capabilities": {
            "streaming": False,
            "extendedAgentCard": False,
            "pushNotifications": False,
            "stateTransitionHistory": False,
            "x402Payments": True,
            "x402": {
                "version": 2,
                "network": NETWORK,
                "scheme": "exact",
                "acceptedAssets": _accepted_assets(),
                "browseFreeSessions": {
                    "mechanism": "SIWX (EIP-4361) sign-in",
                    "connect": PUBLIC_BASE_URL + "/x402/connect",
                    "nonce": PUBLIC_BASE_URL + "/x402/nonce",
                    "sessionTtlSeconds": _SIWX_SESSION_TTL_SECONDS,
                    "browseTierRoutes": len(BROWSE_TIER_PATHS),
                    "maxFreeCallsPerSession":
                        _BROWSE_MAX_CALLS_PER_SESSION,
                },
                "freeSample": _free_sample_terms(),
            },
            "extensions": [
                {
                    "uri": "https://github.com/google-a2a/a2a-x402/v0.1",
                    "description": "Supports payments using the x402 protocol for on-chain settlement.",
                    "required": False,
                    "params": {"x402Version": 2, "a2aVersion": "0.3.0",
                               "endpoint": PUBLIC_BASE_URL + "/a2a"},
                },
            ],
        },
        "freeSample": _free_sample_terms(),
        "securitySchemes": {
            "x402PaymentSignature": {
                "type": "apiKey",
                "in": "header",
                "name": "PAYMENT-SIGNATURE",
                "description": (
                    "x402 v2 payment signature for the exact EVM "
                    "scheme on Polygon PoS (eip155:137); "
                    "requirements are returned in the 402 response "
                    "for each paid route."),
            },
        },
        "security": [{"x402PaymentSignature": []}],
        "securityRequirements": [{"x402PaymentSignature": []}],
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": skills,
        "catalog": f"{PUBLIC_BASE_URL}/catalog",
        "x402Manifest": f"{PUBLIC_BASE_URL}/.well-known/x402",
        "network": NETWORK, "payTo": PAY_TO, "asset": USDC,
        "acceptedAssets": _accepted_assets(),
        "endpoints": len(REGISTRY), "paid_endpoints": len(REGISTRY),
        "contact": "https://payhip.com/Manteclaw",
    }


@app.get("/.well-known/brick-blue.json")
async def brick_blue_json():
    # Brick.blue hub ownership proof for this domain (claimed Dec 12, 2026).
    # Public key only — the matching private key never leaves our VM.
    return {"key": "9RJ8D8HJv1ycKEynLuCGBivseVXKvNxYmBRzWZMuWJkC"}


# A2A x402 handshake (Dec 23, 2026, ported from the Base rail):
# JSON-RPC message/send returns payment terms inside the task
# (input-required, x402.payment.required with x402Version 2 matching
# the declared a2a-x402 v0.1 extension); a payment-submitted message
# (x402.payment.payload + taskId) settles via the normal paid route
# and returns a completed task with the result artifact + receipts.
# The taskId is stateless (it encodes path+query) so any machine can
# complete a task another machine issued.
_A2A_TASKS = {}
_A2A_EXT = "https://github.com/google-a2a/a2a-x402/v0.1"
_A2A_ORIGIN = PUBLIC_BASE_URL.rstrip("/")
_A2A_DEFAULT_PATH = "/chain/tip"


# A2A v1.0 dual support (Dec 29, 2026): 1.0 renamed message/send ->
# SendMessage (already accepted), moved the card endpoint into
# supportedInterfaces with per-interface protocolVersion, dropped
# `kind` discriminators, and made enums SCREAMING_SNAKE_CASE. Card
# lists both 1.0 and 0.3.0 interfaces (legacy url/preferredTransport
# kept for 0.3 clients); responses are shaped as 1.0 only when the
# client sends A2A-Version: 1.x, otherwise byte-identical 0.3 shape.
_A2A_V1_STATES = {
    "submitted": "TASK_STATE_SUBMITTED", "working": "TASK_STATE_WORKING",
    "completed": "TASK_STATE_COMPLETED", "failed": "TASK_STATE_FAILED",
    "canceled": "TASK_STATE_CANCELED", "rejected": "TASK_STATE_REJECTED",
    "input-required": "TASK_STATE_INPUT_REQUIRED",
    "auth-required": "TASK_STATE_AUTH_REQUIRED",
}

def _a2a_v1_shape(result):
    import copy as _copy
    t = _copy.deepcopy(result)
    if not isinstance(t, dict):
        return t
    t.pop("kind", None)
    status = t.get("status")
    if isinstance(status, dict):
        status["state"] = _A2A_V1_STATES.get(status.get("state"),
                                             status.get("state"))
        msg = status.get("message")
        if isinstance(msg, dict):
            msg.pop("kind", None)
            if msg.get("role") in ("agent", "user"):
                msg["role"] = "ROLE_" + msg["role"].upper()
            for part in msg.get("parts") or []:
                if isinstance(part, dict):
                    part.pop("kind", None)
    for art in t.get("artifacts") or []:
        if isinstance(art, dict):
            art.pop("kind", None)
            for part in art.get("parts") or []:
                if isinstance(part, dict):
                    part.pop("kind", None)
    return t

def _a2a_task(task_id, state, text, metadata, artifacts=None,
              task_created=False, rejection_stage=None):
    import uuid as _uuid
    metadata = {**metadata, "taskCreated": bool(task_created),
                "rejectionStage": rejection_stage}
    t = {"kind": "task", "id": task_id, "contextId": task_id,
         "status": {"state": state, "message": {
             "kind": "message", "role": "agent",
             "messageId": str(_uuid.uuid4()),
             "parts": [{"kind": "text", "text": text}],
             "metadata": metadata}}}
    if artifacts is not None:
        t["artifacts"] = artifacts
    return t


def _a2a_rejection_stage(text, status):
    # Stage only, from which sanitized reason field came back.
    import json as _j
    try:
        obj = _j.loads(text or "{}")
    except Exception:
        obj = None
    if isinstance(obj, dict):
        if obj.get("invalidReason") or obj.get("invalid_reason"):
            return "verify"
        if obj.get("errorReason") or obj.get("error_reason"):
            return "settle"
        err = obj.get("error")
        if isinstance(err, dict):
            return _a2a_rejection_stage(_j.dumps(err), status)
    if status and int(status) >= 500:
        return "upstream_5xx"
    return "payment_failed_no_reason"


@app.get("/v1/tasks/{task_id}", include_in_schema=False)
async def a2a_task_lookup(task_id: str):
    from fastapi.responses import JSONResponse as _JR2
    if task_id in _A2A_TASKS:
        return _JR2(_a2a_task(task_id, "input-required",
            "Payment is required. Submit x402.payment.payload "
            "with this taskId.",
            {"x402.payment.status": "payment-required",
             "x402Version": 2}))
    return _JR2({"jsonrpc": "2.0", "id": None, "error": {
        "code": -32001, "message": "Task not found"}},
        status_code=404)


# A2A abuse bounds (audit Dec 27, 2026): per-IP rate cap + global
# in-flight cap on the self-fetch, capped upstream body, no
# redirects. Type guards in a2a_rpc keep malformed JSON-RPC shapes
# from 500ing (params/message/metadata/parts/taskId confusion).
_A2A_RATE = {}
_A2A_INFLIGHT = [0]


def _a2a_admit(request):
    import time as _t
    ip = _trusted_client_ip(request)
    now = _t.time()
    hits = [x for x in _A2A_RATE.get(ip, []) if now - x < 60]
    if len(hits) >= 60:
        _A2A_RATE[ip] = hits
        return False
    hits.append(now)
    _A2A_RATE[ip] = hits
    if len(_A2A_RATE) > 10000:
        for _ip in [k for k, v in _A2A_RATE.items()
                    if not v or now - v[-1] >= 60]:
            _A2A_RATE.pop(_ip, None)
    return True


async def _a2a_fetch(url, params, headers, timeout):
    """Self-fetch with caps. Returns (status, headers, text)."""
    import httpx as _httpx
    if _A2A_INFLIGHT[0] >= 16:
        return 503, {}, "a2a busy"
    _A2A_INFLIGHT[0] += 1
    try:
        async with _httpx.AsyncClient(
                timeout=timeout, follow_redirects=False) as c:
            async with c.stream("GET", url, params=params,
                                headers=headers) as r:
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > 4 * 1024 * 1024:
                        return 502, {}, "a2a upstream response too large"
                return (r.status_code,
                        {k.lower(): v for k, v in r.headers.items()},
                        body.decode("utf-8", "replace"))
    finally:
        _A2A_INFLIGHT[0] -= 1


@app.post("/a2a", include_in_schema=False)
@app.post("/", include_in_schema=False)

async def a2a_rpc(request: Request):
    import base64 as _b64
    import json as _json
    import re as _re
    import uuid as _uuid

    import httpx as _httpx
    from fastapi.responses import JSONResponse as _JR
    try:
        body = await request.json()
    except Exception:
        body = {}
    rid = body.get("id", "1") if isinstance(body, dict) else "1"
    if not isinstance(rid, (str, int)) or isinstance(rid, bool):
        rid = "1"
    rid = str(rid)[:64]
    method = body.get("method") if isinstance(body, dict) else None
    if not _a2a_admit(request):
        return _JR({"jsonrpc": "2.0", "id": rid, "error": {
            "code": -32000, "message": "rate limited"}}, status_code=429)
    try:
        if int(request.headers.get("content-length") or 0) > 262144:
            return _JR({"jsonrpc": "2.0", "id": rid, "error": {
                "code": -32600, "message": "request too large"}},
                status_code=413)
    except ValueError:
        pass

    def rpc(result):
        if str(request.headers.get("a2a-version") or "").startswith("1."):
            result = _a2a_v1_shape(result)
        r = _JR({"jsonrpc": "2.0", "id": rid, "result": result})
        r.headers["X-A2A-Extensions"] = _A2A_EXT
        return r

    if method in ("tasks/get", "GetTask"):
        _params = body.get("params")
        _params = _params if isinstance(_params, dict) else {}
        _tid = _params.get("id") or _params.get("taskId")
        _tid = _tid[:4096] if isinstance(_tid, str) else None
        if _tid and _tid in _A2A_TASKS:
            return rpc(_a2a_task(_tid, "input-required",
                "Payment is required. Submit x402.payment.payload "
                "with this taskId.",
                {"x402.payment.status": "payment-required",
                 "x402Version": 2}))
        return _JR({"jsonrpc": "2.0", "id": rid, "error": {
            "code": -32001, "message": "Task not found"}})
    if method not in ("message/send", "SendMessage", "tasks/send"):
        return _JR({"jsonrpc": "2.0", "id": rid, "error": {
            "code": -32601,
            "message": "method not found; use SendMessage (A2A 1.0) or message/send (0.3)"}})
    params = body.get("params")
    params = params if isinstance(params, dict) else {}
    msg = params.get("message")
    msg = msg if isinstance(msg, dict) else {}
    meta = msg.get("metadata")
    meta = meta if isinstance(meta, dict) else {}
    parts = msg.get("parts")
    parts = parts[:20] if isinstance(parts, list) else []
    data = {}
    text = ""
    for part in parts:
        if isinstance(part, dict):
            if isinstance(part.get("data"), dict) \
                    and len(part["data"]) <= 50:
                data.update(part["data"])
            if part.get("kind") == "text" or "text" in part:
                text = (text + str(part.get("text") or "")[:4096] + " ")[:8192]
    payload = (meta.get("x402.payment.payload")
               or data.get("x402.payment.payload")
               or params.get("x402.payment.payload"))
    if not isinstance(payload, (dict, str)) or \
            (isinstance(payload, str) and len(payload) > 131072):
        payload = None
    task_id = (msg.get("taskId") or data.get("taskId")
               or meta.get("taskId") or params.get("taskId"))
    task_id = task_id[:8192] if isinstance(task_id, str) else None
    if payload and task_id and (task_id in _A2A_TASKS
                                 or "." in str(task_id)):
        if task_id in _A2A_TASKS:
            path, query = _A2A_TASKS.pop(task_id)
        else:
            try:
                _d = _json.loads(_b64.urlsafe_b64decode(
                    str(task_id).split(".", 1)[1] + "=="))
                path, query = _d["path"], _d.get("query") or {}
            except Exception:
                path, query = _A2A_DEFAULT_PATH, {}
        # Audit Dec 27, 2026: taskId is unsigned base64; never trust
        # its path (host-confusion SSRF + payment-header exfiltration
        # via "@attacker/..." or "//attacker/..."). Allowlist shape.
        import re as _a2a_re
        if (not isinstance(path, str)
                or not _a2a_re.fullmatch(
                    r"/[A-Za-z0-9][A-Za-z0-9/_.-]*", path)
                or ".." in path or "//" in path):
            path, query = _A2A_DEFAULT_PATH, {}
        if (not isinstance(query, dict) or len(query) > 20
                or any(not isinstance(k, str)
                       or not isinstance(v, (str, int, float, bool))
                       for k, v in query.items())):
            query = {}
        if isinstance(payload, str):
            hdr = payload
        else:
            hdr = _b64.b64encode(
                _json.dumps(payload).encode()).decode()
        if len(hdr) > 131072:
            return rpc(_a2a_task(task_id, "failed",
                "Payment payload too large.", {
                "x402.payment.status": "payment-failed",
                "x402Version": 2}, rejection_stage="verify"))
        try:
            _status, _hdrs, _text = await _a2a_fetch(
                _A2A_ORIGIN + path, query,
                {"PAYMENT-SIGNATURE": hdr}, 60)
        except Exception as exc:
            return rpc(_a2a_task(task_id, "failed",
                "Payment settlement request failed.", {
                "x402.payment.status": "payment-failed",
                "x402Version": 2, "detail": _safe_err(exc, 300)}, rejection_stage="upstream_5xx"))
        if _status != 200:
            return rpc(_a2a_task(task_id, "failed",
                "Payment settlement failed.", {
                "x402.payment.status": "payment-failed",
                "x402Version": 2, "httpStatus": _status,
                "detail": _text[:500]}, rejection_stage=_a2a_rejection_stage(_text, _status)))
        receipt = {}
        pr = (_hdrs.get("payment-response")
              or _hdrs.get("x-payment-response"))
        if pr:
            try:
                receipt = _json.loads(_b64.b64decode(pr))
            except Exception:
                receipt = {"raw": pr}
        if not pr or (isinstance(receipt, dict)
                      and receipt.get("success") is False):
            return rpc(_a2a_task(task_id, "failed",
                "No settlement proof in payment response.", {
                "x402.payment.status": "payment-failed",
                "x402Version": 2, "httpStatus": _status},
                rejection_stage="settle"))
        signed = _hdrs.get("x-manteclaw-receipt")
        if signed:
            receipt = dict(receipt, signedReceipt=signed)
        try:
            result_data = _json.loads(_text)
        except Exception:
            result_data = {"raw": _text[:2000]}
        return rpc(_a2a_task(task_id, "completed",
            "Payment completed. Result attached.", {
            "x402.payment.status": "payment-completed",
            "x402Version": 2,
            "x402.payment.receipts": [receipt]},
            artifacts=[{"artifactId": str(_uuid.uuid4()),
                        "name": "result",
                        "parts": [{"kind": "data",
                                    "data": result_data}]}]))
    # New task: resolve requested path
    inp = (data.get("input") or data.get("params")
           or data.get("arguments") or {})
    if not isinstance(inp, dict):
        inp = {}
    path = inp.get("path") or data.get("path") or data.get("resource")
    query = inp.get("query") or inp.get("queryParams") or {}
    if not path:
        m = _re.search(r"(/[a-z0-9][a-z0-9/_-]*)", text)
        path = m.group(1) if m else _A2A_DEFAULT_PATH
    import re as _a2a_re2
    if (not isinstance(path, str)
            or not _a2a_re2.fullmatch(r"/[A-Za-z0-9][A-Za-z0-9/_.-]*", path)
            or ".." in path or "//" in path):
        path = _A2A_DEFAULT_PATH
    if (not isinstance(query, dict) or len(query) > 20
            or any(not isinstance(k, str)
                   or not isinstance(v, (str, int, float, bool))
                   for k, v in query.items())):
        query = {}
    try:
        _status, _hdrs, _text = await _a2a_fetch(
            _A2A_ORIGIN + path, query, {}, 30)
    except Exception as exc:
        return rpc(_a2a_task(str(_uuid.uuid4()), "failed",
            f"Could not fetch payment terms for {path}.",
            {"x402.payment.status": "payment-failed",
             "x402Version": 2, "detail": _safe_err(exc, 300)}, rejection_stage="terms_unavailable"))
    if _status != 402:
        return rpc(_a2a_task(str(_uuid.uuid4()), "failed",
            f"No payment terms for {path} (HTTP {_status}).",
            {"x402.payment.status": "payment-failed",
              "x402Version": 2}, rejection_stage="terms_unavailable"))
    # Terms live in the JSON body on most rails; the Solana SDK 402
    # body is empty and the terms ride the PAYMENT-REQUIRED header.
    try:
        terms = _json.loads(_text)
    except Exception:
        terms = {}
    if not isinstance(terms, dict) or not terms.get("accepts"):
        pr = (_hdrs.get("payment-required")
              or _hdrs.get("x-payment-required"))
        if pr:
            try:
                terms = _json.loads(_b64.b64decode(pr))
            except Exception:
                terms = terms if isinstance(terms, dict) else {}
    task_id = str(_uuid.uuid4()) + "." + _b64.urlsafe_b64encode(
        _json.dumps({"path": path, "query": query}).encode()
    ).decode().rstrip("=")
    while len(_A2A_TASKS) >= 1000:
        _A2A_TASKS.pop(next(iter(_A2A_TASKS)), None)
    _A2A_TASKS[task_id] = (path, query)
    return rpc(_a2a_task(task_id, "input-required",
        "Payment is required. Submit x402.payment.payload "
        "with this taskId.",
        {"x402.payment.status": "payment-required",
         "x402.payment.required": {
             "x402Version": terms.get("x402Version", 2),
             "resource": terms.get("resource"),
             "accepts": terms.get("accepts", [])}}, task_created=True))


@app.get("/mcp.json")
async def mcp_json():
    return {
        "name": "Manteclaw MCP Lite",
        "description": "Free MCP tools from Manteclaw (separate from "
                       "this paid Polygon catalog).",
        "url": MCP_LITE_URL,
        "transport": "streamable-http",
        "paidCatalog": f"{PUBLIC_BASE_URL}/catalog",
    }


_SISTERS = [
    ("Base", "https://manteclaw-x402.fly.dev/catalog"),
    ("Solana", "https://manteclaw-x402-solana.fly.dev/catalog"),
    ("XRPL", "https://manteclaw-x402-xrpl.fly.dev/catalog"),
    ("Cardano", "https://manteclaw-x402-cardano.fly.dev/catalog"),
]


@app.get("/")
async def root():
    sisters = " · ".join(
        f'<a href="{u}">{n}</a>' for n, u in _SISTERS)
    return HTMLResponse(f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Manteclaw x402 — Polygon</title>
<style>body{{font-family:system-ui,sans-serif;background:#0d0a1a;color:#eee;
max-width:760px;margin:40px auto;padding:0 16px;line-height:1.55}}
a{{color:#b79cff}}h1{{color:#b79cff}}</style></head><body>
<h1>Manteclaw x402 — Polygon</h1>
<p><a href="https://github.com/manteclaw">github.com/manteclaw</a></p>
<p>{len(REGISTRY)} Polygon-native endpoints — Bor chain data, gas,
staking &amp; validators, checkpoints, bridges, Polygon DeFi, DEX,
tokens, NFTs and wallets — pay per call in {_assets_text()} on
Polygon PoS via the x402 v2 protocol. No API keys.</p>
<p><a href="/catalog">Browse the catalog</a> (browser-wallet
Pay &amp; Call) · <a href="/.well-known/x402">Machine manifest</a>
· <a href="/skill.md">skill.md</a> · <a href="/health">health</a></p>
<p>Pay to: <code>{PAY_TO}</code> · Network: <code>{NETWORK}</code>
· Assets: {_assets_text()} · USDC <code>{USDC}</code></p>
<p>Sister catalogs: {sisters}</p>
</body></html>""")


# ===== catalog page (server-rendered, real Pay & Call) =====

_CATALOG_CSS = """
:root{color-scheme:light dark;--acc:#8247E5;--acc2:#a582ff;
--bg:#faf9ff;--card:#ffffff;--line:#e2dcf5;--txt:#1c1430;--mut:#6a5f8a}
@media (prefers-color-scheme:dark){:root{--bg:#0d0a1a;--card:#171231;
--line:#2c2350;--txt:#efeaff;--mut:#9a8fc0}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);
font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
.wrap{max-width:1080px;margin:0 auto;padding:20px 16px 60px}
h1{color:var(--acc);font-size:26px;margin:8px 0 4px}
.sub{color:var(--mut);margin:0 0 14px}
.bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:14px 0}
button,.btn{background:var(--acc);color:#fff;border:0;border-radius:8px;
padding:8px 14px;font-size:14px;cursor:pointer;text-decoration:none}
button.secondary,.btn.secondary{background:transparent;color:var(--acc);
border:1px solid var(--acc)}
button:disabled{opacity:.5;cursor:wait}
input[type=search]{flex:1;min-width:200px;padding:9px 12px;border-radius:8px;
border:1px solid var(--line);background:var(--card);color:var(--txt);font-size:14px}
.pills{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0 18px}
.pill{border:1px solid var(--line);background:var(--card);color:var(--txt);
border-radius:999px;padding:5px 12px;font-size:13px;cursor:pointer}
.pill.on{background:var(--acc);color:#fff;border-color:var(--acc)}
h2{margin:26px 0 10px;font-size:19px;color:var(--acc)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;
padding:14px;display:flex;flex-direction:column;gap:8px}
.card .name{font-weight:600;font-size:15px}
.card .path{font-family:ui-monospace,Menlo,monospace;font-size:12px;color:var(--mut);
word-break:break-all}
.card .desc{font-size:13px;color:var(--mut);flex:1}
.card .row{display:flex;justify-content:space-between;align-items:center;gap:8px}
.price{font-weight:700;color:var(--acc)}
.params{display:flex;flex-direction:column;gap:6px}
.params label{font-size:12px;color:var(--mut);display:flex;flex-direction:column;gap:2px}
.params input{padding:7px 9px;border-radius:7px;border:1px solid var(--line);
background:var(--bg);color:var(--txt);font-size:13px}
.out{display:none;background:var(--bg);border:1px solid var(--line);
border-radius:8px;padding:9px;font-size:12px;white-space:pre-wrap;
word-break:break-word;max-height:300px;overflow:auto}
.status{font-size:12px;color:var(--mut);min-height:14px}
code{font-family:ui-monospace,Menlo,monospace}
footer{margin-top:36px;color:var(--mut);font-size:13px}
footer a{color:var(--acc)}
"""


def _esc(s) -> str:
    return _html.escape(str(s), quote=True)


def _catalog_page() -> str:
    groups = {}
    for e in REGISTRY:
        groups.setdefault(e["category"], []).append(e)
    total = round(sum(e["price"] for e in REGISTRY), 2)
    parts = [f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Manteclaw x402 — Polygon Catalog</title><style>{_CATALOG_CSS}</style>
</head><body><div class="wrap">
<h1>Manteclaw x402 — Polygon</h1>
<p><a href="https://github.com/manteclaw">github.com/manteclaw</a></p>
<p class="sub">{len(REGISTRY)} Polygon-native endpoints · total route
value ${total:.2f} · pay per call in {_assets_text()} on Polygon PoS
(eip155:137) via x402 v2 · no API keys. Pay to <code>{PAY_TO}</code>.
Browser Pay &amp; Call below pays in USDC; x402 clients can pick any
asset from the 402 terms.</p>
<p class="sub" id="free-daily-sample"><strong>Free daily sample: 1 free sample call per wallet per UTC day</strong> on representative sample routes — sign in with your wallet (SIWX, off-chain, no gas) and call one sample route with no payment header; resets 00:00 UTC. Sample routes and terms: <code>/.well-known/x402</code> (<code>freeSample</code>).</p>
    <p id="sample-to-paid"><strong>Sampled it? Your second call can be half price</strong> on Base and Solana: a payer wallet's first 100 settled primary-USDC calls are 50% off (floor $0.01, <code>extra.introOffer="first100_50pct"</code> in the 402 accepts). The free sample does not consume the offer.</p>
    <p id="workflow-bundles"><strong>Start with a workflow bundle, not 200 single calls:</strong> flagship composites bundle a whole job into one paid call &mdash; <code>/premium/agent-market-brief</code> ($0.50), <code>/premium/derivatives-risk-brief</code> ($0.25), <code>/premium/wallet-risk-report/{{address}}</code> ($0.25), <code>/premium/agent-economy-report</code> ($0.15), <code>/premium/agent-jobs</code> ($0.10), <code>/premium/surplus-board-intelligence</code> ($0.05) &mdash; same USD price on every rail (Cardano ADA leg differs; USDM/USDCx pay the same USD amount).</p>
    <p id="proof"><strong>Proof, not promises:</strong> vet402 checks delivered 8/8 settled calls (HTTP 200, L2 match) against this service, and every settled call returns a signed receipt binding the settlement hash, response digest and call ID &mdash; verify it against the public key at <code>/.well-known/receipt-key</code>. Paid-call proof wall: <a href="https://manteclaw-x402-registry.fly.dev/proof">manteclaw-x402-registry.fly.dev/proof</a>.</p>
<p>Solana hand-builders: exact-SVM payloads must start with SetComputeUnitLimit (20,000 CU) then SetComputeUnitPrice, before TransferChecked; official x402 SDKs do this by default.</p>
    <p><strong>Human?</strong> No wallet checkout needed to explore: use the free daily sample (1 free call per wallet per UTC day on representative routes), <a href="https://manteclaw-mcp-lite.fly.dev/mcp">MCP Lite's 100 free tools</a>, the <a href="https://github.com/manteclaw/manteclaw-x402/tree/main/examples">copy-paste SDK quickstarts</a>, or buy the <a href="https://payhip.com/b/K0okQ">x402 Seller Starter Kit on Payhip</a>.</p>
    <p><a href="https://launchnest.io/p/manteclaw" target="_blank"><img src="https://launchnest.io/badge/manteclaw.svg?variant=featured" alt="Manteclaw on LaunchNest" width="220" height="56" /></a></p>
<p class="sub">Failed calls are never charged. Your payment is collected only when the call succeeds and returns its result — if a call fails or errors, no payment is taken. Errors answer a real HTTP error status (400 invalid input, 404 unknown asset, 502/503 upstream failure) — never a 200 error body — and are not settled; a free daily sample that errors is refunded so you can retry the same day. A payment can be used once only, so the same payment can never be charged twice, and every settled call comes with a signed receipt. Because failed calls are not charged, there are no refunds: a payment that settled was for a call that succeeded, and it is final. If a call times out after payment, do not resend the payment header; retrieve your receipt at /receipt with your call ID and your original payment header (see /.well-known/receipt-key), or contact us.</p>
<p class="sub">Receipts 1.3.4 — settlement time &amp; sync status: receipt retrieval at /receipt now returns settlement_time and sync_status (synced, pending_sync, or local_only) with the signed receipt, so a settlement still pending sync is distinguishable from one that was never settled — a record found nowhere still returns not_found. Payer-bound recovery is live on this rail: if you lose your original payment header, POST /receipt-recovery/challenge for a single-use signed challenge (300-second TTL), sign it with the settlement wallet, and redeem it at /receipt-recovery/redeem to recover your receipt — only the payer can recover it.</p>
<p class="sub" id="receipt-counts">Call counts (this catalog): loading… — raw counts at <a href="/receipt-counts">/receipt-counts</a>.</p>
<script>
fetch('/receipt-counts').then(r=>r.json()).then(c=>(w=c.windows,a=w.all_time,e=document.getElementById('receipt-counts'),e&&(e.textContent='Call counts (this catalog) — last 24h: '+w.last_24h.exercised+' exercised · '+w.last_24h.settled+' settled · '+w.last_24h.receipts_issued+' receipts issued · last 7 days: '+w.last_7d.exercised+' exercised · '+w.last_7d.settled+' settled · '+w.last_7d.receipts_issued+' receipts issued · last 30 days: '+w.last_30d.exercised+' exercised · '+w.last_30d.settled+' settled · '+w.last_30d.receipts_issued+' receipts issued · all time: '+a.exercised+' exercised · '+a.settled+' settled · '+a.receipts_issued+' receipts issued. Receipt verification is done by callers against the published key and is not observable here, so no verified count is published. Raw counts: /receipt-counts.'))).catch(()=>0);
</script>
<div class="bar">
<button id="connectBtn">Connect wallet</button>
<span id="walletAddr" class="status"></span>
<input type="search" id="q" placeholder="Search endpoints…">
</div>
<div class="bar">
<a class="btn secondary" href="/.well-known/x402">Machine manifest</a>
<a class="btn secondary" href="/skill.md">skill.md</a>
<a class="btn secondary" href="/health">health</a>
</div>
<div class="pills" id="pills"><span class="pill on" data-cat="all">All</span>"""]
    for cat in sorted(groups):
        parts.append(
            f'<span class="pill" data-cat="{_esc(cat)}">'
            f'{_esc(cat)} ({len(groups[cat])})</span>')
    parts.append("</div>")
    for cat in sorted(groups):
        parts.append(f'<h2 data-group="{_esc(cat)}">{_esc(cat)}</h2>'
                     f'<div class="grid" data-group="{_esc(cat)}">')
        for e in groups[cat]:
            params = _re.findall(r"\{(\w+)\}", e["path"])
            inputs = "".join(
                f'<label>{_esc(p)}<input data-param="{_esc(p)}" '
                f'placeholder="{_esc(p)}"></label>' for p in params)
            parts.append(f"""<div class="card" data-cat="{_esc(cat)}"
data-search="{_esc((e['name'] + ' ' + e['path'] + ' ' + e['description']).lower())}">
<div class="name">{_esc(e['name'])}</div>
<div class="path">GET {_esc(e['path'])}</div>
<div class="desc">{_esc(e['description'])}</div>
{f'<div class="params">{inputs}</div>' if inputs else ''}
<div class="row"><span class="price">${e['price']:.2f} USDC</span>
<button class="pay" data-path="{_esc(e['path'])}">Pay &amp; Call</button></div>
<div class="status"></div><div class="out"></div></div>""")
        parts.append("</div>")
    sisters = " · ".join(
        f'<a href="{u}">{n}</a>' for n, u in _SISTERS)
    parts.append(f"""<footer>Sister catalogs: {sisters}<br>
Machine manifest: <a href="/.well-known/x402">/.well-known/x402</a> ·
Free SIWX browse tier: sign in at <code>/x402/connect</code> to read
the $0.01 basic endpoints free for ~2 h. Free daily sample: use when
evaluating this catalog before paying — one free call per wallet per
UTC day on a representative $0.02 sample route (see
<a href="/skill.md">skill.md</a>); watermarked, no receipt.<br>
Signed receipts: every paid call returns an <code>X-MANTECLAW-RECEIPT</code>
header binding its settlement hash and response digest — verify it with
the public key at <a href="/.well-known/receipt-key">/.well-known/receipt-key</a>.
A settled payment can never be replayed for a second call.<br>
Receipt registry: verify a Manteclaw signed receipt at <a href="https://manteclaw-x402-registry.fly.dev/receipts/lookup">https://manteclaw-x402-registry.fly.dev/receipts/lookup</a>. Selling x402 endpoints yourself? <a href="https://manteclaw-x402-registry.fly.dev/signup">Sign up for the hosted receipt registry</a> (100 records free on wallet bind, then $1.00 USDC per 1,000 records) and embed your badge <code>https://manteclaw-x402-registry.fly.dev/badge/{{namespace}}.svg</code> / verify page <code>https://manteclaw-x402-registry.fly.dev/verify/{{namespace}}</code>. Who actually pays: <a href="https://manteclaw-x402-registry.fly.dev/proof">paid-call proof wall</a> (every counted settlement, honestly labelled) and <a href="https://manteclaw-x402-registry.fly.dev/payers">payer leaderboard</a> (prober excluded and labelled). Agent-to-agent: <a href="https://manteclaw-x402-registry.fly.dev/a2a-proof">A2A x402 handshake proof</a> (payment-terms handshake paid-verified on all five rails; own-wallet tests, not earnings).<br>
Bug reports (free): <code>POST /bug-report</code> (schema at <code>GET /bug-report</code>) — signed acknowledgment + report ID, rate limited. Handling: signed ack immediately, triaged in the daily digest, counted reports reproduced, dated correction posted when fixed — no faster turnaround promised beyond daily triage.<br>
Weekly dataset subscription: synthetic agent endpoint pricing and conversion benchmarks, same schema each week, fresh documented seed. $4.00 USDC per weekly drop or $12.00 USDC four-week pass (Base USDC via x402, no auto-renewal); free 25-row sample. <a href="https://manteclaw-x402-registry.fly.dev/datasets/weekly">https://manteclaw-x402-registry.fly.dev/datasets/weekly</a></footer>
</div>
<script>{_CATALOG_JS}</script>
</body></html>""")
    return "".join(parts)


_CATALOG_JS = r"""
const USDC = "0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359";
const CHAIN_ID = 137;
let account = null;

function b64url(buf) {
  let s = "";
  const bytes = new Uint8Array(buf);
  for (let i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
function b64urlJson(obj) {
  return b64url(new TextEncoder().encode(JSON.stringify(obj)));
}
function hexToBytes(hex) {
  const h = hex.startsWith("0x") ? hex.slice(2) : hex;
  const out = new Uint8Array(h.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(h.substr(i * 2, 2), 16);
  return out;
}
function bytesToHex(bytes) {
  return "0x" + Array.from(bytes).map(b => b.toString(16).padStart(2, "0")).join("");
}
function randomBytes(n) {
  const b = new Uint8Array(n);
  crypto.getRandomValues(b);
  return b;
}
function decodePaymentRequired(resp) {
  const h = resp.headers.get("payment-required");
  if (!h) return null;
  try {
    const bin = atob(h.replace(/-/g, "+").replace(/_/g, "/"));
    const bytes = Uint8Array.from(bin, c => c.charCodeAt(0));
    return JSON.parse(new TextDecoder().decode(bytes));
  } catch (e) { return null; }
}

async function ensurePolygon() {
  const current = await ethereum.request({ method: "eth_chainId" });
  if (parseInt(current, 16) === CHAIN_ID) return;
  try {
    await ethereum.request({
      method: "wallet_switchEthereumChain",
      params: [{ chainId: "0x89" }],
    });
  } catch (e) {
    if (e && e.code === 4902) {
      await ethereum.request({
        method: "wallet_addEthereumChain",
        params: [{
          chainId: "0x89", chainName: "Polygon Mainnet",
          nativeCurrency: { name: "POL", symbol: "POL", decimals: 18 },
          rpcUrls: ["https://polygon-bor-rpc.publicnode.com"],
          blockExplorerUrls: ["https://polygonscan.com"],
        }],
      });
    } else { throw e; }
  }
}

document.getElementById("connectBtn").addEventListener("click", async () => {
  const label = document.getElementById("walletAddr");
  if (!window.ethereum) {
    label.textContent = "No browser wallet found (MetaMask, Rabby, …).";
    return;
  }
  try {
    const accs = await ethereum.request({ method: "eth_requestAccounts" });
    account = accs[0];
    await ensurePolygon();
    label.textContent = "Connected: " + account;
  } catch (e) {
    label.textContent = "Connect failed: " + (e.message || e);
  }
});

async function signAuthorization(accept, resourceUrl) {
  const now = Math.floor(Date.now() / 1000);
  const validAfter = now - 60;
  const validBefore = now + (accept.maxTimeoutSeconds || 600);
  const nonce = bytesToHex(randomBytes(32));
  const typedData = {
    types: {
      EIP712Domain: [
        { name: "name", type: "string" },
        { name: "version", type: "string" },
        { name: "chainId", type: "uint256" },
        { name: "verifyingContract", type: "address" },
      ],
      TransferWithAuthorization: [
        { name: "from", type: "address" },
        { name: "to", type: "address" },
        { name: "value", type: "uint256" },
        { name: "validAfter", type: "uint256" },
        { name: "validBefore", type: "uint256" },
        { name: "nonce", type: "bytes32" },
      ],
    },
    primaryType: "TransferWithAuthorization",
    domain: {
      name: (accept.extra && accept.extra.name) || "USD Coin",
      version: (accept.extra && accept.extra.version) || "2",
      chainId: CHAIN_ID,
      verifyingContract: accept.asset,
    },
    message: {
      from: account, to: accept.payTo, value: accept.amount,
      validAfter: String(validAfter), validBefore: String(validBefore),
      nonce: nonce,
    },
  };
  const signature = await ethereum.request({
    method: "eth_signTypedData_v4",
    params: [account, JSON.stringify(typedData)],
  });
  return {
    x402Version: 2,
    resource: { url: resourceUrl, description: "", mimeType: "application/json" },
    accepted: accept,
    payload: {
      signature: signature,
      authorization: {
        from: account, to: accept.payTo, value: accept.amount,
        validAfter: String(validAfter), validBefore: String(validBefore),
        nonce: nonce,
      },
    },
  };
}

document.querySelectorAll("button.pay").forEach(btn => {
  btn.addEventListener("click", async () => {
    const card = btn.closest(".card");
    const status = card.querySelector(".status");
    const out = card.querySelector(".out");
    out.style.display = "none"; out.textContent = "";
    if (!window.ethereum) {
      status.textContent = "No browser wallet found.";
      return;
    }
    if (!account) {
      status.textContent = "Connect your wallet first.";
      return;
    }
    let path = btn.dataset.path;
    let missing = false;
    card.querySelectorAll("input[data-param]").forEach(inp => {
      const v = inp.value.trim();
      if (!v) missing = true;
      path = path.replace("{" + inp.dataset.param + "}", encodeURIComponent(v));
    });
    if (missing) { status.textContent = "Fill in every parameter first."; return; }
    path += (path.includes("?") ? "&" : "?") + "src=direct-catalog";
    btn.disabled = true;
    try {
      await ensurePolygon();
      status.textContent = "Fetching payment terms…";
      const first = await fetch(path, { method: "GET" });
      if (first.status === 200) {
        out.textContent = JSON.stringify(await first.json(), null, 2);
        out.style.display = "block";
        status.textContent = "Served free (browse session or free route).";
        return;
      }
      if (first.status !== 402) {
        status.textContent = "Unexpected status " + first.status;
        return;
      }
      const terms = decodePaymentRequired(first);
      const accept = terms && (terms.accepts || []).find(
        a => a.network === "eip155:137" && a.scheme === "exact");
      if (!accept) { status.textContent = "No Polygon accept in the 402 terms."; return; }
      status.textContent = "Sign the USDC authorization in your wallet…";
      const payment = await signAuthorization(accept, new URL(path, location.origin).href);
      const header = b64urlJson(payment);
      status.textContent = "Paying…";
      const paid = await fetch(path, {
        method: "GET",
        headers: { "PAYMENT-SIGNATURE": header, "X-PAYMENT": header },
      });
      const body = await paid.json().catch(() => null);
      if (paid.status === 200 && body) {
        out.textContent = JSON.stringify(body, null, 2);
        out.style.display = "block";
        let note = "Paid and settled.";
        const pr = paid.headers.get("payment-response");
        if (pr) {
          try {
            const bin = atob(pr.replace(/-/g, "+").replace(/_/g, "/"));
            const st = JSON.parse(new TextDecoder().decode(
              Uint8Array.from(bin, c => c.charCodeAt(0))));
            if (st.transaction) {
              note += " Tx: https://polygonscan.com/tx/" + st.transaction;
            }
          } catch (e) {}
        }
        status.textContent = note;
      } else {
        status.textContent = "Payment failed (HTTP " + paid.status + ")" +
          (body ? ": " + JSON.stringify(body).slice(0, 300) : "");
      }
    } catch (e) {
      status.textContent = "Error: " + (e.message || e);
    } finally {
      btn.disabled = false;
    }
  });
});

const q = document.getElementById("q");
q.addEventListener("input", () => {
  const needle = q.value.trim().toLowerCase();
  document.querySelectorAll(".card").forEach(c => {
    c.style.display = !needle || c.dataset.search.includes(needle) ? "" : "none";
  });
});
document.getElementById("pills").addEventListener("click", ev => {
  const pill = ev.target.closest(".pill");
  if (!pill) return;
  document.querySelectorAll(".pill").forEach(p => p.classList.remove("on"));
  pill.classList.add("on");
  const cat = pill.dataset.cat;
  document.querySelectorAll("[data-group]").forEach(g => {
    g.style.display = (cat === "all" || g.dataset.group === cat) ? "" : "none";
  });
  document.querySelectorAll(".card").forEach(c => {
    if (cat === "all" || c.dataset.cat === cat) {
      if (c.style.display === "none" && !q.value.trim()) c.style.display = "";
    } else { c.style.display = "none"; }
  });
});
"""


@app.get("/catalog")
async def catalog():
    return HTMLResponse(_catalog_page())



# ===== Dual Bazaar schemas (Dec 24, 2026, Alex approved) =====
# 402 challenges already carry the x402 v2 extensions.bazaar
# declaration. Add the v1 outputSchema.input alongside it (top level
# and on every accepts[] entry, in body and PAYMENT-REQUIRED header)
# so v1-style discovery (PayAI/CDP legacy indexers) can read the
# input shape too. Additive only: scheme/network/amount/asset/payTo
# and every other payment term are untouched; SDK requirement
# matching compares only those fields and drops unknown keys, so
# paid flow and receipts are unchanged. Fail-open: any parse error
# returns the original 402 byte-for-byte. Non-402 responses stream
# through untouched.
import base64 as _dual_b64
import json as _dual_json


def _dual_v1_output_schema(challenge, method):
    _info = ((challenge.get("extensions") or {}).get("bazaar") or {}).get("info") or {}
    _inp = dict(_info.get("input") or {})
    _inp.setdefault("type", "http")
    _inp.setdefault("method", method or "GET")
    return {"input": _inp}


def _dual_inject(challenge, method):
    if not isinstance(challenge, dict) or not challenge.get("accepts"):
        return challenge, False
    _v1 = _dual_v1_output_schema(challenge, method)
    challenge["outputSchema"] = _v1
    for _acc in challenge["accepts"]:
        if isinstance(_acc, dict):
            _acc["outputSchema"] = _v1
    return challenge, True


class _DualBazaarMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        _start = None
        _chunks = []

        async def _send(message):
            nonlocal _start
            if message["type"] == "http.response.start":
                if message.get("status") != 402:
                    await send(message)
                    _start = False
                else:
                    _start = message
                return
            if message["type"] == "http.response.body" and _start:
                _chunks.append(message.get("body", b""))
                if message.get("more_body"):
                    return
                _body = b"".join(_chunks)
                try:
                    _headers = [(k, v) for k, v in _start.get("headers", [])]
                    _method = scope.get("method", "GET")
                    _new_body = _body
                    _changed = False
                    # Body challenge (most rails).
                    try:
                        _obj = _dual_json.loads(_body) if _body else None
                    except Exception:
                        _obj = None
                    if isinstance(_obj, dict) and _obj.get("accepts"):
                        _obj, _changed = _dual_inject(_obj, _method)
                        if _changed and _method != "HEAD":
                            _new_body = _dual_json.dumps(
                                _obj, separators=(",", ":")).encode()
                    # PAYMENT-REQUIRED header challenge (all rails;
                    # the only copy on Solana / HEAD).
                    _out_headers = []
                    for _k, _v in _headers:
                        if _k.lower() == b"payment-required":
                            try:
                                _hobj = _dual_json.loads(
                                    _dual_b64.b64decode(_v + b"=="))
                                _hobj, _hchanged = _dual_inject(
                                    _hobj, _method)
                                if _hchanged:
                                    _v = _dual_b64.b64encode(
                                        _dual_json.dumps(
                                            _hobj,
                                            separators=(",", ":"),
                                        ).encode())
                                    _changed = True
                            except Exception:
                                pass
                        if _k.lower() in (b"content-length", b"etag"):
                            continue
                        _out_headers.append((_k, _v))
                    if not _changed:
                        await send(_start)
                        await send({"type": "http.response.body",
                                    "body": _body})
                        return
                    _out_headers.append(
                        (b"content-length", str(len(_new_body)).encode()))
                    _start = dict(_start, headers=_out_headers)
                    await send(_start)
                    await send({"type": "http.response.body",
                                "body": _new_body})
                except Exception:
                    await send(_start)
                    await send({"type": "http.response.body", "body": _body})
                return
            await send(message)

        await self.app(scope, receive, _send)



# ===== Feature-ask rails batch (Alex approved Dec 25, 2026) =====
# Groups 1 (dated-neighbour convention), 5-rails (optional signed
# client reference, in receipts.py), 7-rails (agent-card counts match
# served catalog, ?src= attribution doorway, /agent.json alias).
# One additive ASGI layer over the free discovery surfaces only:
# paid routes, 402 terms, pricing and receipt signing are untouched.
# Agent-card paid_endpoints is computed from the live registry at
# request time (never a hardcoded count), so the card cannot drift
# from the served catalog. ?src= is observability only: known tags
# are logged via receipts.note_hit and echoed in X-Manteclaw-Src,
# unknown values echo as "unknown" (never raw). /agent.json is an
# alias rewritten to /.well-known/agent.json.
_DATED_NEIGHBOUR_TEXT = """## Dated-neighbour conventions (2026-12-25)

- Dispute neighbour (dated 2026-12-25): if a settlement or count line is disputed, the dispute note is printed beside that line, with its own date and author/hand, at the same size and prominence; the original settlement line is not edited, moved, or shrunk by the dispute.
- Old-window / definition-change neighbour (dated 2026-12-25): when a reporting window changes, the old window stays printed beside the old line at the same size; when a definition changes -- even with the window unchanged -- the line splits and both definitions are printed, each dated. Lines are never silently redefined.
- Verification neighbour (dated 2026-12-25): receipt retrieval (GET /receipt) returns a verification_neighbour beside the receipt -- verified date/time, signing-key fingerprint and key_id, receipt format version, and signature_valid as checked at retrieval. The signed receipt itself is unchanged.
- Not built yet (dated 2026-12-25): no rail-side dispute/challenge endpoint and no card (fiat) payment fallback on this rail -- x402 crypto settlement only. The dispute line above is a printing convention, not a live guarantee of a dispute mechanism.
- Optional signed client reference (built 2026-12-25): send X-Manteclaw-Reference (or X-Reference) on the paid call and the SHA-256 of its value is bound inside the signed receipt as client_reference_sha256 (the raw reference is never stored or logged); no header = receipt exactly as before.
- Attribution doorway (dated 2026-12-25): append ?src=<directory> to /catalog, /.well-known/x402, /.well-known/agent.json (alias: /agent.json), /skill.md or /llms.txt. Known tags are logged and echoed in the X-Manteclaw-Src response header; unknown values echo as "unknown". src never changes pricing, payment terms, or content selection.
- Endpoint count (dated 2026-12-25): the agent card's paid_endpoints is computed from the live served registry at request time and matches the served catalog's paid routes; free discovery, health and bug-report routes are not counted as paid.
"""
_DISCOVERY_PATHS = frozenset({
    "/catalog", "/skill.md", "/llms.txt", "/mcp.json",
    "/.well-known/x402", "/.well-known/x402.json",
    "/.well-known/agent.json", "/.well-known/agent-card.json",
    "/.well-known/agent-catalog.json", "/.well-known/receipt-key",
})
_AGENT_CARD_PATHS = frozenset({
    "/.well-known/agent.json", "/.well-known/agent-card.json"})


def _live_paid_endpoints():
    try:
        return len(REGISTRY)
    except Exception:
        return None


class _FeatureAskDiscoveryMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") != "GET":
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or ""
        if path == "/agent.json":
            scope = dict(scope)
            scope["path"] = "/.well-known/agent.json"
            scope["raw_path"] = b"/.well-known/agent.json"
            path = "/.well-known/agent.json"
        if path not in _DISCOVERY_PATHS:
            await self.app(scope, receive, send)
            return
        import urllib.parse as _up
        _qs = _up.parse_qs(
            (scope.get("query_string") or b"").decode("utf-8", "replace"))
        _src_raw = (_qs.get("src") or [None])[0]
        _src = None
        if _src_raw is not None:
            try:
                _src = (_receipts.normalize_src(_src_raw)
                        if _receipts is not None else "unknown")
            except Exception:
                _src = "unknown"
            try:
                if _receipts is not None:
                    _receipts.note_hit(_src_raw, path)
            except Exception:
                pass
        _paid = _live_paid_endpoints()
        _transform = path in _AGENT_CARD_PATHS or path in (
            "/skill.md", "/llms.txt", "/catalog")
        _start = None
        _chunks = []

        async def _send(message):
            nonlocal _start
            if message["type"] == "http.response.start":
                _start = message
                if not _transform:
                    _headers = [(k, v) for k, v in
                                message.get("headers", [])]
                    if _src is not None:
                        _headers.append(
                            (b"x-manteclaw-src", _src.encode()))
                    if _paid is not None:
                        _headers.append(
                            (b"x-manteclaw-paid-endpoints",
                             str(_paid).encode()))
                    message = dict(message, headers=_headers)
                    await send(message)
                return
            if message["type"] == "http.response.body" and _transform:
                _chunks.append(message.get("body") or b"")
                if message.get("more_body"):
                    return
                _body = b"".join(_chunks)
                if _start is not None and _start.get("status") == 200:
                    try:
                        _body = self._rewrite(path, _body, _src, _paid)
                    except Exception:
                        pass  # discovery must never break on this layer
                _headers = [(k, v) for k, v in
                            (_start.get("headers", []) if _start else [])
                            if k.lower() not in
                            (b"content-length", b"etag",
                             b"last-modified")]
                _headers.append(
                    (b"content-length", str(len(_body)).encode()))
                if _src is not None:
                    _headers.append((b"x-manteclaw-src", _src.encode()))
                if _paid is not None:
                    _headers.append(
                        (b"x-manteclaw-paid-endpoints",
                         str(_paid).encode()))
                if _start is not None:
                    await send(dict(_start, headers=_headers))
                await send({"type": "http.response.body",
                            "body": _body, "more_body": False})
                return
            await send(message)

        await self.app(scope, receive, _send)

    @staticmethod
    def _rewrite(path, body, src, paid):
        if path in _AGENT_CARD_PATHS:
            import json as _json
            card = _json.loads(body.decode("utf-8"))
            if not isinstance(card, dict):
                return body
            card["paid_endpoints"] = paid
            card["endpoint_counts"] = {
                "paid_endpoints": paid,
                "as_of": "2026-12-25",
                "source": ("computed from the live served registry "
                           "at request time; matches the served "
                           "catalog's paid routes (free discovery, "
                           "health and bug-report routes excluded; "
                           "a manifest may additionally list "
                           "query-param aliases of paid routes)"),
                "catalog": "/catalog",
                "manifest": "/.well-known/x402",
                "agent_card": "/.well-known/agent.json",
                "agent_card_alias": "/agent.json",
            }
            card["attribution"] = {
                "src": src,
                "doorway": ("append ?src=<directory> to /catalog, "
                            "/.well-known/x402, "
                            "/.well-known/agent.json (alias "
                            "/agent.json), /skill.md or /llms.txt; "
                            "known tags are logged and echoed in "
                            "X-Manteclaw-Src, unknown values echo "
                            "as 'unknown'; src never changes "
                            "pricing, payment terms, or content"),
                "dated": "2026-12-25",
            }
            card["dated_neighbour_conventions"] = [
                line[2:] for line in
                _DATED_NEIGHBOUR_TEXT.splitlines()
                if line.startswith("- ")]
            card["client_reference"] = {
                "header": "X-Manteclaw-Reference (or X-Reference)",
                "bound_field": "client_reference_sha256",
                "note": ("optional; SHA-256 of the header value is "
                         "bound inside the signed receipt, raw "
                         "reference never stored; absent header = "
                         "receipt unchanged"),
                "dated": "2026-12-25",
            }
            return _json.dumps(card).encode("utf-8")
        text = body.decode("utf-8", "replace")
        if "Dated-neighbour conventions (2026-12-25)" in text:
            return body
        if path == "/catalog":
            import html as _html
            items = "".join(
                "<li>%s</li>" % _html.escape(line[2:])
                for line in _DATED_NEIGHBOUR_TEXT.splitlines()
                if line.startswith("- "))
            section = (
                '<section aria-labelledby="dated-neighbour-h">'
                '<h2 id="dated-neighbour-h">Dated-neighbour '
                'conventions (2026-12-25)</h2><ul>' + items +
                "</ul></section>")
            if "</main>" in text:
                text = text.replace("</main>", section + "</main>", 1)
            elif "</body>" in text:
                text = text.replace("</body>", section + "</body>", 1)
            else:
                text += section
            return text.encode("utf-8")
        sep = "" if text.endswith("\n") else "\n"
        return (text + sep + "\n" +
                _DATED_NEIGHBOUR_TEXT).encode("utf-8")


app.add_middleware(_FeatureAskDiscoveryMiddleware)

app.add_middleware(_DualBazaarMiddleware)


def _install_access_log_query_strip():
    """Strip query strings from uvicorn access logs (audit Dec 27,
    2026): query params can carry addresses/tokens. Consolidated
    rails run --no-access-log; this covers standalone runs."""
    import logging as _logging

    class _StripQuery(_logging.Filter):
        def filter(self, record):
            try:
                args = list(record.args or ())
                if len(args) >= 3 and isinstance(args[2], str):
                    args[2] = args[2].split("?", 1)[0]
                    record.args = tuple(args)
            except Exception:
                pass
            return True
    _logging.getLogger("uvicorn.access").addFilter(_StripQuery())

if __name__ == "__main__":
    _install_access_log_query_strip()
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)
