#!/usr/bin/env python3
"""Dec 31, 2026 OpenAPI enrichment: every paid operation documents
its 402 (PAYMENT-REQUIRED header + terms schema) and its path/query
parameters; free surfaces (docs/changelog/status/health/catalog)
never document a 402. Documentation only -- prices untouched."""
import copy
import importlib.util
import pathlib
import sys
import types

_httpx = types.ModuleType("httpx")
_httpx.AsyncClient = object
_httpx.Timeout = lambda **kw: None
_httpx.Limits = lambda **kw: None
_httpx.TimeoutException = type("TimeoutException", (Exception,), {})
_httpx.HTTPError = type("HTTPError", (Exception,), {})
sys.modules.setdefault("httpx", _httpx)

_root = pathlib.Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "front_proxy", _root / "consolidated" / "front_proxy.py")
fp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fp)

FREE = {"/docs", "/changelog", "/status", "/health", "/catalog"}


def _sample():
    return {
        "openapi": "3.1.0",
        "info": {"title": "Sample", "version": "1"},
        "components": {"parameters": {
            "Limit": {"name": "limit", "in": "query",
                      "schema": {"type": "integer", "default": 10}}}},
        "paths": {
            # No-input paid GET; upstream requestBody must be stripped.
            "/defi/gas-tracker": {"get": {
                "summary": "Gas tracker",
                "requestBody": {"content": {}},
                "x-payment-info": {
                    "price": {"mode": "fixed", "currency": "USD",
                              "amount": "0.001"},
                    "protocols": [{"x402": {}}]},
                "responses": {"200": {"description": "OK"}}}},
            # Path template param missing upstream; existing query
            # param has a schema but no description.
            "/defi/token-price/{token_address}": {"get": {
                "summary": "Token price",
                "parameters": [{
                    "name": "chain", "in": "query", "required": True,
                    "schema": {"type": "string", "enum": ["base"]}}],
                "x-payment-info": {
                    "price": {"mode": "fixed", "currency": "USD",
                              "amount": "0.01"},
                    "protocols": [{"x402": {}}]},
                "responses": {"200": {"description": "OK"}}}},
            # Existing path param (incomplete) + $ref query param +
            # converter template param; bare upstream 402 replaced.
            "/v1/tasks/{task_id:int}/wallet/{address}": {"get": {
                "summary": "Task wallet",
                "parameters": [
                    {"name": "address", "in": "path",
                     "required": False},
                    {"$ref": "#/components/parameters/Limit"}],
                "responses": {
                    "200": {"description": "OK"},
                    "402": {"description": "pay up"}}}},
            # Path-item-level query param inherited by the operation.
            "/data/rows": {
                "parameters": [{
                    "name": "offset", "in": "query",
                    "schema": {"type": "integer"}}],
                "get": {"summary": "Rows",
                        "responses": {"200": {"description": "OK"}}}},
            # Paid POST keeps its requestBody.
            "/analyze": {"post": {
                "summary": "Analyze",
                "requestBody": {"required": True, "content": {
                    "application/json": {
                        "schema": {"type": "object"}}}},
                "responses": {"200": {"description": "OK"}}}},
            # Already-documented 402 is preserved verbatim.
            "/premium": {"get": {
                "summary": "Premium",
                "responses": {
                    "200": {"description": "OK"},
                    "402": {
                        "description": "Custom terms",
                        "headers": {"PAYMENT-REQUIRED": {
                            "schema": {"type": "string"}}},
                        "content": {"application/json": {
                            "schema": {"type": "object"}}},
                    },
                },
            }},
            # Free surfaces present upstream (catalog wrongly
            # documents a 402); docs/changelog/status are added by
            # the enrichment when absent.
            "/health": {"get": {
                "summary": "Health",
                "responses": {"200": {"description": "OK"}}}},
            "/catalog": {"get": {
                "summary": "Catalog",
                "responses": {
                    "200": {"description": "OK"},
                    "402": {"description": "wrong"}}}},
            "/llms.txt": {"get": {
                "summary": "llms.txt",
                "responses": {"200": {"description": "OK"}}}},
        },
    }


def _ops(spec):
    for path, item in spec["paths"].items():
        for verb, op in item.items():
            if verb in fp._OPENAPI_VERBS and isinstance(op, dict):
                yield path, verb, op


def _resolve(spec, obj):
    return fp._openapi_resolve_ref(spec, obj)


def _params(spec, op):
    out = {}
    for param in op["parameters"]:
        resolved = _resolve(spec, param)
        out[(resolved["name"], resolved["in"])] = resolved
    return out


def test_every_op_has_402_or_is_free():
    spec = fp._enrich_openapi(_sample(), "example.fly.dev")
    for path in FREE:
        assert path in spec["paths"], path
    for path, verb, op in _ops(spec):
        responses = op["responses"]
        assert "200" in responses, (path, verb)
        if path.rstrip("/") in FREE or path == "/llms.txt":
            assert "402" not in responses, (path, verb)
        else:
            assert "402" in responses, (path, verb)
            resolved = _resolve(spec, responses["402"])
            headers = resolved["headers"]
            assert "PAYMENT-REQUIRED" in headers, (path, verb)
            header = headers["PAYMENT-REQUIRED"]
            assert header["schema"]["type"] == "string"
            assert "base64" in header["description"].lower()
            schema = _resolve(
                spec,
                resolved["content"]["application/json"]["schema"])
            assert schema.get("type") == "object"
            if path == "/premium":
                continue  # upstream's own documented 402, preserved
            assert schema["required"] == ["x402Version", "accepts"]
            accepts = _resolve(
                spec, schema["properties"]["accepts"]["items"])
            for field in ("scheme", "network", "amount", "asset",
                          "payTo", "maxTimeoutSeconds"):
                assert field in accepts["properties"], field
            assert accepts["required"] == [
                "scheme", "network", "asset", "payTo"]


def test_parameters_documented():
    spec = fp._enrich_openapi(_sample(), "example.fly.dev")

    # No-input op: explicit empty parameters, requestBody stripped.
    op = spec["paths"]["/defi/gas-tracker"]["get"]
    assert op["parameters"] == []
    assert "requestBody" not in op

    # Template param synthesized; existing query param preserved
    # (schema/required untouched) and given a description.
    op = spec["paths"]["/defi/token-price/{token_address}"]["get"]
    params = _params(spec, op)
    token = params[("token_address", "path")]
    assert token["required"] is True
    assert token["schema"] == {"type": "string"}
    assert token["description"]
    chain = params[("chain", "query")]
    assert chain["required"] is True
    assert chain["schema"] == {"type": "string", "enum": ["base"]}
    assert chain["description"]

    # Converter type, completed existing path param, $ref param.
    op = spec["paths"]["/v1/tasks/{task_id:int}/wallet/{address}"]["get"]
    params = _params(spec, op)
    assert params[("task_id", "path")]["schema"] == {"type": "integer"}
    assert params[("task_id", "path")]["required"] is True
    address = params[("address", "path")]
    assert address["required"] is True  # OpenAPI: path => required
    assert address["schema"] == {"type": "string"}
    limit = params[("limit", "query")]
    assert limit["schema"] == {"type": "integer", "default": 10}
    assert limit["description"] and limit["required"] is False

    # Path-item param copied into the operation (and kept upstream).
    op = spec["paths"]["/data/rows"]["get"]
    assert ("offset", "query") in _params(spec, op)
    assert spec["paths"]["/data/rows"]["parameters"]

    # Paid POST keeps requestBody; free /status documents ?format.
    assert "requestBody" in spec["paths"]["/analyze"]["post"]
    status = _params(spec, spec["paths"]["/status"]["get"])
    assert status[("format", "query")]["schema"]["enum"] == ["json"]


def test_prices_and_existing_402_preserved():
    sample = _sample()
    before = {p: copy.deepcopy(i["get"]["x-payment-info"])
              for p, i in sample["paths"].items()
              if "get" in i and "x-payment-info" in i["get"]}
    spec = fp._enrich_openapi(sample, "example.fly.dev")
    for path, price in before.items():
        assert spec["paths"][path]["get"]["x-payment-info"] == price
    premium = spec["paths"]["/premium"]["get"]["responses"]["402"]
    assert premium["description"] == "Custom terms"
    # Bare upstream 402 was replaced by the shared documented one.
    bare = spec["paths"]["/v1/tasks/{task_id:int}/wallet/{address}"][
        "get"]["responses"]["402"]
    assert _resolve(spec, bare)["headers"]["PAYMENT-REQUIRED"]


def test_idempotent_and_component_collision():
    spec = fp._enrich_openapi(_sample(), "example.fly.dev")
    again = fp._enrich_openapi(copy.deepcopy(spec), "example.fly.dev")
    assert again == spec

    clash = _sample()
    clash["components"]["responses"] = {
        "X402PaymentRequired": {"description": "upstream's own"}}
    spec = fp._enrich_openapi(clash, "example.fly.dev")
    # Upstream component not clobbered; ops reference the new entry.
    assert spec["components"]["responses"]["X402PaymentRequired"] == {
        "description": "upstream's own"}
    ref = spec["paths"]["/defi/gas-tracker"]["get"]["responses"]["402"]
    assert ref["$ref"] != "#/components/responses/X402PaymentRequired"
    assert _resolve(spec, ref)["headers"]["PAYMENT-REQUIRED"]


def test_malformed_specs_do_not_crash():
    assert fp._enrich_openapi(None, "h") is None
    assert fp._enrich_openapi({"paths": "nope"}, "h")["paths"] == "nope"
    spec = fp._enrich_openapi(
        {"info": {}, "paths": {"/x/{id}": {"get": "nope"},
                               "/y": "nope", 3: {"get": {}}}},
        "example.fly.dev")
    assert "/docs" in spec["paths"]


if __name__ == "__main__":
    for name, fn in sorted(dict(globals()).items()):
        if name.startswith("test_"):
            fn()
            print(f"ok {name}")
    print("all openapi-enrich tests passed")
