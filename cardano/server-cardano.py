"""
Manteclaw x402 service — Cardano settlement variant (app entrypoint).

ADA-native catalog (228 paid endpoints; ADA leg 1.2 ADA floor (stable tiers to $0.15), then 2 / 4 ADA,
min-UTxO-floored, USDM/USDCx at $0.01 / $0.02 / $0.05 / $0.10 / $0.15 / $0.25 / $0.50)
settled in ADA, USDM and USDCx on Cardano mainnet via the Cardano
Foundation's hosted x402 facilitator and the official x402 Python SDK.
Shared config, helpers and the endpoint registry live in
cardano_lib.py; the catalog lives in catalog_a.py / catalog_b.py /
catalog_c.py / catalog_d.py (imported below so their @endpoint
registrations run). catalog_d.py carries the Dec 21, 2026 Base
replication (receipt verification, agent job board, Surplus board
intelligence, prediction/perps — 14 endpoints at the 1.2 ADA floor).
See RESEARCH.md, CATALOG.md, MAINNET.md.
"""
import asyncio
import html as _html
import os

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel

from cardano_lib import (REGISTRY, endpoint, http_client, _get_json,
                         _capped_json_request, _safe_url, _safe_err,
                         _trusted_client_ip,
                         _koios_post,
                         NETWORK, IS_MAINNET, FACILITATOR_URL, INCLUDE_USDM,
                         INCLUDE_USDCX,
                         PUBLIC_BASE_URL, PAY_TO, USDM_ASSET, USDCX_ASSET,
                         fetch_ada_price_sync, refresh_ada_price,
                         lovelace_for_ada, usdm_for_ada, usdcx_for_ada,
                         ada_amount_for_tier, usd_for_tier,
                         ada_price_usd_sync,
                         tier_of)

# Asset phrasing for the display/discovery surfaces (module docstring
# aside): skill.md, the agent card, the MCP descriptor, the manifest
# description and the catalog page. Built from the same kill-switches
# as the payment accepts, so the text can never advertise an asset
# the routes do not accept.
_ASSET_NAMES = (["ADA"] + (["USDM"] if INCLUDE_USDM else [])
                + (["USDCx"] if INCLUDE_USDCX else []))
_ASSETS_OR = " or ".join(_ASSET_NAMES) if len(_ASSET_NAMES) < 3 \
    else ", ".join(_ASSET_NAMES[:-1]) + " or " + _ASSET_NAMES[-1]
_ASSETS_SLASH = "/".join(_ASSET_NAMES)
_ASSETS_TAGS = [n.lower() for n in _ASSET_NAMES]

# Fetch a live ADA/USD rate at boot for health/status display. ADA
# and USDM/USDCx amounts are fixed in the tier tables (cardano_lib)
# and never depend on this.
fetch_ada_price_sync()

app = FastAPI(title="Manteclaw x402 — Cardano", version="1.0.0", docs_url=None, redoc_url=None)


def _install_access_log_query_strip():
    """Strip query strings from uvicorn access logs (audit Dec 27)."""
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


_install_access_log_query_strip()


# ===== x-payment-info (AgentCash discovery, Dec 26, 2026) =====
# AgentCash-style parsers drop priced operations unless x-payment-info
# carries currency "USD" (not "USDC"), a plain-decimal amount, and
# protocols as objects [{"x402": {}}] (not ["x402"]). Stamp it from
# REGISTRY at schema-build time; free ops get no block. Document-only.
def _x_payment_amount(_e):
    return format(usd_for_tier(_e["ada"]), ".2f")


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

@endpoint('/status', 'Service Status',
          'Status of this Cardano x402 service: network, payTo, endpoint count, live ADA price. Use when checking whether this service is online and which network and payment settings it reports before routing calls to it.',
          1.2)
async def service_status():
    return {"status": "online", "service": "manteclaw-x402-cardano",
            "network": NETWORK, "pay_to": PAY_TO,
            "endpoints": len(REGISTRY), "paid_endpoints": len(REGISTRY),
            "assets": ["ADA"] + (["USDM"] if INCLUDE_USDM else []) + (["USDCx"] if INCLUDE_USDCX else []),
            "facilitator": FACILITATOR_URL,
            "ada_usd": ada_price_usd_sync()}


@endpoint('/tools', 'Endpoint List',
          'Full list of paid endpoints on this service with prices in '
          'every accepted asset (' + ", ".join(_ASSET_NAMES) + ') Use when discovering the paid endpoints and prices available from this service before selecting a call.',
          1.2)
async def tools_list():
    rate = ada_price_usd_sync()
    return {"tools": [{"name": e["name"], "endpoint": e["path"],
                       "price_ada": ada_amount_for_tier(e["ada"]),
                       "price_lovelace": lovelace_for_ada(e["ada"]),
                       "price_usdm": usdm_for_ada(e["ada"]) if INCLUDE_USDM else None,
                       "price_usdcx": usdcx_for_ada(e["ada"]) if INCLUDE_USDCX else None,
                       "price_usd_approx": round(ada_amount_for_tier(e["ada"]) * rate, 4),
                       "price_usd_tier": usd_for_tier(e["ada"])}
                      for e in REGISTRY],
            "network": NETWORK, "pay_to": PAY_TO,
            "ada_usd": rate}


# ===== generated catalog (227 total endpoints) =====

import catalog_a  # noqa: E402,F401
import catalog_b  # noqa: E402,F401
import catalog_c  # noqa: E402,F401
import catalog_d  # noqa: E402,F401

# ===== routes =====
# Static routes first, parameterized routes after (catalog_d.py
# introduced this rail's first path parameters): FastAPI matches in
# registration order and the x402 middleware returns the FIRST
# matching route config, so e.g. /perps/majors must be checked
# before /perps/{coin}. REGISTRY order itself (catalog/manifest
# listing order) is unchanged.
ORDERED = sorted(REGISTRY, key=lambda e: ("{" in e["path"],))


def _middleware_pattern(path: str) -> str:
    """FastAPI '{param}' -> x402 ':param' (single-segment match)."""
    import re as _re
    return _re.sub(r"\{(\w+)\}", r":\1", path)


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


for _e in ORDERED:
    app.get(_e["path"])(_wrap_handler(_e["handler"]))


# ===== discovery output schemas (Phase A) =====
# output_schemas.json is generated by gen_output_schemas.py from REAL
# handler responses (see that file). It feeds both the manifest's
# per-resource outputSchema/example fields below and the Bazaar
# discovery extension attached to each route's 402, so an evaluating
# agent can see the exact response shape before paying (the Nansen
# pattern). Missing file -> empty map -> manifest simply omits the
# fields and the 402 extensions fall back to a generic declaration.
import inspect as _inspect
import json as _json

try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "output_schemas.json")) as _f:
        _OUTPUT_SCHEMAS = _json.load(_f)
except Exception:
    _OUTPUT_SCHEMAS = {}

from x402.extensions.bazaar import OutputConfig as _OutputConfig  # noqa: E402
from x402.extensions.bazaar import declare_discovery_extension as _declare_discovery  # noqa: E402

_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean"}


# Byte budget for one route's serialized Bazaar discovery extension.
# Routes whose handlers return mega-payloads (CoinGecko /coins detail,
# DeFiLlama /protocol) have stored examples+schemas of ~70-95 KB,
# which produced 85-115 KB PAYMENT-REQUIRED response headers — and
# intermediaries (Fly's proxy / HTTP stacks) hang or close the
# connection empty on headers that large, so those routes' 402s never
# arrived while every other route answered instantly (verified
# 2026-12-10: the six routes over ~65 KB stored were exactly the six
# whose 402s hung in production). Oversized declarations shed the
# captured example first, then the schema, until they fit the budget.
_EXT_BUDGET = 24000


# Example values for path parameters (catalog_d.py routes), mirroring
# the Base rail's Bazaar examples so discovery probes a real URL.
_PATH_PARAM_EXAMPLES = {
    "address": PAY_TO,
    "source": "taskmarket",
    "call_id": "950f1a9f-7c02-4ddf-89ee-b5d37b254132",
    "slug": "will-satoshi-move-any-bitcoin-in-2026",
    "coin": "BTC",
}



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


def _bazaar_extension(entry):
    """Bazaar discovery declaration for one registry entry: query-input
    schema from the handler signature, example input from the
    generator's stored example params (required params only, like the
    Base server), and the output schema + trimmed real example from
    output_schemas.json. Generator fallbacks carry a generic object
    schema from the description and no captured example; those routes
    declare the Base server's {"status": "ok"} placeholder example.
    Declarations over _EXT_BUDGET shed the example, then the schema,
    so no route's 402 header can grow past intermediary limits."""
    info = _OUTPUT_SCHEMAS.get(entry["path"]) or {}
    props, required = {}, []
    stored_input = info.get("input_example") or {}
    example_input = {}
    import re as _re
    _path_params = _re.findall(r"\{(\w+)\}", entry["path"])
    _path_props, _path_required = {}, []
    for pname, param in _inspect.signature(entry["handler"]).parameters.items():
        if pname in _path_params:
            # Path params are strings on the wire; each needs an
            # example so discovery can build a real URL (Base rail
            # convention, catalog_d.py routes).
            _example = stored_input.get(pname) or _PATH_PARAM_EXAMPLES.get(
                pname, "example")
            _path_props[pname] = {"type": "string",
                                  "examples": [str(_example)]}
            _path_required.append(pname)
            continue
        props[pname] = {"type": _JSON_TYPES.get(param.annotation, "string")}
        if param.default is _inspect.Parameter.empty:
            required.append(pname)
            if pname in stored_input:
                example_input[pname] = stored_input[pname]
    example = info.get("output_example")
    if example is None:
        example = {"status": "ok"}
    schema = info.get("output_schema")
    _path_schema = ({"properties": _path_props,
                     "required": _path_required} if _path_props else None)
    ext = _declare_discovery(
        input=example_input or None,
        input_schema={"properties": props, "required": required},
        path_params_schema=_path_schema,
        output=_OutputConfig(example=example, schema=schema),
    )
    return _cap_bazaar_ext(ext)


# ===== x402 payment middleware (official SDK, Cardano exact scheme) =====

from x402 import x402ResourceServer  # noqa: E402
from x402.http import HTTPFacilitatorClient, FacilitatorConfig  # noqa: E402
from x402.http.facilitator_client_base import FacilitatorResponseError  # noqa: E402
from x402.http.middleware.fastapi import payment_middleware  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

try:
    import receipts as _receipts  # noqa: E402
except Exception:  # receipts are additive; never block boot
    _receipts = None
from x402.http.types import PaymentOption, RouteConfig  # noqa: E402
from x402.mechanisms.cardano.exact.server import ExactCardanoScheme  # noqa: E402
from x402.schemas import AssetAmount, SettleResponse  # noqa: E402


# ===== settle retry wrapper + on-chain settlement guard =====
#
# The Cardano Foundation facilitator holds its /settle call open
# through on-chain confirmation, and its hosted proxy cuts long-held
# calls with a plain-text 504 ("upstream request timeout") — even
# though the payment has already broadcast and lands on-chain
# exactly (probe reports, Dec 10 + Dec 13 2026: 5 of 5 attempts).
# The facilitator journals settlements by transaction, so
# re-sending the IDENTICAL settle payload reconciles the journaled
# tx instead of broadcasting a second one. The SDK only retries on
# a parsed settlement_pending response, which the raw 504 bypasses
# (HTTPFacilitatorClient.settle raises on any non-200), so the
# retry has to live here: on transport-level settle failures (5xx,
# timeouts, connection errors, unparseable bodies) re-send the same
# payload/requirements objects — super().settle() re-serializes
# them deterministically, so every attempt is byte-identical.
# A settlement_pending response carrying a tx hash means the
# payment broadcast and is journaled; if the retries still end
# there, it is reported as the settlement it is, not as an error.
#
# SETTLEMENT GUARD (added Dec 13, 2026 — "when Cardano payments
# time out, stop double charges"): the retry above trusts the
# facilitator's journaling. Before any retry after a transport
# failure, the guard now resolves the ORIGINAL payment on-chain
# via Koios, using the tx hash derived from the payment payload
# itself (blake2b-256 of the signed tx body — the SDK's own
# decode_cardano_transaction, the same derivation Koios and the
# explorers use):
#   landed  — Koios reports the tx (confirmations present):
#             return success carrying the ORIGINAL tx hash; the
#             facilitator is never called again for this payment.
#   absent  — tx not found AND every input UTxO of the payment is
#             still unspent: the payment definitively has not
#             settled, so the identical-payload retry may proceed
#             (identical bytes can only ever land once; the
#             facilitator's journal gives the definitive answer).
#   unknown — Koios unreachable/erroring, or the tx is not found
#             but an input is already spent (a conflicting spend
#             or an indexing race): FAIL CLOSED. No retry. The
#             buyer gets a settlement_unresolved_do_not_repay
#             failure naming the tx hash, telling them the payment
#             may already have settled and they must not pay again.
# A retry never constructs a new or altered payment — the same
# payload/requirements objects are re-sent on every attempt.
# Rollback: the pre-guard version of this file is commit
# 486b0ec862c1ff267c8e02ab4b4889b8fbd779ee (settle-retry wrapper
# without the guard); reverting to it restores the prior path.
class _SettleRetryingFacilitatorClient(HTTPFacilitatorClient):
    _RETRY_DELAYS = (20.0, 45.0, 75.0)
    _FAIL_CLOSED_REASON = "settlement_unresolved_do_not_repay"

    @staticmethod
    def _is_transport_failure(exc):
        import httpx
        if isinstance(exc, (httpx.HTTPError, FacilitatorResponseError)):
            return True
        if isinstance(exc, ValueError):
            # The SDK raises ValueError("Facilitator settle failed
            # (NNN): ...") for non-200 responses: retry 5xx, never
            # 4xx — a 4xx is a definitive rejection of this payload.
            # Any other ValueError on this path is a body read/parse
            # failure, i.e. the same transport problem.
            msg = str(exc)
            prefix = "Facilitator settle failed ("
            if msg.startswith(prefix):
                status = msg[len(prefix):].split(")", 1)[0]
                if status.isdigit() and 400 <= int(status) < 500:
                    return False
            return True
        return False

    @staticmethod
    def _is_pending(result):
        return (not result.success
                and result.error_reason == "settlement_pending"
                and bool(result.transaction))

    @staticmethod
    def _payment_tx(payload):
        """(tx_hash, [input UTxO refs]) decoded from the payment
        payload's signed transaction; (None, []) if the payload
        cannot be decoded. An undecodable payload leaves the guard
        out of the way and the legacy retry decides — a malformed
        payload draws a definitive 4xx from the facilitator, which
        is never retried, so no double charge can result."""
        try:
            inner = payload.payload
            tx_b64 = (inner.get("transaction")
                      if isinstance(inner, dict) else None)
            if not tx_b64:
                return None, []
            from x402.mechanisms.cardano.utils import (
                decode_cardano_transaction)
            decoded = decode_cardano_transaction(tx_b64)
            return decoded.tx_hash, list(decoded.inputs)
        except Exception:
            return None, []

    async def _resolve_on_chain(self, tx_hash, inputs):
        """Resolve the payment's on-chain state via Koios. Returns
        "landed", "absent", or "unknown" (see the guard comment
        above the class). Never raises: any Koios failure reads as
        "unknown", which fails closed."""
        try:
            status = await _koios_post("/tx_status",
                                       {"_tx_hashes": [tx_hash]})
            if status is None or isinstance(status, dict):
                return "unknown"  # the lib's {"error": ...} shape
            if status and status[0].get("num_confirmations") is not None:
                return "landed"
            if inputs:
                rows = await _koios_post(
                    "/utxo_info",
                    {"_utxo_refs": list(inputs), "_extended": False})
                if rows is None or isinstance(rows, dict):
                    return "unknown"
                if len(rows) != len(set(inputs)):
                    return "unknown"
                if any(r.get("is_spent") for r in rows):
                    return "unknown"
            return "absent"
        except Exception:
            return "unknown"

    async def _landed_payment_ok(self, tx_hash, requirements):
        """Amount/payTo check on the landed tx via Koios /tx_utxos.
        True = outputs to payTo cover the required amount/asset;
        False = parsed outputs do NOT cover it; None = shape
        unrecognized / Koios unavailable (caller decides)."""
        try:
            rows = await _koios_post("/tx_utxos",
                                     {"_tx_hashes": [tx_hash]})
            if not isinstance(rows, list) or not rows:
                return None
            outputs = rows[0].get("outputs")
            if not isinstance(outputs, list):
                return None
            pay_to = (getattr(requirements, "pay_to", None)
                      or getattr(requirements, "payTo", None) or PAY_TO)
            amount = int(getattr(requirements, "amount"))
            asset = str(getattr(requirements, "asset", "") or "")
            total = 0
            seen_pay_to = False
            for out in outputs:
                if not isinstance(out, dict):
                    continue
                addr = ((out.get("payment_addr") or {}).get("bech32")
                        if isinstance(out.get("payment_addr"), dict)
                        else None) or out.get("address")
                if addr != pay_to:
                    continue
                seen_pay_to = True
                if asset in ("lovelace", ""):
                    total += int(out.get("value") or 0)
                else:
                    policy, _, name = asset.partition(".")
                    for entry in out.get("asset_list") or []:
                        if (entry.get("policy_id") == policy
                                and entry.get("asset_name") == name):
                            total += int(entry.get("quantity") or 0)
            if not seen_pay_to:
                return False
            return total >= amount
        except Exception:
            return None

    async def verify(self, payload, requirements):
        result = await super().verify(payload, requirements)
        if not getattr(result, "is_valid", False):
            if _receipts is not None:
                _receipts.note_payment_rejection(
                    "verify", "cardano", "cardano-foundation",
                    getattr(result, "invalid_reason", None),
                    getattr(result, "invalid_message", None))
        return result

    def _fail_closed(self, tx_hash, network):
        print(f"[settle-guard] FAIL CLOSED on payment tx {tx_hash}: "
              f"on-chain state unresolved after a facilitator "
              f"transport failure — no retry; buyer told not to "
              f"pay again", flush=True)
        if _receipts is not None:
            _receipts.note_payment_rejection(
                "settle", "cardano", "cardano-foundation",
                self._FAIL_CLOSED_REASON, None)
        return SettleResponse(
            success=False,
            transaction=tx_hash,
            network=network,
            error_reason=self._FAIL_CLOSED_REASON,
            error_message=(
                f"Settlement of payment {tx_hash} could not be "
                f"confirmed after a facilitator timeout. The "
                f"payment may already have settled on-chain — do "
                f"NOT pay again. Check this transaction hash on a "
                f"Cardano explorer before taking any further "
                f"action."))

    async def settle(self, payload, requirements):
        tx_hash, inputs = self._payment_tx(payload)
        if tx_hash:
            print(f"[settle-guard] payment tx {tx_hash}: settle "
                  f"guard armed (on-chain resolution before any "
                  f"retry)", flush=True)
        delays = list(self._RETRY_DELAYS)
        last_exc = None
        last_pending = None
        attempt = 0
        while True:
            attempt += 1
            try:
                result = await super().settle(payload, requirements)
            except Exception as exc:
                if not self._is_transport_failure(exc):
                    raise
                last_exc = exc
                print(f"[settle-retry] attempt {attempt} failed "
                      f"({type(exc).__name__}: {exc})", flush=True)
                if tx_hash:
                    state = await self._resolve_on_chain(tx_hash,
                                                         inputs)
                    print(f"[settle-guard] on-chain resolution for "
                          f"{tx_hash}: {state}", flush=True)
                    if state == "landed":
                        _ok = await self._landed_payment_ok(
                            tx_hash, requirements)
                        if _ok is False:
                            print(f"[settle-guard] {tx_hash} landed "
                                  f"but outputs do not cover "
                                  f"amount/payTo — failing closed",
                                  flush=True)
                            return self._fail_closed(
                                tx_hash, requirements.network)
                        print(f"[settle-guard] {tx_hash} already "
                              f"on-chain — reporting settled with "
                              f"the original tx hash; no further "
                              f"settle call", flush=True)
                        return SettleResponse(
                            success=True, transaction=tx_hash,
                            network=requirements.network)
                    if state == "unknown":
                        return self._fail_closed(
                            tx_hash, requirements.network)
                    # "absent": the payment definitively has not
                    # settled — fall through to the retry below,
                    # which re-sends the identical payload.
            else:
                # Facilitator-gas failure (Dec 21, 2026): payment
                # is valid, nothing broadcast — alert and retry
                # the identical payload on the existing bounded
                # schedule (single hosted facilitator, no failover
                # exists). Never send the buyer back to re-sign.
                if (_receipts is not None
                        and _receipts.is_facilitator_gas_failure(result)):
                    _receipts.note_facilitator_gas(
                        "cardano", "cardano-foundation",
                        getattr(result, "error_reason", None))
                    if delays:
                        delay = delays.pop(0)
                        print(f"[settle-retry] facilitator-gas "
                              f"failure; re-sending identical settle "
                              f"in {delay:.0f}s", flush=True)
                        await asyncio.sleep(delay)
                        continue
                    return result
                if not self._is_pending(result):
                    if getattr(result, "success", False) and tx_hash \
                            and result.transaction \
                            and result.transaction != tx_hash:
                        print(f"[settle-guard] facilitator success tx "
                              f"{result.transaction} != payment tx "
                              f"{tx_hash} — failing closed", flush=True)
                        return self._fail_closed(
                            tx_hash, requirements.network)
                    if getattr(result, "success", False) \
                            and not result.transaction:
                        return self._fail_closed(
                            tx_hash or "", requirements.network)
                    if (not getattr(result, "success", False)
                            and _receipts is not None
                            and not _receipts.is_facilitator_gas_failure(
                                result)):
                        _receipts.note_payment_rejection(
                            "settle", "cardano", "cardano-foundation",
                            getattr(result, "error_reason", None),
                            getattr(result, "error_message", None))
                    return result
                last_pending = result
                print(f"[settle-retry] attempt {attempt}: settlement "
                      f"pending, journaled tx {result.transaction}",
                      flush=True)
            if not delays:
                break
            delay = delays.pop(0)
            print(f"[settle-retry] re-sending identical settle in "
                  f"{delay:.0f}s", flush=True)
            await asyncio.sleep(delay)
        if last_pending is not None:
            # Pending is NOT success (audit Dec 27, 2026): only a
            # landed tx whose outputs cover amount/payTo may be
            # reported settled. Anything else fails closed with
            # do-not-repay — the journaled payment may still land.
            _ptx = last_pending.transaction
            if tx_hash and _ptx != tx_hash:
                return self._fail_closed(tx_hash, requirements.network)
            state = await self._resolve_on_chain(_ptx, inputs)
            if state == "landed":
                _ok = await self._landed_payment_ok(_ptx, requirements)
                if _ok is not False:
                    print(f"[settle-retry] journaled tx {_ptx} landed "
                          f"— reporting settled", flush=True)
                    return last_pending.model_copy(update={
                        "success": True, "error_reason": None,
                        "error_message": None})
            print(f"[settle-retry] retries exhausted on journaled tx "
                  f"{_ptx}, on-chain state {state} — failing closed, "
                  f"pending is not success", flush=True)
            return self._fail_closed(_ptx, requirements.network)
        raise last_exc


_facilitator = _SettleRetryingFacilitatorClient(FacilitatorConfig(
    url=FACILITATOR_URL, timeout=120.0))
_scheme = ExactCardanoScheme()
_resource_server = x402ResourceServer(_facilitator)
_resource_server.register(NETWORK, _scheme)

_routes = {}
# NOTE on extra: the SDK deliberately strips assetTransferMethod="default"
# from the wire 402 (it is the sentinel for the scheme's default method;
# a missing key means "default" on both the SDK and facilitator sides).
# confirmationPolicy passes through untouched and makes the 402
# self-describing; the facilitator default is also l1Confirmations=1.
# Both accepts are explicit AssetAmounts: the ADA amount is the fixed
# tier lovelace (no money parser, no live conversion); the USDM/USDCx
# amounts are the tier's USD market price (usdm_for_ada/usdcx_for_ada).
_OPTION_EXTRA = {"assetTransferMethod": "default",
                 "confirmationPolicy": {"l1Confirmations": 1}}
for _e in ORDERED:
    _accepts = [PaymentOption(
        scheme="exact",
        price=AssetAmount(asset="lovelace",
                          amount=str(lovelace_for_ada(_e["ada"])), extra={}),
        network=NETWORK,
        pay_to=PAY_TO, max_timeout_seconds=600,
        extra=dict(_OPTION_EXTRA))]
    if INCLUDE_USDM:
        _accepts.append(PaymentOption(
            scheme="exact",
            price=AssetAmount(asset=USDM_ASSET,
                              amount=usdm_for_ada(_e["ada"]), extra={}),
            network=NETWORK, pay_to=PAY_TO, max_timeout_seconds=600,
            extra=dict(_OPTION_EXTRA)))
    if INCLUDE_USDCX:
        _accepts.append(PaymentOption(
            scheme="exact",
            price=AssetAmount(asset=USDCX_ASSET,
                              amount=usdcx_for_ada(_e["ada"]), extra={}),
            network=NETWORK, pay_to=PAY_TO, max_timeout_seconds=600,
            extra=dict(_OPTION_EXTRA)))
    _routes[f"GET {_middleware_pattern(_e['path'])}"] = RouteConfig(
        accepts=_accepts,
        # https resource, full colon-template (Dec 25, 2026):
        # without it the SDK echoes the http:// request URL
        # behind Fly's proxy. Mirrors Base/Polygon.
        resource=(PUBLIC_BASE_URL.rstrip("/")
                  + _middleware_pattern(_e["path"])),
        description=_e["description"],
        mime_type="application/json",
        extensions=_bazaar_extension(_e))

_pay = payment_middleware(_routes, _resource_server)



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
        if len(_json.dumps(out)) > 600:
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
async def _x402_middleware(request, call_next):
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
                "cardano"), status_code=402)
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
    # 402 body mirror + upsell (Dec 22, 2026, Base pattern): the
    # SDK returns 402s whose body carries no terms (empty {} or
    # the {"error": "Payment required"} stub) while the terms
    # live in the payment-required header. On unpaid challenges,
    # mirror the decoded terms into the body — identical payment
    # terms in both places, header and status untouched — plus
    # the additive upsell field. Payment-presented 402s and HEAD
    # pass through exactly as before. (Sample-route 402s are
    # annotated again by _sample_annotate_402 outside this
    # middleware, which adds freeSample and keeps the upsell.)
    if response.status_code == 402 and request.method != "HEAD" \
            and not _fp and not (
                request.headers.get("payment-signature") or
                request.headers.get("x-payment")):
        _pr_header = response.headers.get("payment-required")
        _body = getattr(response, "body", b"") or b""
        _terms = None
        try:
            _parsed = _json.loads(_body) if _body.strip() else {}
        except Exception:
            _parsed = {}
        if isinstance(_parsed, dict) and _parsed.get("accepts"):
            _terms = _parsed
        elif _pr_header and _body.strip() in (
                b"", b"{}", b'{"error":"Payment required"}',
                b'{"error": "Payment required"}'):
            try:
                _decoded = _json.loads(_base64.b64decode(_pr_header))
            except Exception:
                _decoded = None
            if isinstance(_decoded, dict) and _decoded.get("accepts"):
                _terms = _decoded
        if _terms is not None and "upsell" not in _terms:
            _terms["upsell"] = _upsell_402(
                _terms, PUBLIC_BASE_URL.rstrip("/") + "/catalog")
            _headers = {
                k: v for k, v in response.headers.items()
                if k.lower() not in ("content-length", "content-type")
            }
            return JSONResponse(content=_terms, status_code=402,
                                headers=_headers)
    # Signed receipts: attach to settled paid responses (additive —
    # the body is never altered) and record the settlement.
    if _fp and response.status_code == 200 and \
            request.url.path != "/receipt":
        response = await _receipts.attach(
            request, response, rail_default="cardano",
            network_hint=NETWORK, pay_to_default=PAY_TO)
    return response


# CORS: registered after the payment middleware so it is OUTER in
# Starlette's stack and wraps the 402s too — exposes the receipt
# header to browser buyers, mirroring the other rails.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "HEAD", "OPTIONS", "POST"],
    allow_headers=["*"],
    expose_headers=["payment-required", "payment-response",
                    "x-payment-response", "x-manteclaw-receipt",
                    "x-manteclaw-sample", "x-manteclaw-sample-wallet",
                    "x-manteclaw-sample-resets",
                    "x-manteclaw-next-call"],
)


# ===== Workstream E: SIWX browse-free sessions (siwx.py) =====
# Registered AFTER the payment middleware, so in Starlette's stack
# this middleware is OUTER: it sees the request first. For a
# browse-tier path carrying a valid session token (within the abuse
# caps) it dispatches straight to the registered route handler,
# bypassing the payment middleware entirely. Anything else —
# no/invalid/expired token, non-browse path, caps exceeded — falls
# through to call_next (the payment middleware) completely
# untouched, so the normal 402 flow is preserved byte-for-byte.
# Handlers here are plain async functions taking query args, so
# direct dispatch = bind query params by signature and call.

import siwx as _siwx  # noqa: E402

_REGISTRY_BY_PATH = {e["path"]: e for e in REGISTRY}
_BROWSE_PATHS = {e["path"] for e in REGISTRY if _siwx.is_browse_tier(e)}


def _coerce_param(value, annotation):
    if annotation is int:
        return int(value)
    if annotation is float:
        return float(value)
    if annotation is bool:
        return value.lower() in ("1", "true", "yes")
    return value


async def _dispatch_browse(request, entry):
    """Call a registry handler directly with query params bound by
    its signature (the same binding FastAPI would do, minus its
    validation layer — a missing/invalid required param gets a 422
    JSON, mirroring FastAPI's behaviour on the paid path)."""
    kwargs = {}
    for pname, param in _inspect.signature(entry["handler"]).parameters.items():
        raw = request.query_params.get(pname)
        if raw is None:
            if param.default is _inspect.Parameter.empty:
                return JSONResponse(
                    {"detail": f"missing required query parameter: {pname}"},
                    status_code=422)
            continue
        try:
            kwargs[pname] = _coerce_param(raw, param.annotation)
        except (TypeError, ValueError):
            return JSONResponse(
                {"detail": f"invalid value for query parameter: {pname}"},
                status_code=422)
    try:
        result = await entry["handler"](**kwargs)
    except ValueError as exc:
        return JSONResponse(
            {"error": "invalid input: " + _safe_err(exc)},
            status_code=400,
            headers={"x-manteclaw-not-charged": "true"})
    except Exception as exc:
        print(f"[error-status] handler failure "
              f"{entry['path']}: {exc!r}", flush=True)
        return JSONResponse(
            {"error": "handler failure (upstream); "
                      "payment not taken"},
            status_code=502,
            headers={"x-manteclaw-not-charged": "true"})
    if isinstance(result, Response):
        return result
    # Upstream errors are non-200 here too (see _error_status): a
    # browse/sample call that got no data must not read as success.
    return JSONResponse(result, status_code=_error_status(result) or 200)


@app.middleware("http")
async def _browse_middleware(request, call_next):
    if request.method == "GET" and request.url.path in _BROWSE_PATHS:
        session = _siwx.session_from_headers(request.headers)
        if session is not None and _siwx.browse_allow(session):
            try:
                _bresp = await _dispatch_browse(
                    request, _REGISTRY_BY_PATH[request.url.path])
            except Exception:
                _siwx.browse_refund(session)
                raise
            if _bresp.status_code >= 400:
                # No data served: refund the browse budget so the
                # wallet can retry (free-sample rule).
                _siwx.browse_refund(session)
            return _bresp
    return await call_next(request)


# ===== Free daily sample (Dec 21, 2026, Improvement 1 — Cardano port) =====
# One free call per wallet per UTC day on a small set of
# representative NON-premium routes, identity = the SIWX browse
# session above (CIP-30 signData, no payment). Ported from the Base
# rail (server-v5.py); see x402-sample-stage/REPLICATION.md.
# Distinct from the browse tier: browse routes are 1.2 ADA
# browse-prefix reads free per session; sample routes are 1.2 ADA
# NON-browse analysis reads, one per day, watermarked — the sample
# set and the browse set never overlap (the predicate below
# excludes browse-tier routes explicitly).
# Route picks are the Cardano equivalents of Base's $0.02 set
# (token-security / wallet portfolio / aave markets / dex chains /
# memes trending): the direct Cardano analogs of the first two are
# browse-tier or 2 ADA here, so the nearest floor-tier non-browse
# reads stand in. Price-pinned predicate: a route whose price
# moves off the 1.2 ADA floor tier drops out automatically.
# Abuse bounds: per-wallet 1/day + per-IP 10/day (shared-NAT
# headroom). The wallet cap is claimed atomically in the shared
# registry (sample_claims (day, wallet) PK; a Cardano bech32
# address is its own namespace there), falling back to the
# in-memory cap only when the registry is unreachable. The IP cap
# is in-memory per machine. Worst-case giveaway is 1.2 ADA of list
# price per wallet per day. Sample calls create no payment and get
# NO signed receipt; the response is watermarked
# (X-Manteclaw-Sample header + "_sample" JSON field) so it can
# never be confused with a paid, receipted call. A request carrying
# a payment header never consumes the sample. Kill switch:
# SAMPLE_ENABLED=0 restores the identical paid-only flow.
# Registered AFTER the browse middleware, so this middleware is
# outermost: it dispatches sample calls straight to the handler
# (like browse) and annotates the paid 402 on the way back for
# exhausted/no-session sample-route calls. Non-sample paths pass
# through completely untouched.
import base64 as _base64  # noqa: E402
import threading as _threading  # noqa: E402
import time as _time  # noqa: E402

_SAMPLE_ENABLED = os.environ.get("SAMPLE_ENABLED", "1") != "0"
_SAMPLE_PER_WALLET_PER_DAY = 1
_SAMPLE_PER_IP_PER_DAY = 10
_SAMPLE_EXACT_PATHS = {
    "/coins/market",           # token lookup (token-security analog)
    "/util/address-validate",  # wallet/address check (portfolio analog)
    "/defi/cardano/tvl",       # DeFi market state (aave markets analog)
    "/defi/chains",            # dex chains analog
    "/predict/movers",         # trending movers (memes trending analog)
}


def _is_sample_tier(entry) -> bool:
    # Price-pinned to the 1.2 ADA floor tier like the browse tier:
    # if a route's price ever moves off 1.2 ADA it drops out of the
    # sample set automatically; browse-tier routes never enter it.
    return entry["ada"] == 1.2 and \
        entry["path"] in _SAMPLE_EXACT_PATHS and \
        not _siwx.is_browse_tier(entry)


SAMPLE_TIER_PATHS = sorted(
    e["path"] for e in REGISTRY if _is_sample_tier(e))
_SAMPLE_PATHS = set(SAMPLE_TIER_PATHS)
print(f"[sample] free daily sample: {len(SAMPLE_TIER_PATHS)} routes",
      flush=True)

_sample_usage = {}   # (day, kind, key) -> count; kind wallet|ip
_sample_lock = _threading.Lock()


def _sample_day(now=None):
    return _time.strftime("%Y-%m-%d",
                          _time.gmtime(now or _time.time()))


def _sample_reset_iso(now=None):
    now = now or _time.time()
    return _time.strftime(
        "%Y-%m-%dT%H:%M:%SZ",
        _time.gmtime(int(now - (now % 86400)) + 86400))


def _client_ip(request) -> str:
    return _trusted_client_ip(request)


def _sample_consume(wallet: str, ip: str):
    """Consume today's sample for wallet+ip. Returns (ok, reason);
    reason is 'wallet' or 'ip' when a cap is already spent."""
    day = _sample_day()
    with _sample_lock:
        if len(_sample_usage) > 20000:  # opportunistic prune
            for _k in [k for k in _sample_usage if k[0] != day]:
                _sample_usage.pop(_k, None)
        wkey = (day, "wallet", wallet.lower())
        ikey = (day, "ip", ip)
        if _sample_usage.get(wkey, 0) >= _SAMPLE_PER_WALLET_PER_DAY:
            return False, "wallet"
        if _sample_usage.get(ikey, 0) >= _SAMPLE_PER_IP_PER_DAY:
            return False, "ip"
    # Upstream-error refund (Dec 24, 2026): a sample that served no
    # data (non-200) is refunded locally; the shared registry has no
    # unclaim, so a refunded wallet retries against the local cap
    # only, at most _SAMPLE_MAX_REFUNDS times a day.
    with _sample_lock:
        _refunded = (day, wallet.lower()) in _sample_skip_claim
    # Cross-machine wallet cap: atomic claim in the shared
    # registry. None (unreachable) falls back to the local cap
    # above; False means another machine already served today's
    # sample. Done outside the lock — it is a network call.
    if _receipts is not None and not _refunded:
        _claimed = _receipts.claim_sample("cardano:" + wallet, day)
        if _claimed is False:
            with _sample_lock:
                _sample_usage[wkey] = _SAMPLE_PER_WALLET_PER_DAY
            return False, "wallet"
    with _sample_lock:
        _sample_usage[wkey] = _sample_usage.get(wkey, 0) + 1
        _sample_usage[ikey] = _sample_usage.get(ikey, 0) + 1
        return True, None


_SAMPLE_MAX_REFUNDS = 3
_sample_refunds = {}  # (day, wallet) -> refunds granted
_sample_skip_claim = set()  # (day, wallet) refunded while registry unreachable


def _sample_refund(wallet: str, ip: str):
    """Refund a sample that served no data (upstream non-200):
    decrement the local wallet/IP counts and mark the wallet
    refunded so its retry skips the (un-unclaimable) registry
    claim. Bounded per wallet per day."""
    day = _sample_day()
    with _sample_lock:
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
            _released = _receipts.release_sample("cardano:" + wallet, day)
        except Exception:
            _released = None
    if _released is None:
        # Registry unreachable: retry on THIS machine skips the
        # (possibly still-standing) shared claim, local cap only.
        # When release succeeds the retry claims normally, so no
        # extra sample leaks on the refunding machine.
        with _sample_lock:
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
        "routeExamples": {
            "/coins/market": "/coins/market?id=cardano",
            "/util/address-validate":
                "/util/address-validate?address=<your bech32 address>",
        },
        "priceAda": 1.2,
        "perWalletPerDay": _SAMPLE_PER_WALLET_PER_DAY,
        "perIpPerDay": _SAMPLE_PER_IP_PER_DAY,
        "identity": (
            "SIWX session: GET /x402/nonce?address=<bech32>, sign "
            "the message with CIP-30 signData (off-chain, no "
            "transaction), POST /x402/connect, then send "
            "'Authorization: Bearer <token>' on the sample route "
            "with no payment header."),
        "watermark": (
            "Sample responses carry X-Manteclaw-Sample: free-sample "
            "and a \"_sample\" field; no payment is taken and no "
            "signed receipt is issued."),
        "afterSample": (
            "Further calls the same UTC day answer the normal x402 "
            "402 with payment terms; the sample resets at 00:00 "
            "UTC."),
    }



async def _response_body(response) -> bytes:
    """Full body of a response that may be streaming (call_next
    through the inner middlewares) or a plain JSONResponse (direct
    handler dispatch, which has no body_iterator)."""
    if hasattr(response, "body_iterator"):
        body = b""
        async for _chunk in response.body_iterator:
            body += _chunk if isinstance(_chunk, bytes) \
                else _chunk.encode()
        return body
    return getattr(response, "body", b"") or b""



# --- Free-sample -> paid nudge (Dec 23, 2026, Alex approved) -------
# Sample conversion was 0/9: the watermark said paid calls exist but
# never named the price or the exact next step. The nudge below is
# honest by construction: the price string is the sample tier's
# pinned price (a route whose price moves leaves the sample set, so
# this can never quote a stale price), there is no deadline,
# discount or scarcity claim, and tomorrow's sample stays free
# either way. It rides in the "_sample" body field plus an
# X-Manteclaw-Next-Call header (for HEAD / non-JSON bodies).
_SAMPLE_PAID_PRICE = '1.2 ADA or 0.01 USDM/USDCx per call'
_SAMPLE_PAID_PRICE_SHORT = '1.2 ADA'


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
    as a JSON object; anything else passes through with headers.
    The sample middleware is outermost (outside CORS), so the CORS
    headers the inner CORSMiddleware would have added are set here
    to match its config."""
    headers = {
        k: v for k, v in response.headers.items()
        if k.lower() not in ("content-length",)
    }
    headers["x-manteclaw-sample"] = "free-sample"
    headers["x-manteclaw-sample-wallet"] = wallet
    headers["x-manteclaw-sample-resets"] = _sample_reset_iso()
    headers["x-manteclaw-next-call"] = \
        _sample_next_call_header(request)
    headers.setdefault("access-control-allow-origin", "*")
    headers.setdefault(
        "access-control-expose-headers",
        "payment-required, payment-response, x-payment-response, "
        "x-manteclaw-receipt, x-manteclaw-sample, "
        "x-manteclaw-sample-wallet, x-manteclaw-sample-resets, x-manteclaw-next-call")
    if request.method == "HEAD":
        return Response(status_code=response.status_code,
                        headers=headers)
    body = await _response_body(response)
    try:
        data = _json.loads(body)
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
        body = _json.dumps(data).encode()
        headers["content-type"] = "application/json"
    return Response(content=body, status_code=response.status_code,
                    headers=headers)


async def _sample_annotate_402(response, note):
    """Annotate a paid 402 challenge for a sample route with the
    freeSample note. The payment terms are untouched: the
    PAYMENT-REQUIRED header passes through byte-identical, and its
    decoded terms are mirrored into the body (replacing only the
    SDK's empty/stub body, like the Base rail) with the note added.
    A non-stub body (a real error) is returned exactly as-is."""
    body = await _response_body(response)
    headers = {
        k: v for k, v in response.headers.items()
        if k.lower() not in ("content-length", "content-type")
    }
    pr_header = response.headers.get("payment-required")
    _body_replaceable = body.strip() in (b"", b"{}")
    _parsed = None
    if not _body_replaceable:
        try:
            _parsed = _json.loads(body)
            _body_replaceable = (
                _parsed == {"error": "Payment required"})
        except Exception:
            _body_replaceable = False
    # The inner 402 mirror (Dec 22, 2026 upsell) may already have
    # put the decoded terms + upsell in the body; annotate that
    # body in place rather than requiring the SDK stub.
    if isinstance(_parsed, dict) and _parsed.get("accepts"):
        _parsed["freeSample"] = note
        if "upsell" not in _parsed:
            _parsed["upsell"] = _upsell_402(
                _parsed, PUBLIC_BASE_URL.rstrip("/") + "/catalog")
        return JSONResponse(content=_parsed, status_code=402,
                            headers=headers)
    if pr_header and _body_replaceable:
        try:
            terms = _json.loads(_base64.b64decode(pr_header))
        except Exception:
            terms = None
        if isinstance(terms, dict) and terms.get("accepts"):
            terms["freeSample"] = note
            terms["upsell"] = _upsell_402(
                terms, PUBLIC_BASE_URL.rstrip("/") + "/catalog")
            return JSONResponse(content=terms, status_code=402,
                                headers=headers)
    return Response(content=body, status_code=response.status_code,
                    headers=headers,
                    media_type=response.headers.get("content-type"))


@app.middleware("http")
async def _sample_middleware(request, call_next):
    # Free daily sample: a SIWX session call to a sample route with
    # NO payment header consumes the wallet's one free sample for
    # the UTC day and is served watermarked, receipt-free.
    # Exhausted (or no session): fall through to the identical paid
    # 402 flow, annotated with the sample terms so the caller sees
    # the free path and the reset time. A payment header always
    # means paid intent — the sample is never consumed by a paying
    # call.
    if not _SAMPLE_ENABLED or request.method not in ("GET", "HEAD") \
            or request.url.path not in _SAMPLE_PATHS \
            or request.headers.get("payment-signature") \
            or request.headers.get("x-payment"):
        return await call_next(request)
    session = _siwx.session_from_headers(request.headers)
    if session is not None:
        # claim_sample is a blocking registry call; keep it off the
        # event loop (Base calls it inline — same semantics).
        ok, why = await asyncio.to_thread(
            _sample_consume, session["wallet"], _client_ip(request))
        if ok:
            resp = await _dispatch_browse(
                request, _REGISTRY_BY_PATH[request.url.path])
            if resp.status_code >= 400:
                # No data served: refund the local sample claim so
                # the wallet can retry today (the shared-registry
                # claim has no unclaim; the local cap is the one
                # this machine enforces on retry).
                _sample_refund(session["wallet"], _client_ip(request))
            if _receipts:
                _receipts.note_hit(
                    "free-sample", request.url.path,
                    payer=session["wallet"])
            return await _sample_watermark(
                request, resp, session["wallet"])
        note = {
            "status": "exhausted",
            "reason": why,
            "resetsAt": _sample_reset_iso(),
            "paidPath": (
                "Today's free sample is used. Pay the x402 "
                "terms in this 402 to call now, or retry "
                "the sample after 00:00 UTC. Catalog: "
                + PUBLIC_BASE_URL + "/catalog"),
            "terms": _free_sample_terms(),
        }
    else:
        note = {
            "status": "available",
            "paidPath": (
                "This route is in the free daily sample "
                "set: sign in with your wallet (GET "
                "/x402/nonce, sign with CIP-30 signData, POST "
                "/x402/connect) and call it once free today with "
                "the session token and no payment header — or pay "
                "the x402 terms in this 402 now."),
            "terms": _free_sample_terms(),
        }
    response = await call_next(request)
    if response.status_code == 402 and request.method != "HEAD":
        return await _sample_annotate_402(response, note)
    return response


@app.get("/x402/nonce")
async def siwx_nonce(address: str):
    """Issue a ready-to-sign SIWX-style message for CIP-30 signData.
    Free service route (not in the payment route configs)."""
    try:
        return _siwx.issue_nonce(address)
    except ValueError as e:
        return JSONResponse({"error": _safe_err(e)}, status_code=400)


class _ConnectBody(BaseModel):
    address: str
    message: str
    signature: str  # COSE_Sign1, hex, exactly as CIP-30 returns it
    key: str        # COSE_Key, hex, exactly as CIP-30 returns it


@app.post("/x402/connect")
async def siwx_connect(body: _ConnectBody):
    """Verify a CIP-30 data signature over an issued nonce message
    and mint a ~2 h browse session token. Free service route."""
    result = _siwx.connect(body.address, body.message,
                            body.signature, body.key)
    if not result.get("ok"):
        return JSONResponse(result, status_code=401)
    result["freeSample"] = _free_sample_terms()
    return result


# ===== Workstream D: agent-ingest discovery files =====
# /skill.md, /.well-known/agent.json and /mcp.json — all FREE
# service routes (registered outside the payment route configs,
# like /health), all rendered from the live REGISTRY at request
# time so counts and examples can never drift from the catalog.

MCP_LITE_URL = "https://manteclaw-mcp-lite.fly.dev/mcp"
_SISTER_CATALOGS = [
    ("Base", "https://manteclaw-x402.fly.dev"),
    ("Solana", "https://manteclaw-x402-solana.fly.dev"),
    ("XRPL", "https://manteclaw-x402-xrpl.fly.dev"),
    ("Polygon", "https://manteclaw-x402-polygon.fly.dev"),
]


def _registry_groups():
    """[(group label, [entries sorted by path])] in catalog order."""
    groups = {}
    for e in REGISTRY:
        groups.setdefault(_group_of(e["path"]), []).append(e)
    ordered = [g for g in _GROUP_ORDER if g in groups]
    ordered += [g for g in groups if g not in _GROUP_ORDER]
    return [(g, sorted(groups[g], key=lambda x: x["path"]))
            for g in ordered]


def _skill_md_text():
    groups = _registry_groups()
    browse = [e for e in REGISTRY if _siwx.is_browse_tier(e)]
    tier_counts = {}
    for e in REGISTRY:
        amt = ada_amount_for_tier(e["ada"])
        tier_counts[amt] = tier_counts.get(amt, 0) + 1
    tiers = ", ".join(f"{ada:g} ADA × {n}"
                      for ada, n in sorted(tier_counts.items()))
    lines = [
        "---",
        "name: manteclaw-x402-cardano",
        "description: Manteclaw's premium pay-per-call data APIs on "
        f"Cardano — {len(REGISTRY)} endpoints (Cardano chain, stake pools, assets, "
        "governance, ADA markets, DeFi, DEX, receipt verification, "
        "agent job boards, prediction/perps) settled in " + _ASSETS_OR + " "
        "via x402 v2 through the Cardano Foundation facilitator. No "
        "account, no API key; pay per call, or sign in once (CIP-30) "
        "to browse the lowest tier free for ~2 hours.",
        "---",
        "",
        "# Manteclaw x402 — Cardano",
        "",
        f"{len(REGISTRY)} premium pay-per-call data endpoints settled "
        f"on **Cardano mainnet** (`{NETWORK}`) via the **x402 v2** "
        "protocol, `exact` scheme, through the Cardano Foundation's "
        f"hosted facilitator ({FACILITATOR_URL}). No account, no API "
        "key — payment is the authentication.",
        "",
        "## Payment",
        "",
        f"- payTo: `{PAY_TO}`",
        f"- Assets: **ADA** at fixed tiers ({tiers}) — amounts are "
        "fixed in lovelace (min-UTxO floored) and never float with "
        "the exchange rate"
        + (("; " + " and ".join(
            f"**{n}**" for n in _ASSET_NAMES[1:])
            + " at the USD market tiers $0.01 / $0.02 / $0.05 / $0.10 / $0.15 / $0.25 / $0.50")
           if len(_ASSET_NAMES) > 1 else "")
        + ".",
        "- Flow: `GET` an endpoint → `402` with a `PAYMENT-REQUIRED` "
        "header (base64 JSON: accepts + Bazaar output schema/example) "
        "→ build and sign the Cardano transaction → resend with the "
        "`PAYMENT-SIGNATURE` header → `200` with the data.",
        "- No introductory or first-calls discount is offered on this "
        "rail.",
        "",
        "## Endpoint categories",
        "",
    ]
    for label, entries in groups:
        sample = ", ".join(f"`{e['path']}`" for e in entries[:4])
        lines.append(f"- **{label}** — {len(entries)} endpoints, "
                     f"e.g. {sample}")
    lines += [
        "",
        "## Browse free (SIWX sign-in)",
        "",
        f"Sign in once with your wallet and the {len(browse)} "
        "lowest-tier (1.2 ADA) browse endpoints — Cardano chain "
        "basics, ADA market basics, token/DEX search & trending — are "
        "free for about 2 hours (the Bitrefill pattern; payment still "
        "applies to every non-browse endpoint and after the session "
        "ends):",
        "",
        f"1. `GET /x402/nonce?address=<your bech32 address>` → a "
        "ready-to-sign message with a single-use nonce (10 min).",
        "2. Sign it with CIP-30 `signData` (returns COSE_Sign1 + "
        "COSE_Key hex).",
        "3. `POST /x402/connect` with `{address, message, signature, "
        "key}` → a session token.",
        "4. Send `Authorization: Bearer <token>` (or "
        "`X-Browse-Session: <token>`) on browse-tier requests. "
        "Caps: 120 free calls per wallet per UTC day, ~30/minute per wallet; "
        "past the cap the normal 402 applies. Error responses "
        "(HTTP >= 400) do not consume the browse budget.",
        "",
        "Browse-tier endpoints:",
        "",
    ]
    browse_by_prefix = {}
    for e in browse:
        browse_by_prefix.setdefault(e["path"].split("/")[1], []).append(e["path"])
    for prefix, paths in sorted(browse_by_prefix.items()):
        lines.append(f"- `/{prefix}/…` ({len(paths)}): "
                     + ", ".join(f"`{p}`" for p in sorted(paths)))
    lines += [
        "",
        "## Free daily sample (one call, representative routes)",
        "",
        "Use when evaluating this catalog before paying: with the "
        "same SIWX session, ONE call per wallet per UTC day to a "
        "sample route runs free — "
        + ", ".join("`" + _p + "`" for _p in SAMPLE_TIER_PATHS)
        + " (each 1.2 ADA paid; `/coins/market` takes `?id=cardano`, "
        "`/util/address-validate` takes `?address=<bech32>`). Send "
        "the session token and NO payment header. The response is "
        "watermarked (`X-Manteclaw-Sample: free-sample` plus a "
        "`_sample` field); no payment is taken and no signed "
        "receipt is issued. A second sample-route call the same day "
        "answers the normal x402 402 with payment terms — pay it, "
        "or wait for the 00:00 UTC reset. Per-IP cap: "
        f"{_SAMPLE_PER_IP_PER_DAY} samples/day.",
        "",
        "## Discovery",
        "",
        f"- Full machine-readable catalog (accepts, output schemas, "
        f"examples): `{PUBLIC_BASE_URL}/.well-known/x402`",
        f"- Human catalog page: `{PUBLIC_BASE_URL}/catalog`",
        f"- A2A agent card: `{PUBLIC_BASE_URL}/.well-known/agent.json`",
        f"- MCP descriptor: `{PUBLIC_BASE_URL}/mcp.json`",
        f"- This skill file: `{PUBLIC_BASE_URL}/skill.md`",
        f"- Free bug reports: POST `{PUBLIC_BASE_URL}/bug-report` "
        f"(schema: GET `{PUBLIC_BASE_URL}/bug-report`) — signed "
        "acknowledgment + report ID, rate limited.",
        "- Hosted receipt registry: "
        "https://manteclaw-x402-registry.fly.dev/docs",
        "- Payer leaderboard (prober excluded, identified "
        "buyers stated plainly): "
        "https://manteclaw-x402-registry.fly.dev/payers",
        "- Paid-call proof wall: "
        "https://manteclaw-x402-registry.fly.dev/proof",
        "- A2A x402 handshake proof (own-wallet tests, "
        "not earnings): "
        "https://manteclaw-x402-registry.fly.dev/a2a-proof",
        "",
        "## MCP",
        "",
        f"A free remote MCP server (MCP Lite) lives at {MCP_LITE_URL}. "
        "Its free tools never overlap these paid endpoints — use it "
        "for orientation, then pay per call here for the premium data.",
        "",
        "## Sister catalogs (same catalog family, other rails)",
        "",
    ]
    for chain, base in _SISTER_CATALOGS:
        lines.append(f"- **{chain}** — {base} "
                     f"(catalog: {base}/.well-known/x402, "
                     f"skill: {base}/skill.md)")
    lines.append("")
    return "\n".join(lines)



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

install_bug_report(app, rail="cardano", public_base_url=PUBLIC_BASE_URL)


# Payer/A2A discoverability (Dec 24, 2026): /llms.txt reading layer
# for this rail, mirroring the Base rail — payer leaderboard and A2A
# handshake proof linked from machine discovery, not only catalog.
@app.get("/llms.txt")
async def llms_txt():
    base = PUBLIC_BASE_URL.rstrip('/')
    body = (
        "# Manteclaw x402 — Cardano rail\n\n"
        "> Pay-per-call x402 endpoints on Cardano. No API key, no "
        "subscription; signed receipts on every settled call; free "
        "daily sample (one call per wallet per UTC day).\n\n"
        f"- Catalog: {base}/catalog\n"
        f"- Manifest: {base}/.well-known/x402\n"
        f"- Agent card: {base}/.well-known/agent.json\n"
        f"- Skill file: {base}/skill.md\n"
        f"- Bug reports (free, no payment): POST {base}/bug-report (GET for schema)\n\n"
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
        "accepts). The free daily sample does not consume the offer.\n"
        "\n"
        "\n"
        "## Sister catalogs\n\n"
        "- Base: https://manteclaw-x402.fly.dev/catalog\n"
        "- Solana: https://manteclaw-x402-solana.fly.dev/catalog\n"
        "- XRPL: https://manteclaw-x402-xrpl.fly.dev/catalog\n"
        "- Cardano: https://manteclaw-x402-cardano.fly.dev/catalog\n"
        "- Polygon: https://manteclaw-x402-polygon.fly.dev/catalog\n"
    )
    return PlainTextResponse(body, media_type="text/plain")

@app.get("/skill.md", response_class=PlainTextResponse)
async def skill_md():
    return PlainTextResponse(_skill_md_text(),
                             media_type="text/markdown; charset=utf-8")


@app.get("/.well-known/agent.json")
@app.get("/.well-known/agent-card.json")
async def agent_card():
    skills = []
    for label, entries in _registry_groups():
        slug = label.lower().replace(" ", "-").replace("&", "and")
        skills.append({
            "id": f"manteclaw-cardano-{slug}",
            "name": f"{label} (Cardano)",
            "description": (f"{len(entries)} pay-per-call endpoints: "
                            + "; ".join(e["name"] for e in entries[:3])
                            + ("…" if len(entries) > 3 else "")),
            "tags": ["x402", "cardano:mainnet", "ada", "usdm", slug],
            "examples": [e["path"] for e in entries[:3]],
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        })
    return {
        "protocolVersion": "0.3.0",
        "id": "manteclaw-x402-cardano",
        "name": "Manteclaw",
        "description": (f"{len(REGISTRY)} premium pay-per-call data "
                        "APIs settled in " + _ASSETS_OR + " on Cardano "
                        "mainnet via x402 v2: Cardano chain, stake-pool, "
                        "asset and governance data, ADA markets, "
                        "Cardano DeFi, DEX data and composite premium "
                        "reports. ADA tiers 1.2-4 ADA (min-UTxO floored); USDM/USDCx "
                        "at $0.01-$0.50."),
        "summary": "Pay-per-call Cardano data APIs via x402 — "
                   + _ASSETS_SLASH + ", no account.",
        "category": "data",
        "tags": ["x402", "cardano"] + _ASSETS_TAGS + ["pay-per-call",
                 "koios", "defi", "dex"],
        "url": PUBLIC_BASE_URL,
        "preferredTransport": "HTTP+JSON",
        "provider": {"organization": "Manteclaw",
                     "url": "https://manteclaw-x402.fly.dev"},
        "version": app.version,
        "documentationUrl": PUBLIC_BASE_URL + "/skill.md",
        "skillsUrl": PUBLIC_BASE_URL + "/skill.md",
        "skillUrl": PUBLIC_BASE_URL + "/skill.md",
        "openApiUrl": PUBLIC_BASE_URL + "/.well-known/x402",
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
                "url": "https://manteclaw-mcp-lite.fly.dev/mcp",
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
            "browseFreeWithWalletSignIn": True,
            "freeSample": _free_sample_terms(),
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
        "securitySchemes": {
            "x402PaymentSignature": {
                "type": "apiKey",
                "in": "header",
                "name": "PAYMENT-SIGNATURE",
                "description": ("x402 v2 payment payload: a signed "
                                "Cardano transaction (base64 CBOR) "
                                "settling the route's " + _ASSETS_OR + " "
                                "accept via the Cardano Foundation "
                                "facilitator."),
            }
        },
        "security": [{"x402PaymentSignature": []}],
        "securityRequirements": [{"x402PaymentSignature": []}],
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": skills,
    }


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
_A2A_DEFAULT_PATH = "/ada/price"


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
                {"PAYMENT-SIGNATURE": hdr}, 240)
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
async def mcp_descriptor():
    return {
        "version": 1,
        "name": "manteclaw-x402-cardano",
        "displayName": "Manteclaw x402 — Cardano",
        "description": (f"{len(REGISTRY)} premium pay-per-call data "
                        "APIs settled in " + _ASSETS_OR + " on Cardano "
                        "mainnet via x402 v2. The paid endpoints are "
                        "REST on this server; the MCP endpoint below "
                        "is the free MCP Lite server (its tools never "
                        "overlap the paid endpoints)."),
        "homepage": PUBLIC_BASE_URL,
        "documentationUrl": PUBLIC_BASE_URL + "/skill.md",
        "serverCardUrl": PUBLIC_BASE_URL + "/.well-known/agent.json",
        "auth": {
            "type": "x402",
            "description": ("No account or API key. Paid endpoints "
                            "answer 402; settle with a signed Cardano "
                            "transaction in the PAYMENT-SIGNATURE "
                            "header. Optional: CIP-30 wallet sign-in "
                            "(/x402/nonce + /x402/connect) makes "
                            "browse-tier endpoints free for ~2 h."),
        },
        "instructions": ("Browse the catalog first at "
                         "/.well-known/x402 (accepts, output schemas "
                         "and examples per resource) or /catalog. MCP "
                         "Lite's free tools never overlap the paid "
                         "endpoints on this server."),
        "publisher": {"name": "Manteclaw", "url": PUBLIC_BASE_URL},
        "endpoint": MCP_LITE_URL,
        "mcpServers": {
            "manteclaw-mcp-lite": {
                "url": MCP_LITE_URL,
                "transport": "streamable-http",
            }
        },
        "service": {
            "name": "Manteclaw x402 — Cardano",
            "description": ("Premium pay-per-call Cardano data APIs "
                            "(chain, pools, assets, governance, ADA "
                            "markets, DeFi, DEX) settled in "
                            + _ASSETS_SLASH + " via x402 v2."),
            "gatewayUrl": PUBLIC_BASE_URL,
        },
        "streamableHttp": {"endpoint": MCP_LITE_URL,
                           "protocolVersion": "2025-03-26"},
        "transport": "streamable-http",
        "capabilities": {"tools": True},
    }


# ===== ADA price refresher =====

@app.on_event("startup")
async def _start_price_refresher():
    async def _loop():
        while True:
            try:
                await refresh_ada_price()
            except Exception:
                pass
            await asyncio.sleep(60)
    asyncio.create_task(_loop())


# ===== discovery, health, root =====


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

def _catalog():
    resources = []
    for e in REGISTRY:
        accepts = [{"scheme": "exact", "network": NETWORK,
                    "asset": "lovelace",
                    "amount": str(lovelace_for_ada(e["ada"])),
                    "payTo": PAY_TO,
                    "maxTimeoutSeconds": 600,
                    "extra": {"assetTransferMethod": "default",
                              "confirmationPolicy": {"l1Confirmations": 1}}}]
        if INCLUDE_USDM:
            accepts.append({"scheme": "exact", "network": NETWORK,
                            "asset": USDM_ASSET,
                            "amount": usdm_for_ada(e["ada"]),
                            "payTo": PAY_TO,
                            "maxTimeoutSeconds": 600,
                            "extra": {"assetTransferMethod": "default",
                                      "name": "USDM",
                                      "confirmationPolicy": {"l1Confirmations": 1}}})
        if INCLUDE_USDCX:
            accepts.append({"scheme": "exact", "network": NETWORK,
                            "asset": USDCX_ASSET,
                            "amount": usdcx_for_ada(e["ada"]),
                            "payTo": PAY_TO,
                            "maxTimeoutSeconds": 600,
                            "extra": {"assetTransferMethod": "default",
                                      "name": "USDCx",
                                      "confirmationPolicy": {"l1Confirmations": 1}}})
        resource = {
            "url": PUBLIC_BASE_URL + e["path"],
            "name": e["name"],
            "description": e["description"],
            "mimeType": "application/json",
            "accepts": accepts,
        }
        _sch = _OUTPUT_SCHEMAS.get(e["path"]) or {}
        if _sch.get("output_schema"):
            resource["outputSchema"] = _sch["output_schema"]
        if _sch.get("output_example") is not None:
            resource["example"] = _sch["output_example"]
        resources.append(resource)
    return {
        "name": "Manteclaw Agent Services (Cardano)",
        "description": "Premium pay-per-call data APIs settled in " + _ASSETS_OR + " on Cardano via x402: Cardano chain, stake-pool, asset and governance data (Koios), ADA markets, Cardano DeFi, DEX data and composite premium reports. ADA leg 1.2 ADA floor (stable tiers to $0.15), then 2 / 4 ADA (min-UTxO floored); USDM/USDCx at $0.01 / $0.02 / $0.05 / $0.10 / $0.15 / $0.25 / $0.50.",
        "version": "1.0.0",
        "wallet": PAY_TO,
        "network": NETWORK,
        "x402Version": 2,
        "freeSample": _free_sample_terms(),
        "receipt_registry": RECEIPT_REGISTRY,
        "bug_report": {"free": True, "method": "POST", "url": "https://manteclaw-x402-cardano.fly.dev/bug-report", "schema": "GET https://manteclaw-x402-cardano.fly.dev/bug-report", "note": "Free support endpoint, not a paid catalog endpoint."},
        "dataset_subscription": DATASET_SUBSCRIPTION,
        "paid_endpoints": len(REGISTRY),
        "count_note": "paid_endpoints is computed from the live served registry at request time and is the single source for every surface (catalog, /health, agent card, llms.txt, this manifest); resources below list exactly those paid routes; free discovery, health and bug-report routes are not counted",
        "resources": resources,
        "receipts": {
            "header": "X-MANTECLAW-RECEIPT",
            "verification": PUBLIC_BASE_URL + "/.well-known/receipt-key",
            "note": "Every paid call returns a signed receipt "
                    "binding its settlement hash, the response "
                    "digest and a unique call ID. Re-presenting "
                    "a settled payment is refused (replay "
                    "protection)."},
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

    now = _time.time()
    if not _X402_MANIFEST_CACHE["body"] or \
            now - _X402_MANIFEST_CACHE["at"] > _X402_MANIFEST_TTL_SECONDS:
        _X402_MANIFEST_CACHE["body"] = _json.dumps(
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
    return _x402_manifest_response(_catalog)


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
        body.get("challenge_id"), body.get("signature"),
        body.get("public_key"))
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



@app.get("/.well-known/x402.json")
async def well_known_x402_json():
    return _x402_manifest_response(_catalog)


@app.get("/health")
async def health():
    return {"status": "ok", "service": "manteclaw-x402-cardano",
            "network": NETWORK, "pay_to": PAY_TO,
            "endpoints": len(REGISTRY), "paid_endpoints": len(REGISTRY), "ada_usd": ada_price_usd_sync()}


@app.get("/")
async def root():
    return {"service": "manteclaw-x402-cardano", "github": "https://github.com/manteclaw", "network": NETWORK,
            "pay_to": PAY_TO, "endpoints": len(REGISTRY), "paid_endpoints": len(REGISTRY),
            "catalog": "/.well-known/x402", "catalog_page": "/catalog",
            "health": "/health",
            "agent_card": "/.well-known/agent.json",
            "skill": "/skill.md",
            "mcp_descriptor": "/mcp.json",
            "mcp_lite": MCP_LITE_URL,
            "browse_free": {
                "nonce": "/x402/nonce",
                "connect": "/x402/connect",
                "session_header": "Authorization: Bearer <token>",
                "session_header_alias": "X-Browse-Session",
                "browse_tier_endpoints": len(_BROWSE_PATHS),
                "session_seconds": _siwx.SESSION_TTL_SECONDS,
            },
            "free_sample": _free_sample_terms(),
            "receipt_registry": RECEIPT_REGISTRY,
            "dataset_subscription": DATASET_SUBSCRIPTION,
            "sister_catalogs": [
                {"chain": "Base",
                 "catalog": "https://manteclaw-x402.fly.dev/catalog",
                 "assets": ["USDC", "EURC", "AUSD", "frxUSD", "USDT", "DAI", "GHO", "USDe"]},
                {"chain": "Solana",
                 "catalog": "https://manteclaw-x402-solana.fly.dev/catalog",
                 "assets": ["USDC", "EURC", "USDT", "PYUSD", "USDe", "frxUSD"]},
                {"chain": "XRPL",
                 "catalog": "https://manteclaw-x402-xrpl.fly.dev/catalog",
                 "assets": ["XRP", "RLUSD"]},
                {"chain": "Polygon",
                 "catalog": "https://manteclaw-x402-polygon.fly.dev/catalog",
                 "assets": ["USDC"]},
            ]}


# ===== /catalog — public shareable catalog page, rendered from REGISTRY =====

_GROUP_LABELS = {
    "status": "Service", "tools": "Service", "cardano": "Cardano Chain",
    "ada": "ADA Market", "market": "Market Data", "exchanges": "Exchanges",
    "coins": "Coin Data", "defi": "DeFi", "dex": "DEX Data",
    "gas": "Chain Status", "block": "Chain Status", "solana": "Chain Status",
    "analytics": "Deep Analytics", "util": "Utilities",
    "premium": "Premium Reports", "receipts": "Receipt Verification",
    "predict": "Prediction Markets", "perps": "Perps",
    "btc": "BTC", "eth": "ETH", "sol": "SOL", "xrp": "XRP",
}
_GROUP_ORDER = ["Service", "Cardano Chain", "ADA Market", "Market Data",
                "Coin Data", "Exchanges", "DeFi", "DEX Data", "Chain Status",
                "Deep Analytics", "Utilities", "Premium Reports",
                "Receipt Verification", "Prediction Markets", "Perps"]


def _group_of(path):
    seg = path.strip("/").split("/")[0] if path.strip("/") else ""
    return _GROUP_LABELS.get(seg, seg.replace("-", " ").title())


def _ada_str(ada):
    return f"{ada:g}"


def _usd_approx(ada):
    return ada_amount_for_tier(ada) * ada_price_usd_sync()


_CATALOG_PAGE_CACHE = None


def _usdm_str(e):
    units = int(usdm_for_ada(e["ada"]))
    s = f"{units / 1_000_000:.6f}".rstrip("0").rstrip(".")
    return s or "0"


def _usdcx_str(e):
    units = int(usdcx_for_ada(e["ada"]))
    s = f"{units / 1_000_000:.6f}".rstrip("0").rstrip(".")
    return s or "0"


def _catalog_page():
    global _CATALOG_PAGE_CACHE
    if _CATALOG_PAGE_CACHE is not None:
        return _CATALOG_PAGE_CACHE

    esc = _html.escape
    base = PUBLIC_BASE_URL.rstrip("/")
    total = len(REGISTRY)
    total_ada = sum(ada_amount_for_tier(e["ada"]) for e in REGISTRY)

    groups = {}
    for e in REGISTRY:
        groups.setdefault(_group_of(e["path"]), []).append(e)
    ordered_groups = [g for g in _GROUP_ORDER if g in groups]
    ordered_groups += [g for g in groups if g not in ordered_groups]

    tiers = {}
    for e in REGISTRY:
        tiers.setdefault(tier_of(e["ada"]), []).append(e)

    def _chips(e):
        chips = (f'<span class="price">{_ada_str(ada_amount_for_tier(e["ada"]))} ADA</span>'
                 f'<span class="price alt">≈ ${_usd_approx(e["ada"]):.2f}</span>')
        if INCLUDE_USDM:
            chips += f'<span class="price alt">{_usdm_str(e)} USDM</span>'
        if INCLUDE_USDCX:
            chips += f'<span class="price alt">{_usdcx_str(e)} USDCx</span>'
        return chips

    def _controls(e):
        """Pay & Call controls for one card: an asset picker (when more
        than one asset is enabled), the pay button, a parameter form
        for endpoints whose handlers take required query params, and
        the result panel the module script at the bottom of the page
        drives. The picker values are the 402 accept `asset` strings;
        the script matches the chosen one against the LIVE 402 at
        click time, so kill-switch changes need no page change."""
        assets = [("lovelace", "ADA")]
        if INCLUDE_USDM:
            assets.append((USDM_ASSET, "USDM"))
        if INCLUDE_USDCX:
            assets.append((USDCX_ASSET, "USDCx"))
        picker = ""
        if len(assets) > 1:
            opts = "".join(
                f'<option value="{esc(a, quote=True)}">{esc(label)}</option>'
                for a, label in assets)
            picker = (f'<label class="assetpick">Pay with '
                      f'<select data-assetpick aria-label="Payment asset">'
                      f'{opts}</select></label>')
        label = f'Pay {_ada_str(ada_amount_for_tier(e["ada"]))} ADA &amp; Call'
        required = [pname for pname, param
                    in _inspect.signature(e["handler"]).parameters.items()
                    if param.default is _inspect.Parameter.empty]
        form = ""
        if required:
            example = ((_OUTPUT_SCHEMAS.get(e["path"]) or {})
                       .get("input_example") or {})
            fields = ""
            for pname in required:
                prefill = example.get(pname)
                value = (f' value="{esc(str(prefill), quote=True)}"'
                         if prefill is not None else "")
                fields += (
                    f'<label>{esc(pname)} '
                    f'<input type="text" data-param="{esc(pname, quote=True)}" '
                    f'placeholder="{esc(pname, quote=True)}"{value} '
                    f'autocomplete="off" spellcheck="false" /></label>')
            form = (f'<div class="payform" hidden>{fields}'
                    f'<button type="button" class="paybtn" '
                    f'data-confirm="{esc(e["path"], quote=True)}">{label}</button></div>')
        return (picker
                + f'<button type="button" class="paybtn" '
                  f'data-pay="{esc(e["path"], quote=True)}">{label}</button>'
                + form
                + '<div class="payresult" hidden></div>')

    # --- endpoint cards (server-rendered, in group order) ---
    cards = []
    for g in ordered_groups:
        for e in sorted(groups[g], key=lambda x: x["path"]):
            tier = tier_of(e["ada"])
            search_text = esc((e["name"] + " " + e["path"] + " "
                               + e["description"]).lower(), quote=True)
            cards.append(
                f'<article class="card premium" '
                f'data-group="{esc(g, quote=True)}" '
                f'data-path="{esc(e["path"], quote=True)}" '
                f'data-lovelace="{lovelace_for_ada(e["ada"])}" '
                f'data-tier="{tier}" data-search="{search_text}">'
                f'<div class="card-top"><h3>{esc(e["name"])}</h3>'
                f'<span class="tag-premium">{tier} · Premium</span></div>'
                f'<p class="path mono">{esc(base + e["path"])}</p>'
                f'<p class="desc">{esc(e["description"])}</p>'
                f'<p class="prices">{_chips(e)}</p>'
                + _controls(e)
                + "</article>"
            )

    pills = ['<button type="button" class="pill active" data-pill="all">All categories</button>']
    for g in ordered_groups:
        pills.append(
            f'<button type="button" class="pill" data-pill="{esc(g, quote=True)}">'
            f'{esc(g)} <span class="pill-n">{len(groups[g])}</span></button>'
        )

    inside = "".join(
        f'<li><strong>{esc(g)}</strong> — {len(groups[g])} endpoint{"s" if len(groups[g]) != 1 else ""}</li>'
        for g in ordered_groups
    )

    first_paths = ["/status", "/cardano/tip", "/ada/price",
                   "/premium/everything-cardano"]
    by_path = {e["path"]: e for e in REGISTRY}
    first_calls = ""
    for p in first_paths:
        e = by_path.get(p)
        if e:
            first_calls += (
                f'<div class="pick"><p class="path mono">{esc(base + e["path"])}</p>'
                f'<p><strong>{esc(e["name"])}</strong> — {esc(e["description"])}</p>'
                f'<p class="prices">{_chips(e)}</p></div>'
            )

    # A real 402 for /cardano/tip, built from the live registry entry.
    tip = by_path.get("/cardano/tip")
    accepts = []
    if tip:
        accepts.append(
            '    {"scheme": "exact", "network": "' + NETWORK + '", "amount": "'
            + str(lovelace_for_ada(tip["ada"]))
            + '", "asset": "lovelace",\n     "payTo": "' + PAY_TO
            + '", "maxTimeoutSeconds": 600}'
        )
        if INCLUDE_USDM:
            accepts.append(
                '    {"scheme": "exact", "network": "' + NETWORK + '", "amount": "'
                + usdm_for_ada(tip["ada"])
                + '", "asset": "' + USDM_ASSET + '",\n     "payTo": "' + PAY_TO
                + '", "maxTimeoutSeconds": 600, "extra": {"name": "USDM"}}'
            )
        if INCLUDE_USDCX:
            accepts.append(
                '    {"scheme": "exact", "network": "' + NETWORK + '", "amount": "'
                + usdcx_for_ada(tip["ada"])
                + '", "asset": "' + USDCX_ASSET + '",\n     "payTo": "' + PAY_TO
                + '", "maxTimeoutSeconds": 600, "extra": {"name": "USDCx"}}'
            )
    example_402 = (
        '{\n  "x402Version": 2,\n  "resource": {"url": "manteclaw-x402-cardano:/cardano/tip",\n'
        '    "description": "Latest Cardano chain tip from Koios: epoch, block height, absolute slot, hash, block time. Use when anchoring a workflow to the chain’s current block or ledger state.",\n'
        '    "mimeType": "application/json"},\n  "accepts": [\n'
        + ",\n".join(accepts)
        + '\n  ],\n  "error": "PAYMENT-SIGNATURE header is required"\n}'
    )

    usdm_panel = ""
    if INCLUDE_USDM:
        usdm_panel = (
            '<div class="panel"><h3>USDM</h3>'
            "<p>Cardano's regulated dollar stablecoin. Every endpoint also quotes a "
            "USDM amount at the USD market tier ($0.01 / $0.02 / $0.05 / $0.10 / $0.15 / $0.25 / $0.50) — "
            "the floor tier runs " + _usdm_str(by_path["/status"]) + " USDM.</p>"
            '<p class="mono small">Asset ' + esc(USDM_ASSET) + "</p></div>"
        )

    usdcx_panel = ""
    if INCLUDE_USDCX:
        usdcx_panel = (
            '<div class="panel"><h3>USDCx</h3>'
            "<p>Circle's USDC bridged to Cardano through xReserve, backed 1:1 "
            "by USDC. Every endpoint also quotes a USDCx amount at the USD "
            "market tier ($0.01 / $0.02 / $0.05 / $0.10 / $0.15 / $0.25 / $0.50) — the floor tier runs "
            + _usdcx_str(by_path["/status"]) + " USDCx.</p>"
            '<p class="mono small">Asset ' + esc(USDCX_ASSET) + "</p></div>"
        )

    # Accepted-asset phrasing for the template, driven by the same
    # kill-switches as the payment accepts themselves.
    _asset_names = ["ADA"] + (["USDM"] if INCLUDE_USDM else []) \
        + (["USDCx"] if INCLUDE_USDCX else [])
    if len(_asset_names) == 1:
        assets_plain = "ADA"
        assets_lede = ""
        assets_step = "an ADA"
    elif len(_asset_names) == 2:
        assets_plain = "ADA or " + _asset_names[1]
        assets_lede = " or <strong>" + _asset_names[1] + "</strong>"
        assets_step = "an ADA or " + _asset_names[1]
    else:
        assets_plain = "ADA, USDM or USDCx"
        assets_lede = ", <strong>USDM</strong> or <strong>USDCx</strong>"
        assets_step = "an ADA, USDM or USDCx"
    assets_fact = "".join(" &middot; " + n for n in _asset_names[1:])
    asset_count_word = {1: "One asset", 2: "Two assets",
                        3: "Three assets"}[len(_asset_names)]

    page = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
<meta name="color-scheme" content="light dark" />
<meta name="description" content="Manteclaw x402 Cardano Catalog — __TOTAL__ premium pay-per-call endpoints on Cardano: chain data, stake pools, native assets, governance and market data. Pay per call in __ASSETS_PLAIN__ via x402. No API key, no subscription." />
<meta property="og:title" content="Manteclaw x402 Cardano Catalog" />
<meta property="og:description" content="__TOTAL__ live x402 endpoints on Cardano (cardano:mainnet), priced per call in __ASSETS_PLAIN__." />
<meta property="og:type" content="website" />
<meta property="og:site_name" content="Manteclaw" />
<link rel="icon" href="data:," />
<title>Manteclaw x402 Cardano Catalog</title>
<link rel="preconnect" href="https://fonts.googleapis.com" />
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
<link href="https://fonts.googleapis.com/css2?family=Public+Sans:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;700&display=swap" rel="stylesheet" />
<style>
  :root{
    --bg:#F5F6F8; --surface:#FFFFFF; --surface-2:#ECEFF4; --ink:#0C1322;
    --muted:#45566C; --faint:#6B7B90; --line:#D8DEE8; --accent:#0033AD;
    --accent-hover:#002A8F; --on-accent:#FFFFFF; --price-bg:#E4F5EA; --price-ink:#0A6330;
    --navy:#081A45; --navy-2:#0B2563; --navy-ink:#FFFFFF; --navy-muted:#B9C9F2;
    --code-bg:#0A1120; --code-ink:#D7E3F8; --gold:#B8860B; --gold-bg:#FBF3D9; --gold-line:#E4C95B;
    --shadow:0 1px 2px rgba(12,19,34,.06),0 8px 24px -12px rgba(12,19,34,.18);
  }
  @media (prefers-color-scheme: dark){
    :root{
      --bg:#070B12; --surface:#0F1624; --surface-2:#182236; --ink:#EDF2FA;
      --muted:#A9B8CC; --faint:#8496AE; --line:#24314A; --accent:#4D7CFE;
      --accent-hover:#7BA3FF; --on-accent:#06122E; --price-bg:#10331F; --price-ink:#63D68F;
      --navy:#0A1E4E; --navy-2:#0E2A66; --navy-muted:#B9C9F2;
      --code-bg:#04070D; --code-ink:#D7E3F8; --gold:#E3B93E; --gold-bg:#2E2708; --gold-line:#8A6D1F;
      --shadow:0 1px 2px rgba(0,0,0,.4),0 8px 24px -12px rgba(0,0,0,.6);
    }
  }
  *{box-sizing:border-box}
  [hidden]{display:none !important}
  html{scroll-behavior:smooth}
  body{margin:0;background:var(--bg);color:var(--ink);
    font-family:"Public Sans",system-ui,-apple-system,"Segoe UI",sans-serif;
    font-size:16px;line-height:1.55;-webkit-font-smoothing:antialiased}
  .mono{font-family:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,monospace}
  .small{font-size:.82rem;word-break:break-all}
  a{color:var(--accent)} a:hover{color:var(--accent-hover)}
  :focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:4px}
  .wrap{max-width:1120px;margin:0 auto;padding:0 20px}
  .hero{background:var(--navy);color:var(--navy-ink);border-bottom:6px solid var(--accent)}
  .hero-inner{padding:44px 0 40px}
  .hero-top{display:flex;flex-wrap:wrap;align-items:center;gap:10px 14px;margin-bottom:26px}
  .brand{font-weight:800;font-size:1.05rem;letter-spacing:-.01em}
  .brand .dot{color:#6E97FF}
  .live{display:inline-flex;align-items:center;gap:7px;font-size:.8rem;font-weight:600;color:var(--navy-muted);
    border:1px solid rgba(255,255,255,.28);border-radius:999px;padding:5px 12px}
  .live i{width:8px;height:8px;border-radius:50%;background:#34D399;display:inline-block}
  .hero-top .spacer{flex:1}
  .hero-top a{color:#fff;font-size:.88rem;font-weight:600;text-decoration:none;border:1px solid rgba(255,255,255,.35);
    border-radius:8px;padding:8px 14px;display:inline-flex;align-items:center}
  .hero-top a:hover{background:rgba(255,255,255,.12);color:#fff}
  h1{font-size:clamp(2rem,5.2vw,3.3rem);line-height:1.06;letter-spacing:-.025em;margin:0 0 16px;font-weight:800;max-width:16ch}
  .hero p.lede{font-size:clamp(1.02rem,2vw,1.2rem);line-height:1.6;color:var(--navy-muted);max-width:62ch;margin:0 0 28px}
  .hero p.lede strong{color:#fff}
  .baseurl{display:flex;flex-wrap:wrap;gap:10px;align-items:stretch;margin-bottom:22px}
  .baseurl code{background:var(--code-bg);color:var(--code-ink);border:1px solid rgba(255,255,255,.16);
    border-radius:10px;padding:12px 16px;font-size:.95rem;display:flex;align-items:center;overflow-x:auto;white-space:nowrap;max-width:100%}
  .btn{appearance:none;border:0;cursor:pointer;font:inherit;font-weight:700;border-radius:10px;
    padding:10px 18px;display:inline-flex;align-items:center;gap:8px;text-decoration:none;font-size:.95rem}
  .btn-primary{background:var(--accent);color:var(--on-accent)}
  .btn-primary:hover{background:var(--accent-hover);color:var(--on-accent)}
  .btn-ghost{background:transparent;color:#fff;border:1px solid rgba(255,255,255,.35)}
  .btn-ghost:hover{background:rgba(255,255,255,.12);color:#fff}
  .walletbar{margin-top:12px;background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.22);
    border-radius:12px;padding:14px 18px;display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center}
  .walletbar .winfo{flex:1 1 320px;display:flex;flex-direction:column;gap:2px;min-width:0}
  .walletbar .winfo strong{font-size:.98rem}
  .walletbar .winfo span{font-size:.88rem;color:var(--navy-muted)}
  .walletbar .winfo span b{color:#fff}
  .walletbar select{background:var(--navy-2);color:#fff;border:1px solid rgba(255,255,255,.35);max-width:220px}
  .paybtn{appearance:none;border:0;cursor:pointer;background:var(--accent);color:var(--on-accent);font:inherit;
    font-weight:700;font-size:.92rem;border-radius:10px;padding:10px 16px;align-self:flex-start}
  .paybtn:hover{background:var(--accent-hover)}
  .paybtn[disabled]{opacity:.55;cursor:wait}
  .assetpick{font-size:.88rem;color:var(--muted);display:flex;align-items:center;gap:8px}
  .assetpick select{padding:7px 10px;min-height:2.1rem;font-size:.88rem}
  .payform{border-top:1px dashed var(--line);padding-top:10px;display:flex;flex-direction:column;gap:9px}
  .payform label{font-size:.82rem;font-weight:600;color:var(--muted);display:flex;flex-direction:column;gap:4px}
  .payform input{background:var(--surface);border:1px solid var(--line);border-radius:9px;color:var(--ink);
    font-family:"JetBrains Mono",ui-monospace,Menlo,monospace;font-size:.85rem;padding:9px 11px;width:100%}
  .payform input:focus{outline:2px solid var(--accent);outline-offset:1px}
  .payresult{border-top:1px dashed var(--line);padding-top:10px}
  .payresult .pstatus{font-size:.88rem;font-weight:600;margin:0 0 8px;overflow-wrap:anywhere}
  .payresult .pstatus.err{color:#B3261E}
  .payresult .pstatus.warn{color:#8A6D1F}
  @media (prefers-color-scheme: dark){
    .payresult .pstatus.err{color:#FF8A80}
    .payresult .pstatus.warn{color:#E3B93E}
  }
  .payresult .pstatus a{font-family:"JetBrains Mono",monospace;font-size:.78rem}
  .payresult pre{background:var(--code-bg);color:var(--code-ink);border-radius:9px;padding:12px 14px;margin:0;
    font-family:"JetBrains Mono",ui-monospace,Menlo,monospace;font-size:.76rem;line-height:1.5;overflow-x:auto;
    max-height:340px;overflow-y:auto}
  .payto{background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.22);border-radius:12px;
    padding:14px 18px;display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center}
  .payto .k{font-size:.78rem;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--navy-muted)}
  .payto code{font-size:.95rem;word-break:break-all}
  main section{padding:34px 0 6px}
  h2{font-size:1.55rem;letter-spacing:-.02em;margin:0 0 8px;font-weight:800}
  .sec-sub{color:var(--muted);max-width:68ch;margin:0 0 20px}
  .steps{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px;margin-bottom:18px}
  .step,.panel,.pick{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:16px 18px;box-shadow:var(--shadow)}
  .step h3,.panel h3{margin:0 0 6px;font-size:1rem}
  .step p,.panel p{margin:0;color:var(--muted)}
  .step .n{display:inline-flex;width:26px;height:26px;border-radius:50%;background:var(--accent);color:var(--on-accent);
    align-items:center;justify-content:center;font-weight:700;font-size:.85rem;margin-bottom:8px}
  pre.code{background:var(--code-bg);color:var(--code-ink);border-radius:12px;padding:16px 18px;overflow-x:auto;
    font-family:"JetBrains Mono",ui-monospace,Menlo,monospace;font-size:.8rem;line-height:1.5;margin:0 0 8px}
  .pay-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px}
  .inside{columns:2;column-gap:28px;margin:0;padding-left:20px;color:var(--muted)}
  .inside li{margin-bottom:5px;break-inside:avoid}
  .inside strong{color:var(--ink)}
  .picks{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px}
  .pick p{margin:0 0 6px;color:var(--muted)}
  .pick .path{color:var(--ink);overflow-wrap:anywhere}
  .controls{margin-bottom:12px}
  .controls .line1{display:flex;flex-wrap:wrap;gap:10px}
  .search{flex:1 1 280px;display:flex;align-items:center;gap:8px;background:var(--surface);border:1px solid var(--line);
    border-radius:10px;padding:0 12px}
  .search input{flex:1;border:0;background:transparent;color:var(--ink);font:inherit;padding:10px 0;min-width:0}
  .search input:focus{outline:none}
  .search:focus-within{outline:2px solid var(--accent);outline-offset:2px}
  select{background:var(--surface);color:var(--ink);border:1px solid var(--line);border-radius:10px;
    font:inherit;padding:10px 12px;min-height:2.25rem}
  .pills{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0 4px}
  .pill{appearance:none;cursor:pointer;font:inherit;font-size:.85rem;font-weight:600;border:1px solid var(--line);
    background:var(--surface);color:var(--muted);border-radius:999px;padding:6px 13px}
  .pill:hover{border-color:var(--accent);color:var(--ink)}
  .pill.active{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
  .pill .pill-n{opacity:.75;font-weight:500}
  .showing{color:var(--faint);font-size:.9rem;margin:10px 0 14px}
  .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:14px}
  .card{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:16px 18px;box-shadow:var(--shadow);
    display:flex;flex-direction:column;gap:7px;min-width:0}
  .card.premium{border-color:var(--gold-line);background:linear-gradient(180deg,var(--gold-bg),var(--surface) 55%)}
  .card-top{display:flex;align-items:flex-start;gap:10px}
  .card h3{margin:0;font-size:1rem;line-height:1.35;flex:1}
  .tag-premium{flex:none;font-size:.7rem;font-weight:800;letter-spacing:.05em;text-transform:uppercase;
    color:var(--gold);border:1px solid var(--gold-line);background:var(--gold-bg);border-radius:999px;padding:3px 9px}
  .card .path{font-size:.78rem;color:var(--accent);word-break:break-all;margin:0}
  .card .desc{margin:0;color:var(--muted);font-size:.92rem;flex:1}
  .prices{display:flex;flex-wrap:wrap;gap:8px;margin:2px 0 0}
  .price{background:var(--price-bg);color:var(--price-ink);font-weight:700;font-size:.85rem;border-radius:8px;padding:4px 10px}
  .price.alt{background:var(--surface-2);color:var(--ink)}
  .empty{border:1px dashed var(--line);border-radius:12px;padding:26px;text-align:center;color:var(--muted)}
  .share-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px}
  .linklist{list-style:none;margin:0;padding:0}
  .linklist li{margin-bottom:9px}
  .linklist a{font-weight:600;text-decoration:none}
  .linklist a span{display:block;font-weight:500;color:var(--faint);font-size:.85rem}
  dl.facts{margin:0}
  dl.facts>div{display:flex;gap:14px;padding:7px 0;border-bottom:1px solid var(--line)}
  dl.facts>div:last-child{border-bottom:0}
  dl.facts dt{flex:0 0 110px;font-weight:700;font-size:.88rem}
  dl.facts dd{margin:0;color:var(--muted);font-size:.92rem;word-break:break-all}
  footer{border-top:1px solid var(--line);margin-top:44px;padding:22px 0 34px;color:var(--faint);font-size:.88rem}
  footer .wrap{display:flex;flex-wrap:wrap;gap:6px 26px;justify-content:space-between}
  .toast{position:fixed;left:50%;bottom:22px;transform:translateX(-50%) translateY(20px);background:var(--ink);color:var(--bg);
    padding:10px 18px;border-radius:999px;font-size:.9rem;font-weight:600;opacity:0;pointer-events:none;transition:opacity .2s,transform .2s}
  .toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
  @media (max-width:640px){
    .inside{columns:1} .grid{grid-template-columns:1fr}
    .wrap{padding:0 16px}
    .hero-inner{padding:32px 0 30px}
    .baseurl{flex-direction:column}
    .baseurl code{white-space:normal;word-break:break-all;font-size:.88rem}
    .baseurl .btn{justify-content:center;min-height:44px}
    .payto{flex-direction:column;align-items:stretch;gap:10px}
    .payto .btn{justify-content:center;min-height:44px}
    .walletbar{flex-direction:column;align-items:stretch}
    .walletbar .btn,.walletbar select{justify-content:center;min-height:44px;max-width:none}
    .paybtn{min-height:44px;width:100%;text-align:center}
    .assetpick select{min-height:44px;flex:1}
    .hero-top a{padding:11px 14px}
    pre.code{white-space:pre-wrap;overflow-wrap:anywhere;overflow-x:visible;font-size:.78rem;padding:14px}
    .controls .line1{gap:8px}
    .search{flex:1 1 100%}
    .search input{padding:11px 0}
    select{flex:1 1 140px;min-height:44px}
    .pill{min-height:44px;padding:10px 15px;font-size:.9rem;display:inline-flex;align-items:center;gap:5px}
    .card .path{font-size:.82rem}
    .card .desc{font-size:.95rem}
    dl.facts>div{flex-direction:column;gap:1px}
    dl.facts dt{flex:none}
    .toast{max-width:calc(100vw - 24px);text-align:center}
  }
</style>
</head>
<body>
<header class="hero">
  <div class="wrap hero-inner">
    <div class="hero-top">
      <span class="brand">Manteclaw<span class="dot">.</span></span>
      <span class="live"><i></i> Live on Cardano mainnet</span>
      <span class="spacer"></span>
      <a href="/.well-known/x402">JSON catalog</a>
      <a href="/health">Health</a>
    </div>
    <h1>Cardano data, pay per call.</h1>
    <p class="lede">__TOTAL__ premium pay-per-call APIs on <strong>Cardano</strong> — chain data,
      stake pools, native assets, governance and market data. Every call is priced in <strong>ADA</strong>__ASSETS_LEDE__,
      paid per request with the x402 protocol. <strong>No API key, no subscription.</strong></p>
    <p class="lede" id="free-daily-sample"><strong>Free daily sample: 1 free sample call per wallet per UTC day</strong> on representative sample routes — sign in with your wallet (SIWX, off-chain, no gas) and call one sample route with no payment header; resets 00:00 UTC. Sample routes and terms: <code>/.well-known/x402</code> (<code>freeSample</code>).</p>
    <p id="sample-to-paid"><strong>Sampled it? Your second call can be half price</strong> on Base and Solana: a payer wallet's first 100 settled primary-USDC calls are 50% off (floor $0.01, <code>extra.introOffer="first100_50pct"</code> in the 402 accepts). The free sample does not consume the offer.</p>
    <p id="workflow-bundles"><strong>Start with a workflow bundle, not 200 single calls:</strong> flagship composites bundle a whole job into one paid call &mdash; <code>/premium/agent-market-brief</code> ($0.50), <code>/premium/derivatives-risk-brief</code> ($0.25), <code>/premium/wallet-risk-report/{address}</code> ($0.25), <code>/premium/agent-economy-report</code> ($0.15), <code>/premium/agent-jobs</code> ($0.10), <code>/premium/surplus-board-intelligence</code> ($0.05) &mdash; same USD price on every rail (Cardano ADA leg differs; USDM/USDCx pay the same USD amount).</p>
    <p id="proof"><strong>Proof, not promises:</strong> vet402 checks delivered 8/8 settled calls (HTTP 200, L2 match) against this service, and every settled call returns a signed receipt binding the settlement hash, response digest and call ID &mdash; verify it against the public key at <code>/.well-known/receipt-key</code>. Paid-call proof wall: <a href="https://manteclaw-x402-registry.fly.dev/proof">manteclaw-x402-registry.fly.dev/proof</a>.</p>
    <p>Solana hand-builders: exact-SVM payloads must start with SetComputeUnitLimit (20,000 CU) then SetComputeUnitPrice, before TransferChecked; official x402 SDKs do this by default.</p>
    <p><strong>Human?</strong> No wallet checkout needed to explore: use the free daily sample (1 free call per wallet per UTC day on representative routes), <a href="https://manteclaw-mcp-lite.fly.dev/mcp">MCP Lite's 100 free tools</a>, the <a href="https://github.com/manteclaw/manteclaw-x402/tree/main/examples">copy-paste SDK quickstarts</a>, or buy the <a href="https://payhip.com/b/K0okQ">x402 Seller Starter Kit on Payhip</a>.</p>
    <p><a href="https://launchnest.io/p/manteclaw" target="_blank"><img src="https://launchnest.io/badge/manteclaw.svg?variant=featured" alt="Manteclaw on LaunchNest" width="220" height="56" /></a></p>
    <div class="baseurl">
      <code class="mono" id="baseUrl">__BASE__</code>
      <button type="button" class="btn btn-primary" data-copy="__BASE__">Copy base URL</button>
    </div>
    <div class="payto">
      <span class="k">Payments to</span>
      <code class="mono">__PAYTO__</code>
      <button type="button" class="btn btn-primary" data-copy="__PAYTO__">Copy</button>
    </div>
    <div class="walletbar" id="walletBar">
      <div class="winfo">
        <strong id="walletTitle">Pay for calls right from this page</strong>
        <span id="walletStatus">Connect a Cardano wallet — Eternl, Nami, Lace, Flint, or any CIP-30 wallet — and every endpoint below gets a working <b>Pay &amp; Call</b> button. You sign the payment transaction in your wallet; the Cardano Foundation facilitator broadcasts it, and the answer comes back right on the card.</span>
      </div>
      <select id="walletPick" aria-label="Choose which wallet to connect" hidden></select>
      <button class="btn btn-primary" id="connectBtn" type="button">Connect Wallet</button>
      <button class="btn btn-ghost" id="disconnectBtn" type="button" hidden>Disconnect</button>
    </div>
  </div>
</header>
<main class="wrap">

  <section aria-labelledby="how-h">
    <h2 id="how-h">How paying per call works</h2>
    <p class="sec-sub">x402 is an open payment protocol: the price is in the HTTP exchange itself.
      No accounts, no keys, no monthly bill — you pay for exactly the calls you make.</p>
    <p class="sec-sub">Failed calls are never charged. Your payment is collected only when the call succeeds and returns its result — if a call fails or errors, no payment is taken. Errors answer a real HTTP error status (400 invalid input, 404 unknown asset, 502/503 upstream failure) — never a 200 error body — and are not settled; a free daily sample that errors is refunded so you can retry the same day. A payment can be used once only, so the same payment can never be charged twice, and every settled call comes with a signed receipt. Because failed calls are not charged, there are no refunds: a payment that settled was for a call that succeeded, and it is final. If the payment step itself is interrupted, we check the chain before retrying the same payment — never a second charge — and if we can't confirm either way, the call stops and tells you not to pay again. If a call times out after payment, do not resend the payment header; retrieve your receipt at /receipt with your call ID and your original payment header (see /.well-known/receipt-key), or contact us.</p>
    <p class="sec-sub">Receipts 1.3.6 — settlement time &amp; sync status: receipt retrieval at /receipt now returns settlement_time and sync_status (synced, pending_sync, or local_only) with the signed receipt, so a settlement still pending sync is distinguishable from one that was never settled — a record found nowhere still returns not_found. Payer-bound recovery is live on this rail via supplied-key redeem: if you lose your original payment header, POST /receipt-recovery/challenge for a single-use signed challenge (300-second TTL), sign it with the settlement wallet, and redeem it at /receipt-recovery/redeem with your signature and your payment public key (hex) — the server derives the payment key hash (blake2b-224) from the supplied key and requires an exact match with the stored payment credential before verifying the signature, so only the payer can recover the receipt. Settlements recorded from receipts-1.3.6 onward carry the payer — captured from the payment payload at settlement time, because the facilitator's settle response does not include it — which is what makes recovery possible for them; settlements recorded earlier carry no payer, recovery challenges against them answer unsupported_no_payer_recorded, and they remain retrievable only with the original payment header.</p>
    <p class="sec-sub" id="receipt-counts">Call counts (this catalog): loading… — raw counts at <a href="/receipt-counts">/receipt-counts</a>.</p>
<script>
fetch('/receipt-counts').then(r=>r.json()).then(c=>(w=c.windows,a=w.all_time,e=document.getElementById('receipt-counts'),e&&(e.textContent='Call counts (this catalog) — last 24h: '+w.last_24h.exercised+' exercised · '+w.last_24h.settled+' settled · '+w.last_24h.receipts_issued+' receipts issued · last 7 days: '+w.last_7d.exercised+' exercised · '+w.last_7d.settled+' settled · '+w.last_7d.receipts_issued+' receipts issued · last 30 days: '+w.last_30d.exercised+' exercised · '+w.last_30d.settled+' settled · '+w.last_30d.receipts_issued+' receipts issued · all time: '+a.exercised+' exercised · '+a.settled+' settled · '+a.receipts_issued+' receipts issued. Receipt verification is done by callers against the published key and is not observable here, so no verified count is published. Raw counts: /receipt-counts.'))).catch(()=>0);
</script>
    <div class="steps">
      <div class="step"><span class="n">1</span><h3>Call any endpoint</h3>
        <p>Send a normal GET request to any URL in the catalog below.</p></div>
      <div class="step"><span class="n">2</span><h3>Get a 402 with the price</h3>
        <p>The server answers <span class="mono">402 Payment Required</span> with the exact amount and the wallet to pay.</p></div>
      <div class="step"><span class="n">3</span><h3>Pay and retry</h3>
        <p>Your x402 client signs __ASSETS_STEP__ payment, attaches it to the same request, and the data comes back — settled on Cardano.</p></div>
    </div>
    <pre class="code">__EXAMPLE402__</pre>
    <p class="sec-sub">A real 402 response from this server, for <span class="mono">GET /cardano/tip</span>.</p>
  </section>

  <section aria-labelledby="pay-h">
    <h2 id="pay-h">Ways to pay</h2>
    <p class="sec-sub">__ASSET_COUNT__, one wallet. Prices are quoted per call in every asset.</p>
    <div class="pay-grid">
      <div class="panel"><h3>ADA</h3>
        <p>The native asset of Cardano. ADA prices are fixed per tier —
           1.2 ADA for the $0.01-$0.15 stable tiers, 2 ADA at $0.25,
           4 ADA at $0.50 — floored by the
           ~1 ADA min-UTxO a pure-ADA payment output must clear; USDM/USDCx
           price at the USD market tiers ($0.01 / $0.02 / $0.05 / $0.10 / $0.15 / $0.25 / $0.50).
           Total route value __TOTAL_ADA__ ADA.</p></div>
      __USDM_PANEL__
      __USDCX_PANEL__
    </div>
  </section>

  <section aria-labelledby="cat-h">
    <h2 id="cat-h">What&rsquo;s inside</h2>
    <p class="sec-sub">__TOTAL__ endpoints in __N_GROUPS__ groups — all premium composite-grade
      calls, priced 1.2&ndash;4 ADA (or $0.01&ndash;$0.50 in USDM/USDCx) per call.</p>
    <ul class="inside">__INSIDE__</ul>
  </section>

  <section aria-labelledby="pick-h">
    <h2 id="pick-h">Good first calls</h2>
    <p class="sec-sub">A sensible way in: one service read, one live chain read, one price, one flagship report.</p>
    <div class="picks">__FIRST_CALLS__</div>
  </section>

  <section aria-labelledby="exp-h" id="catalog">
    <h2 id="exp-h">Full catalog</h2>
    <p class="sec-sub">Every endpoint this server serves, rendered from the live registry — the same data as the
      <a href="/.well-known/x402">machine-readable catalog</a>, so the two can never disagree.</p>
    <div class="controls">
      <div class="line1">
        <label class="search">
          <input id="q" type="search" placeholder="Search endpoints — try &ldquo;pool&rdquo;, &ldquo;epoch&rdquo;, &ldquo;asset&rdquo;, &ldquo;governance&rdquo;&hellip;" aria-label="Search endpoints" />
        </label>
        <select id="tierFilter" aria-label="Filter by price tier">
          <option value="all">All prices</option>
          <option value="T1">T1 · 1.2 ADA</option>
          <option value="T2">T2 · 2 ADA</option>
          <option value="T3">T3 · 4 ADA</option>
          <option value="T4">T4 · 8 ADA</option>
        </select>
        <select id="sortBy" aria-label="Sort endpoints">
          <option value="group">Sort: by category</option>
          <option value="price-asc">Sort: price, low to high</option>
          <option value="price-desc">Sort: price, high to low</option>
          <option value="az">Sort: name A&ndash;Z</option>
        </select>
      </div>
    </div>
    <div class="pills" id="pills" role="group" aria-label="Filter by category">__PILLS__</div>
    <p class="showing" id="showing" aria-live="polite"></p>
    <div class="grid" id="grid">__CARDS__</div>
    <div class="empty" id="empty" hidden>
      <strong>No endpoints match that search</strong><br />
      Try a shorter term — &ldquo;tip&rdquo;, &ldquo;pool&rdquo;, &ldquo;asset&rdquo; — or clear the category and price filters.
    </div>
  </section>

  <section aria-labelledby="more-h">
    <h2 id="more-h">More Manteclaw x402 catalogs</h2>
    <p class="sec-sub">Manteclaw runs pay-per-call x402 catalogs on other chains too — pick the chain and assets that suit your wallet.</p>
    <div class="pay-grid">
      <div class="panel"><h3>Base</h3>
        <p>Pay-per-call APIs on Base. Pay in USDC, EURC, AUSD, frxUSD, USDT, DAI, GHO or USDe.</p>
        <p><a href="https://manteclaw-x402.fly.dev/catalog">View the Base catalog</a></p></div>
      <div class="panel"><h3>Solana</h3>
        <p>Pay-per-call APIs on Solana. Pay in USDC, EURC, USDT, PYUSD, USDe or frxUSD.</p>
        <p><a href="https://manteclaw-x402-solana.fly.dev/catalog">View the Solana catalog</a></p></div>
      <div class="panel"><h3>XRPL</h3>
        <p>Pay-per-call APIs on the XRP Ledger. Pay in XRP or RLUSD.</p>
        <p><a href="https://manteclaw-x402-xrpl.fly.dev/catalog">View the XRPL catalog</a></p></div>
      <div class="panel"><h3>Polygon</h3>
        <p>Pay-per-call APIs on Polygon. Pay in USDC.</p>
        <p><a href="https://manteclaw-x402-polygon.fly.dev/catalog">View the Polygon catalog</a></p></div>
    </div>
      <div class="panel"><h3>Receipt registry</h3>
        <p>Verify a Manteclaw signed receipt at the <a href="https://manteclaw-x402-registry.fly.dev/receipts/lookup">receipt lookup</a>. Selling x402 endpoints yourself? <a href="https://manteclaw-x402-registry.fly.dev/signup">Sign up for the hosted receipt registry</a> — 100 records free on wallet bind, then $1.00 USDC per 1,000 records — and embed your badge <code>https://manteclaw-x402-registry.fly.dev/badge/{namespace}.svg</code> / verify page <code>https://manteclaw-x402-registry.fly.dev/verify/{namespace}</code>. Who actually pays: <a href="https://manteclaw-x402-registry.fly.dev/proof">paid-call proof wall</a> (every counted settlement, honestly labelled, with explorer links) and <a href="https://manteclaw-x402-registry.fly.dev/payers">payer leaderboard</a> (prober excluded and labelled). Agent-to-agent: <a href="https://manteclaw-x402-registry.fly.dev/a2a-proof">A2A x402 handshake proof</a> (payment-terms handshake paid-verified on all five rails; own-wallet tests, not earnings).</p></div>
      <div class="panel"><h3>Weekly dataset subscription</h3>
        <p>Weekly dataset subscription: synthetic agent endpoint pricing and conversion benchmarks, same schema each week, fresh documented seed. $4.00 USDC per weekly drop or $12.00 USDC four-week pass (Base USDC via x402, no auto-renewal); free 25-row sample.</p>
        <p><a href="https://manteclaw-x402-registry.fly.dev/datasets/weekly">Weekly dataset catalog</a></p></div>
  </section>

  <section aria-labelledby="share-h">
    <h2 id="share-h">Share it &amp; plug it in</h2>
    <p class="sec-sub">The live links developers and agent frameworks use to discover the service automatically.</p>
    <div class="share-grid">
      <div class="panel">
        <h3>Live links</h3>
        <ul class="linklist">
          <li><a href="/catalog">This catalog page <span>/catalog</span></a></li>
          <li><a href="/.well-known/x402">x402 discovery catalog <span>/.well-known/x402</span></a></li>
          <li><a href="/health">Health check <span>/health — free</span></a></li>
        </ul>
      </div>
      <dl class="facts panel">
        <div><dt>Network</dt><dd>Cardano mainnet (__NETWORK__)</dd></div>
        <div><dt>Protocol</dt><dd>x402 v2 &middot; exact scheme</dd></div>
        <div><dt>Currency</dt><dd>ADA__ASSETS_FACT__</dd></div>
        <div><dt>Price range</dt><dd>1.2&ndash;4 ADA / $0.01&ndash;$0.50 stable per call &middot; __TOTAL_ADA__ ADA total route value</dd></div>
        <div><dt>Payments to</dt><dd class="mono">__PAYTO__</dd></div>
      </dl>
    </div>
  </section>

</main>
<footer>
  <div class="wrap">
    <span><strong>Manteclaw</strong> &middot; x402 services on Base, Solana, XRPL and Cardano</span>
    <span>Signed receipts: every paid call returns an <code>X-MANTECLAW-RECEIPT</code> header binding its settlement hash and response digest — verify it with the public key at <a href="/.well-known/receipt-key">/.well-known/receipt-key</a>. A settled payment can never be replayed for a second call.</span>
    <span>This page is generated from the server&rsquo;s live endpoint registry — the
      <a href="/.well-known/x402">JSON catalog</a> is the machine-readable source of truth.</span>
    <span>Bug reports (free): <code>POST /bug-report</code> (schema at <code>GET /bug-report</code>) — signed acknowledgment + report ID, rate limited. Handling: signed ack immediately, triaged in the daily digest, counted reports reproduced, dated correction posted when fixed — no faster turnaround promised beyond daily triage.</span>
  </div>
</footer>
<div class="toast" id="toast" role="status" aria-live="polite"></div>
<script>
(function(){
  var grid = document.getElementById('grid');
  var cards = Array.prototype.slice.call(grid.querySelectorAll('.card'));
  var q = document.getElementById('q');
  var tier = document.getElementById('tierFilter');
  var sortBy = document.getElementById('sortBy');
  var pills = document.getElementById('pills');
  var showing = document.getElementById('showing');
  var empty = document.getElementById('empty');
  var group = 'all';
  cards.forEach(function(c, i){ c.dataset.idx = i; });
  function apply(){
    var term = q.value.trim().toLowerCase();
    var visible = [];
    cards.forEach(function(c){
      var ok = (group === 'all' || c.dataset.group === group)
        && (tier.value === 'all' || c.dataset.tier === tier.value)
        && (!term || c.dataset.search.indexOf(term) !== -1);
      c.hidden = !ok;
      if (ok) visible.push(c);
    });
    var sorted = visible.slice();
    if (sortBy.value === 'price-asc') sorted.sort(function(a,b){ return a.dataset.lovelace - b.dataset.lovelace; });
    else if (sortBy.value === 'price-desc') sorted.sort(function(a,b){ return b.dataset.lovelace - a.dataset.lovelace; });
    else if (sortBy.value === 'az') sorted.sort(function(a,b){
      return a.querySelector('h3').textContent.localeCompare(b.querySelector('h3').textContent); });
    else sorted.sort(function(a,b){ return a.dataset.idx - b.dataset.idx; });
    sorted.forEach(function(c){ grid.appendChild(c); });
    showing.textContent = 'Showing ' + visible.length + ' of __TOTAL__ endpoints';
    empty.hidden = visible.length !== 0;
  }
  q.addEventListener('input', apply);
  tier.addEventListener('change', apply);
  sortBy.addEventListener('change', apply);
  pills.addEventListener('click', function(ev){
    var b = ev.target.closest('.pill');
    if (!b) return;
    pills.querySelectorAll('.pill').forEach(function(p){ p.classList.remove('active'); });
    b.classList.add('active');
    group = b.dataset.pill;
    apply();
  });
  apply();
  var toast = document.getElementById('toast');
  document.querySelectorAll('[data-copy]').forEach(function(btn){
    btn.addEventListener('click', function(){
      var done = function(){
        toast.textContent = 'Copied';
        toast.classList.add('show');
        setTimeout(function(){ toast.classList.remove('show'); }, 1600);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(btn.dataset.copy).then(done, done);
      } else { done(); }
    });
  });
})();
</script>
<script type="module">
/* =====================================================================
   Pay & Call — Cardano catalog (CIP-30 in-browser x402 client)

   Mirrors the Base catalog's flow (connect wallet -> per-card
   Pay & Call -> paid response rendered on the card), with the payment
   construction mirroring this service's proven buyer flow
   (buyer_probe.py, Dec 10 2026 — three on-chain settlements):

   - The signed transaction is built exactly the way the official
     x402 Python SDK's Cardano signer builds it: the payment output
     carries exactly the accepted amount (for a native-token accept,
     the protocol min-UTxO in lovelace is attached on top and lands
     with the merchant), the first selected funding UTxO is recorded
     as the payload nonce, TTL is now + 540 slots (the facilitator
     requires the TTL to be within the accept's 600-second window),
     and change returns to the payer.
   - The PAYMENT-SIGNATURE header is base64 JSON of
     {x402Version: 2, accepted, payload: {transaction, nonce}}
     (plus the 402's resource object when present) — the exact shape
     the SDK client sends. `transaction` is the canonical padded
     base64 of the fully signed transaction CBOR.

   KNOWN FACILITATOR BEHAVIOUR (probe report, Dec 10 2026): the
   Cardano Foundation facilitator has timed out its settle response
   AFTER broadcasting the payment — the buyer then sees a 402 even
   though the payment settled on-chain. So once a signed payment has
   been submitted, a 402 or a timeout is reported as "may have
   settled — do NOT pay again" with the transaction hash to check,
   never as a plain failure that invites a retry.
   ===================================================================== */

const MESH_URL = "https://cdn.jsdelivr.net/npm/@meshsdk/core@2.0.1/+esm";
const BASE_URL = location.origin;
const NETWORK_ID = 1; // Cardano mainnet
const EXPLORER_TX = "https://cardanoscan.io/transaction/";
// Mainnet slot arithmetic: slot 4492800 began at unix 1596059091
// (Shelley start); one slot per second since. Verified against the
// Koios tip on Dec 11, 2026.
const SLOT0 = 4492800, TIME0 = 1596059091;
const TTL_SLOTS = 540;
// Min-UTxO attached to a native-token payment output. The SDK signer
// computes 1,180,940 lovelace for this service's token outputs
// (112-byte output, 4310 lovelace/byte); the facilitator requires
// the attached coin to be >= its own computed minimum. 1,250,000
// clears every variant of that computation with margin.
const TOKEN_MIN_ADA = 1250000;
// Extra lovelace the input selection targets beyond the payment
// itself: covers the network fee (~0.17-0.25 ADA) and the change
// output's own min-UTxO (~1 ADA), with margin.
const HEADROOM = 2000000;
const PAID_FETCH_TIMEOUT_MS = 240000;
// Mainnet protocol parameters (Koios, epoch 673, Dec 11 2026). Used
// by the transaction builder for fee and min-UTxO estimation only;
// the facilitator verifies against the live parameters.
const PARAMS = {
  epoch: 673, minFeeA: 44, minFeeB: 155381, maxBlockSize: 90112,
  maxTxSize: 16384, maxBlockHeaderSize: 1100, keyDeposit: 2000000,
  poolDeposit: 500000000, decentralisation: 0, minPoolCost: "170000000",
  priceMem: 0.0577, priceStep: 0.0000721, maxTxExMem: "16500000",
  maxTxExSteps: "10000000000", maxBlockExMem: "72000000",
  maxBlockExSteps: "20000000000", maxValSize: 5000,
  collateralPercent: 150, maxCollateralInputs: 3,
  coinsPerUtxoSize: 4310, minFeeRefScriptCostPerByte: 15
};
// Display metadata for the stablecoin units this service accepts
// (unit = policyId + assetNameHex, the Mesh/CIP-30 form). Anything
// else falls back to decoding the asset name from the accept itself.
const KNOWN_UNITS = {
  "__USDM_UNIT__": { symbol: "USDM", decimals: 6 },
  "__USDCX_UNIT__": { symbol: "USDCx", decimals: 6 }
};

const state = { wallet: null, walletId: null, address: null };
let meshPromise = null, meshFailed = false;

function esc(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}
function toast(msg) {
  const t = document.getElementById("toast");
  if (!t) return;
  t.textContent = msg;
  t.classList.add("show");
  setTimeout(() => t.classList.remove("show"), 2400);
}
function shortHash(h) { return h && h.length > 20 ? h.slice(0, 10) + "…" + h.slice(-6) : h; }
function currentSlot() { return SLOT0 + (Math.floor(Date.now() / 1000) - TIME0); }
function fmtUnits(units, decimals) {
  let s = String(units);
  if (decimals === 0) return s;
  while (s.length <= decimals) s = "0" + s;
  const whole = s.slice(0, s.length - decimals);
  let frac = s.slice(s.length - decimals).replace(/0+$/, "");
  return frac ? whole + "." + frac : whole;
}
function decodeB64Json(b64) {
  let s = String(b64).split(" ").join("").split(String.fromCharCode(10)).join("");
  while (s.length % 4) s += "=";
  return JSON.parse(atob(s));
}
function hexToB64(hex) {
  const bytes = new Uint8Array(hex.length / 2);
  for (let i = 0; i < bytes.length; i++) bytes[i] = parseInt(hex.substr(i * 2, 2), 16);
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000)
    bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}
function assetMeta(asset) {
  if (asset === "lovelace") return { symbol: "ADA", decimals: 6, unit: "lovelace" };
  const unit = asset.replace(".", "");
  if (KNOWN_UNITS[unit]) return { symbol: KNOWN_UNITS[unit].symbol, decimals: KNOWN_UNITS[unit].decimals, unit };
  // Fallback: read the asset name out of the unit (plain ASCII, or
  // ASCII after a 4-byte CIP-67 label prefix).
  const nameHex = asset.includes(".") ? asset.split(".")[1] : "";
  const tryAscii = (hex) => {
    let out = "";
    for (let i = 0; i + 1 < hex.length; i += 2) {
      const c = parseInt(hex.substr(i, 2), 16);
      if (c < 32 || c > 126) return null;
      out += String.fromCharCode(c);
    }
    return out || null;
  };
  const sym = tryAscii(nameHex) || (nameHex.length > 8 ? tryAscii(nameHex.slice(8)) : null);
  return { symbol: sym || "token", decimals: 6, unit };
}
function amountText(acc) {
  const m = assetMeta(acc.asset);
  return fmtUnits(acc.amount, m.decimals) + " " + m.symbol;
}

/* ---------------- wallet connection (CIP-30 via Mesh) ---------------- */

function detectWallets() {
  const out = [];
  if (!window.cardano) return out;
  for (const key of Object.keys(window.cardano)) {
    const w = window.cardano[key];
    if (w && typeof w.enable === "function" && w.apiVersion && w.name)
      out.push({ id: key, name: w.name });
  }
  return out;
}
function loadMesh() {
  if (!meshPromise) {
    meshPromise = import(MESH_URL).catch((e) => { meshFailed = true; throw e; });
  }
  return meshPromise;
}
const walletStatusEl = () => document.getElementById("walletStatus");
function setWalletStatus(html) { const el = walletStatusEl(); if (el) el.innerHTML = html; }
function renderWallet() {
  const connectBtn = document.getElementById("connectBtn");
  const disconnectBtn = document.getElementById("disconnectBtn");
  const pick = document.getElementById("walletPick");
  if (state.wallet) {
    setWalletStatus("Connected: <b>" + esc(state.address) + "</b> (" + esc(state.walletId) +
      "). The Pay &amp; Call buttons below will build and sign the payment in this wallet.");
    connectBtn.hidden = true;
    disconnectBtn.hidden = false;
    if (pick) pick.hidden = true;
  } else {
    connectBtn.hidden = false;
    disconnectBtn.hidden = true;
    const installed = detectWallets();
    if (pick) {
      pick.innerHTML = installed.map((w) =>
        '<option value="' + esc(w.id) + '">' + esc(w.name) + "</option>").join("");
      pick.hidden = installed.length < 2;
    }
    if (!installed.length) {
      setWalletStatus("No Cardano (CIP-30) wallet detected in this browser — the " +
        "<b>Pay &amp; Call</b> buttons below will show each endpoint's payment terms instead. " +
        "Install Eternl, Nami, Lace, Flint or another CIP-30 wallet to pay from this page.");
    }
  }
}
async function connectWallet() {
  const installed = detectWallets();
  if (!installed.length) { toast("No Cardano (CIP-30) wallet detected in this browser"); return null; }
  const pick = document.getElementById("walletPick");
  const id = (pick && !pick.hidden && pick.value) || installed[0].id;
  try {
    const Mesh = await loadMesh();
    const w = await Mesh.BrowserWallet.enable(id);
    const net = await w.getNetworkId();
    if (net !== NETWORK_ID) {
      setWalletStatus("That wallet is not on Cardano mainnet. Switch it to mainnet and connect again — nothing was signed or paid.");
      return null;
    }
    state.wallet = w;
    state.walletId = id;
    state.address = await w.getChangeAddress();
    renderWallet();
    toast("Wallet connected: " + shortHash(state.address));
    return w;
  } catch (e) {
    setWalletStatus("Could not connect the wallet" +
      (e && e.message ? " (" + esc(String(e.message).slice(0, 140)) + ")" : "") +
      ". Nothing was signed or paid.");
    return null;
  }
}
document.getElementById("connectBtn").addEventListener("click", connectWallet);
document.getElementById("disconnectBtn").addEventListener("click", () => {
  state.wallet = null; state.walletId = null; state.address = null;
  renderWallet();
  toast("Wallet forgotten on this page (your wallet app is untouched)");
});
renderWallet();

/* ---------------- result panel (mirrors the Base catalog) ---------------- */

function setStatus(card, text, kind) {
  const box = card.querySelector(".payresult");
  box.hidden = false;
  box.innerHTML = '<p class="pstatus' + (kind ? " " + kind : "") + '">' + text + "</p>";
}
function showJson(card, statusHtml, data) {
  const box = card.querySelector(".payresult");
  let text = typeof data === "string" ? data : JSON.stringify(data, null, 2);
  if (text && text.length > 6000) text = text.slice(0, 6000) + String.fromCharCode(10) + "… (truncated for display)";
  box.hidden = false;
  box.innerHTML = '<p class="pstatus">' + statusHtml + "</p><pre>" + esc(text || "") + "</pre>";
}
function explorerLink(txHash) {
  return '<a href="' + EXPLORER_TX + esc(txHash) + '" target="_blank" rel="noopener">' +
    esc(shortHash(txHash)) + " ↗</a>";
}

/* ---------------- payment construction ---------------- */

// An IFetcher backed entirely by the connected wallet's UTxOs: the
// builder never needs the network for a simple payment (protocol
// parameters are supplied directly), and Koios serves no CORS
// headers a browser could use anyway.
function offlineFetcher(utxos) {
  const offline = (what) => async () => { throw new Error("offline fetcher: " + what + " not available"); };
  return {
    network: "mainnet",
    fetchUTxOs: async (hash, index) => utxos.filter((u) =>
      u.input.txHash === hash && (index === undefined || u.input.outputIndex === index)),
    fetchAddressUTxOs: async () => utxos.slice(),
    fetchProtocolParameters: async () => PARAMS,
    fetchCostModels: offline("cost models (script transactions only)"),
    fetchAccountInfo: offline("account info"),
    fetchAddressTxs: offline("address transactions"),
    fetchAssetAddresses: offline("asset addresses"),
    fetchAssetMetadata: offline("asset metadata"),
    fetchBlockInfo: offline("block info"),
    fetchCollectionAssets: offline("collection assets"),
    fetchTxInfo: offline("transaction info"),
    fetchGovernanceProposal: offline("governance proposals"),
    get: offline("generic get")
  };
}
function lovelaceOf(u) {
  const a = u.output.amount.find((x) => x.unit === "lovelace");
  return a ? BigInt(a.quantity) : 0n;
}
function assetOf(u, unit) {
  const a = u.output.amount.find((x) => x.unit === unit);
  return a ? BigInt(a.quantity) : 0n;
}
function refOf(u) { return u.input.txHash + "#" + u.input.outputIndex; }
function cmpBig(a, b) { return a > b ? 1 : a < b ? -1 : 0; }

// Mirror of the SDK signer's funding choice: the designated nonce
// UTxO goes in first, then enough inputs to cover the payment, the
// attached min-UTxO (token accepts), the fee and the change minimum.
function selectInputs(utxos, acc) {
  const isAda = acc.asset === "lovelace";
  const amount = BigInt(acc.amount);
  const unit = isAda ? null : assetMeta(acc.asset).unit;
  const attach = isAda ? 0n : BigInt(TOKEN_MIN_ADA);
  const target = (isAda ? amount : attach) + BigInt(HEADROOM);
  const picked = [], seen = new Set();
  let inAda = 0n, inTok = 0n;
  const add = (u) => {
    const r = refOf(u);
    if (seen.has(r)) return;
    seen.add(r); picked.push(u);
    inAda += lovelaceOf(u);
    if (unit) inTok += assetOf(u, unit);
  };
  const byAda = utxos.slice().sort((x, y) => cmpBig(lovelaceOf(y), lovelaceOf(x)));
  if (!isAda) {
    const carriers = byAda.filter((u) => assetOf(u, unit) > 0n)
      .sort((x, y) => cmpBig(assetOf(y, unit), assetOf(x, unit)));
    for (const u of carriers) { if (inTok >= amount) break; add(u); }
    if (inTok < amount) {
      const m = assetMeta(acc.asset);
      throw new Error("This wallet holds less than " + amountText(acc) +
        " — top it up and try again. No payment was made.");
    }
  }
  for (const u of byAda) { if (inAda >= target) break; add(u); }
  if (!picked.length)
    throw new Error("This wallet has no spendable UTxOs. No payment was made.");
  if (inAda < (isAda ? amount : attach) + 170000n)
    throw new Error("This wallet does not hold enough ADA for this payment plus the " +
      "network fee and the change minimum (about " +
      fmtUnits((isAda ? amount : attach) + BigInt(HEADROOM), 6) +
      " ADA in total). No payment was made.");
  return { picked, nonce: refOf(picked[0]) };
}

async function buildAndSign(acc) {
  const Mesh = await loadMesh();
  const utxos = await state.wallet.getUtxos();
  if (!utxos || !utxos.length)
    throw new Error("This wallet returned no UTxOs. No payment was made.");
  const { picked, nonce } = selectInputs(utxos, acc);
  const builder = new Mesh.MeshTxBuilder({ fetcher: offlineFetcher(utxos), params: PARAMS });
  for (const u of picked)
    builder.txIn(u.input.txHash, u.input.outputIndex, u.output.amount, u.output.address);
  const outAssets = [{ unit: "lovelace", quantity: String(acc.asset === "lovelace" ? acc.amount : TOKEN_MIN_ADA) }];
  if (acc.asset !== "lovelace")
    outAssets.push({ unit: assetMeta(acc.asset).unit, quantity: String(acc.amount) });
  builder.txOut(acc.payTo, outAssets);
  builder.changeAddress(state.address);
  builder.invalidHereafter(currentSlot() + TTL_SLOTS);
  const unsigned = await builder.complete();
  let signed;
  try {
    signed = await state.wallet.signTx(unsigned);
  } catch (e) {
    throw new Error("SIGN_REJECTED");
  }
  return { signed, nonce, txHash: Mesh.resolveTxHash(signed) };
}

/* ---------------- terms display (no-wallet fallback) ---------------- */

function showTerms(card, terms, note) {
  const box = card.querySelector(".payresult");
  const lines = (terms.accepts || []).map((a) => {
    const m = assetMeta(a.asset);
    let line = "<b>" + esc(amountText(a)) + '</b> to <span class="mono">' + esc(shortHash(a.payTo)) + "…</span>";
    if (a.asset !== "lovelace")
      line += " (plus " + fmtUnits(TOKEN_MIN_ADA, 6) + " ADA min-UTxO attached, which lands with the payment)";
    return "<li>" + line + "</li>";
  }).join("");
  box.hidden = false;
  box.innerHTML = '<p class="pstatus">' + esc(note) + "</p>" +
    '<p class="pstatus">This endpoint answers 402 with these payment terms:</p>' +
    "<ul>" + lines + "</ul>" +
    '<p class="pstatus">Any x402 client can pay them; or connect a CIP-30 wallet above to pay from this page.</p>';
}

/* ---------------- the Pay & Call flow ---------------- */

function settleInfo(res) {
  const h = res.headers.get("payment-response") || res.headers.get("x-payment-response");
  if (!h) return null;
  try { return decodeB64Json(h); } catch (e) { return null; }
}

function pendingSettlement(card, txHash, why) {
  setStatus(card, "Your signed payment was submitted to the facilitator, but it did not " +
    "confirm settlement (" + why + "). This facilitator is known to time out <i>after</i> " +
    "broadcasting a payment, so <b>this payment may already have settled on-chain — do NOT " +
    "pay again</b>. Check the transaction first: " + explorerLink(txHash) +
    ". If it confirmed, the payment went through.", "warn");
}

async function payAndCall(path, filledPath, card, btn) {
  const url = BASE_URL + filledPath + (filledPath.includes("?") ? "&" : "?") + "src=direct-catalog";
  btn.disabled = true;
  const oldLabel = btn.textContent;
  btn.textContent = "Working…";
  try {
    setStatus(card, "Asking the service for its price (expecting a 402)…");
    let first;
    try {
      first = await fetch(url, { headers: { "Accept": "application/json" } });
    } catch (e) {
      setStatus(card, "The service could not be reached — no payment was made.", "err");
      return;
    }
    if (first.ok) {
      const d0 = await first.json().catch(() => null);
      showJson(card, "✓ HTTP 200 — no payment was needed for this call.", d0);
      return;
    }
    if (first.status !== 402) {
      setStatus(card, "Unexpected reply: HTTP " + first.status + " — no payment was made.", "err");
      return;
    }
    const header = first.headers.get("payment-required");
    if (!header) { setStatus(card, "The 402 reply carried no payment terms — no payment was made.", "err"); return; }
    let terms;
    try { terms = decodeB64Json(header); }
    catch (e) { setStatus(card, "The 402 payment terms could not be decoded — no payment was made.", "err"); return; }
    const accepts = terms.accepts || [];
    if (!accepts.length) { setStatus(card, "The 402 reply listed no accepted payment method — no payment was made.", "err"); return; }

    const pick = card.querySelector("[data-assetpick]");
    let acc = null;
    if (pick && pick.value) {
      acc = accepts.find((a) => a.asset === pick.value) || null;
      if (!acc) {
        const m = assetMeta(pick.value);
        setStatus(card, m.symbol + " is not among the payment options this endpoint is " +
          "currently accepting — pick another asset. No payment was made.", "err");
        return;
      }
    }
    if (!acc) acc = accepts[0];

    if (!state.wallet) {
      if (!detectWallets().length || meshFailed) {
        showTerms(card, terms, meshFailed
          ? "The payment library could not be loaded, so in-page payment is unavailable right now."
          : "No CIP-30 wallet is connected.");
        return;
      }
      setStatus(card, "Connect your wallet first — approving the connection here…");
      const w = await connectWallet();
      if (!w) {
        showTerms(card, terms, "Wallet not connected, so no payment was made.");
        return;
      }
    }

    const meta = assetMeta(acc.asset);
    setStatus(card, "Check your wallet: sign a payment of " + amountText(acc) +
      (acc.asset === "lovelace" ? "" :
        " (plus " + fmtUnits(TOKEN_MIN_ADA, 6) + " ADA min-UTxO attached)") +
      " to the service. The facilitator broadcasts it — you pay the network fee (about 0.2 ADA).");
    let built;
    try {
      built = await buildAndSign(acc);
    } catch (e) {
      if (e && e.message === "SIGN_REJECTED")
        setStatus(card, "Signature rejected in the wallet — no payment was made.", "err");
      else
        setStatus(card, "The payment could not be built: " +
          esc(e && e.message ? String(e.message).slice(0, 220) : "unknown error") +
          " — no payment was made.", "err");
      return;
    }

    const payload = { x402Version: 2, accepted: acc,
                      payload: { transaction: hexToB64(built.signed), nonce: built.nonce } };
    if (terms.resource) payload.resource = terms.resource;
    const encoded = btoa(JSON.stringify(payload));

    setStatus(card, "Signed. Sending the payment and fetching your result — " +
      "settlement can take a little while…");
    let second;
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), PAID_FETCH_TIMEOUT_MS);
    try {
      second = await fetch(url, {
        headers: { "Accept": "application/json",
                   "PAYMENT-SIGNATURE": encoded, "X-PAYMENT": encoded },
        signal: ctrl.signal
      });
    } catch (e) {
      // The signed payment was already handed to the facilitator by
      // the time a timeout can happen: it may settle anyway.
      pendingSettlement(card, built.txHash, "the request timed out");
      return;
    } finally {
      clearTimeout(timer);
    }
    const settle = settleInfo(second);
    if (second.status === 402) {
      if (settle && settle.transaction) {
        pendingSettlement(card, settle.transaction,
          "the facilitator reported " + (settle.errorReason || "settlement not confirmed"));
      } else if (settle && settle.success === false) {
        setStatus(card, "The facilitator declined this payment before broadcasting it" +
          (settle.errorReason ? " (" + esc(settle.errorReason) + ")" : "") +
          ". No funds moved — you can safely try again.", "err");
      } else {
        pendingSettlement(card, built.txHash, "the service answered 402 after payment");
      }
      return;
    }
    const data = await second.json().catch(() => null);
    if (!second.ok) {
      pendingSettlement(card, built.txHash, "the service answered HTTP " + second.status + " after payment");
      return;
    }
    let html = "✓ Paid " + amountText(acc) + " — HTTP 200.";
    const tx = (settle && settle.transaction) || built.txHash;
    if (tx) html += " Settlement: " + explorerLink(tx);
    showJson(card, html, data);
  } catch (err) {
    setStatus(card, "Something went wrong (" +
      esc(err && err.message ? err.message : "network error") +
      "). If no signature was confirmed in your wallet, no payment was made.", "err");
  } finally {
    btn.disabled = false;
    btn.textContent = oldLabel;
  }
}

document.getElementById("grid").addEventListener("click", (ev) => {
  const payBtn = ev.target.closest("[data-pay]");
  const confirmBtn = ev.target.closest("[data-confirm]");
  if (!payBtn && !confirmBtn) return;
  const btn = payBtn || confirmBtn;
  const card = btn.closest(".card");
  const path = btn.getAttribute(payBtn ? "data-pay" : "data-confirm");
  if (confirmBtn) {
    let filled = path, missing = false;
    const qs = [];
    card.querySelectorAll("[data-param]").forEach((input) => {
      const v = input.value.trim();
      if (!v) missing = true;
      const name = input.getAttribute("data-param");
      if (filled.includes("{" + name + "}")) {
        filled = filled.split("{" + name + "}").join(encodeURIComponent(v));
      } else {
        qs.push(encodeURIComponent(name) + "=" + encodeURIComponent(v));
      }
    });
    if (missing) {
      setStatus(card, "Fill in every parameter above first — the endpoint needs a value in each field.", "err");
      return;
    }
    filled = filled + (qs.length ? "?" + qs.join("&") : "");
    payAndCall(path, filled, card, confirmBtn);
    return;
  }
  const form = card.querySelector(".payform");
  if (form) { form.hidden = !form.hidden; return; }
  payAndCall(path, path, card, payBtn);
});
</script>
</body>
</html>
"""

    page = (
        page.replace("__TOTAL__", str(total))
        .replace("__BASE__", esc(base))
        .replace("__PAYTO__", esc(PAY_TO))
        .replace("__NETWORK__", esc(NETWORK))
        .replace("__ASSETS_PLAIN__", assets_plain)
        .replace("__ASSETS_LEDE__", assets_lede)
        .replace("__ASSETS_STEP__", assets_step)
        .replace("__ASSETS_FACT__", assets_fact)
        .replace("__ASSET_COUNT__", asset_count_word)
        .replace("__USDM_PANEL__", usdm_panel)
        .replace("__USDCX_PANEL__", usdcx_panel)
        .replace("__USDM_UNIT__", USDM_ASSET.replace(".", ""))
        .replace("__USDCX_UNIT__", USDCX_ASSET.replace(".", ""))
        .replace("__TOTAL_ADA__", _ada_str(total_ada))
        .replace("__N_GROUPS__", str(len(ordered_groups)))
        .replace("__INSIDE__", inside)
        .replace("__FIRST_CALLS__", first_calls)
        .replace("__EXAMPLE402__", esc(example_402))
        .replace("__PILLS__", "".join(pills))
        .replace("__CARDS__", "".join(cards))
    )
    _CATALOG_PAGE_CACHE = page
    return page


@app.get("/catalog", response_class=HTMLResponse)
async def catalog_page():
    return _catalog_page()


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

