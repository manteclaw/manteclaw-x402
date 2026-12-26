#!/usr/bin/env python3
"""Front proxy for the consolidated manteclaw-x402 Fly app (Dec 25, 2026).

One machine runs all five x402 rails as uvicorn subprocesses on loopback
ports 8081-8085 (see entrypoint.py). This proxy is the only process bound
to the public port (PORT, default 8080) and routes each request to a rail:

  * Host header (primary): fly-replay from the legacy per-rail apps
    (manteclaw-x402-solana / -xrpl / -cardano / -polygon) preserves the
    original Host when Fly replays the request into manteclaw-x402, so
        manteclaw-x402.fly.dev           -> base    (also the default)
        manteclaw-x402-solana.fly.dev    -> solana
        manteclaw-x402-xrpl.fly.dev      -> xrpl
        manteclaw-x402-cardano.fly.dev   -> cardano
        manteclaw-x402-polygon.fly.dev   -> polygon
  * X-Manteclaw-Rail: <rail> header overrides Host routing. This exists
    for testing (e.g. reaching the Solana rail through the Base hostname
    before the legacy apps are converted to fly-replay). It is stripped
    before forwarding so rails never see it.

Health semantics:
  * GET /health with a non-Base Host, or with X-Manteclaw-Rail set, is
    forwarded to that rail (so per-rail /health keeps working through
    each legacy hostname exactly as today).
  * GET /health on the Base hostname / unknown host / localhost returns
    AGGREGATE health: every rail's /health is probed concurrently and
    the proxy answers 200 only if all five rails answer 200, else 503.
    This is what the Fly http_service check hits.
  * GET /healthz always returns aggregate health, regardless of Host.

The proxy is an ASGI app (run under uvicorn from the Base rail venv,
which already ships httpx + uvicorn) and forwards method, path, query,
headers and body untouched apart from hop-by-hop headers. Payment
headers (PAYMENT-SIGNATURE / X-PAYMENT / PAYMENT-REQUIRED /
PAYMENT-RESPONSE / X-MANTECLAW-RECEIPT ...) pass through byte-identical.
Read timeout is 300s: paid calls can take 150s+ in facilitators.

Env:
  PORT                      listen port (default 8080)
  FRONT_PROXY_RAIL_PORTS    "base:8081,solana:8082,..." (entrypoint sets
                            this; defaults below match entrypoint.py)
  FRONT_PROXY_READ_TIMEOUT  upstream read timeout seconds (default 300)
"""

import asyncio
import json
import os

import httpx

RAIL_PORTS = {
    "base": 8081,
    "solana": 8082,
    "xrpl": 8083,
    "cardano": 8084,
    "polygon": 8085,
}
for _pair in os.environ.get("FRONT_PROXY_RAIL_PORTS", "").split(","):
    if ":" in _pair:
        _name, _port = _pair.split(":", 1)
        if _name.strip() in RAIL_PORTS:
            RAIL_PORTS[_name.strip()] = int(_port)

HOST_TO_RAIL = {
    "manteclaw-x402.fly.dev": "base",
    "manteclaw-x402-solana.fly.dev": "solana",
    "manteclaw-x402-xrpl.fly.dev": "xrpl",
    "manteclaw-x402-cardano.fly.dev": "cardano",
    "manteclaw-x402-polygon.fly.dev": "polygon",
}

HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}
# Headers named by the Connection header are hop-by-hop too; handled
# per-request in _forward_headers.

READ_TIMEOUT = float(os.environ.get("FRONT_PROXY_READ_TIMEOUT", "300"))
HEALTH_TIMEOUT = float(os.environ.get("FRONT_PROXY_HEALTH_TIMEOUT", "5"))

_client = None


def _get_client():
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=10.0, read=READ_TIMEOUT, write=60.0, pool=10.0
            ),
            limits=httpx.Limits(max_connections=100,
                                max_keepalive_connections=20),
            follow_redirects=False,
            # Upstream is always loopback; never honour proxy env
            # (a stray NO_PROXY with bracketed IPv6 also crashes
            # httpx client construction).
            trust_env=False,
        )
    return _client


def _headers_dict(scope):
    out = {}
    for k, v in scope.get("headers", []):
        out[k.decode("latin-1").lower()] = v.decode("latin-1")
    return out


def _route(headers):
    """Return (rail, explicit) where explicit means the caller named a
    rail via X-Manteclaw-Rail or a non-Base legacy hostname."""
    override = headers.get("x-manteclaw-rail", "").strip().lower()
    if override in RAIL_PORTS:
        return override, True
    host = headers.get("host", "").split(":")[0].strip().lower()
    rail = HOST_TO_RAIL.get(host)
    if rail is not None:
        return rail, rail != "base"
    return "base", False


def _forward_headers(headers, rail):
    drop = set(HOP_BY_HOP)
    drop.add("x-manteclaw-rail")
    for token in headers.get("connection", "").split(","):
        token = token.strip().lower()
        if token:
            drop.add(token)
    out = {k: v for k, v in headers.items() if k not in drop}
    # Original Host is preserved (httpx would otherwise send 127.0.0.1):
    # rails hardcode their public origin, but anything deriving URLs from
    # the request must keep seeing the legacy hostname.
    if "host" in headers:
        out["host"] = headers["host"]
        out.setdefault("x-forwarded-host", headers["host"])
    out.setdefault("x-forwarded-proto", "https")
    out["x-manteclaw-front-proxy"] = rail
    return out


async def _send_json(send, status, payload):
    body = json.dumps(payload).encode()
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ],
    })
    await send({"type": "http.response.body", "body": body})


async def _aggregate_health(send):
    client = _get_client()

    async def probe(rail, port):
        try:
            resp = await client.get(
                f"http://127.0.0.1:{port}/health",
                timeout=httpx.Timeout(HEALTH_TIMEOUT),
            )
            info = {"ok": resp.status_code == 200,
                    "status_code": resp.status_code, "port": port}
            try:
                data = resp.json()
                for key in ("service", "network", "chain", "endpoints",
                            "paid_endpoints", "status"):
                    if key in data:
                        info[key] = data[key]
            except Exception:
                pass
            return rail, info
        except Exception as exc:  # connection refused, timeout, ...
            return rail, {"ok": False, "port": port,
                          "error": type(exc).__name__}

    results = dict(await asyncio.gather(
        *(probe(rail, port) for rail, port in RAIL_PORTS.items())))
    all_ok = all(info["ok"] for info in results.values())
    await _send_json(send, 200 if all_ok else 503, {
        "status": "ok" if all_ok else "degraded",
        "service": "manteclaw-x402-consolidated",
        "rails": results,
    })


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            msg = await receive()
            if msg["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif msg["type"] == "lifespan.shutdown":
                if _client is not None:
                    await _client.aclose()
                await send({"type": "lifespan.shutdown.complete"})
                return
    if scope["type"] != "http":
        return

    headers = _headers_dict(scope)
    rail, explicit = _route(headers)
    path = scope.get("path", "/")
    method = scope.get("method", "GET")

    if method in ("GET", "HEAD") and (
        path == "/healthz" or (path == "/health" and not explicit)
    ):
        await _aggregate_health(send)
        return

    # Read the full request body (payment payloads are small).
    body = b""
    while True:
        msg = await receive()
        if msg["type"] == "http.request":
            body += msg.get("body", b"")
            if not msg.get("more_body"):
                break
        elif msg["type"] == "http.disconnect":
            return

    query = scope.get("query_string", b"").decode("latin-1")
    url = f"http://127.0.0.1:{RAIL_PORTS[rail]}{path}"
    if query:
        url += "?" + query

    try:
        resp = await _get_client().request(
            method, url,
            headers=_forward_headers(headers, rail),
            content=body if body else None,
        )
    except httpx.TimeoutException:
        await _send_json(send, 504, {
            "error": "upstream_timeout", "rail": rail,
            "detail": "rail did not answer within "
                      f"{READ_TIMEOUT:.0f}s",
        })
        return
    except httpx.HTTPError as exc:
        await _send_json(send, 502, {
            "error": "upstream_unavailable", "rail": rail,
            "detail": type(exc).__name__,
        })
        return

    # httpx has already decoded any content-encoding; drop the framing
    # headers that no longer describe the bytes we send.
    drop = HOP_BY_HOP | {"content-length", "content-encoding"}
    resp_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in resp.headers.items() if k.lower() not in drop
    ]
    resp_headers.append(
        (b"content-length", str(len(resp.content)).encode()))
    await send({
        "type": "http.response.start",
        "status": resp.status_code,
        "headers": resp_headers,
    })
    await send({
        "type": "http.response.body",
        "body": b"" if method == "HEAD" else resp.content,
    })


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8080")),
        log_level=os.environ.get("FRONT_PROXY_LOG_LEVEL", "info"),
        # Paid calls can run 150s+; do not let uvicorn kill keep-alive
        # connections aggressively between probe bursts.
        timeout_keep_alive=75,
    )
