"""OKX x402 facilitator route — X Layer (eip155:196) settlement via OKX.

Third payment route for the Manteclaw x402 service, added Nov 26, 2026
(Alex's call: scoped build, Base service only, starter subset). It sits
BESIDE the existing PayAI + Coinbase CDP routes and changes none of
their behaviour:

- Base (eip155:8453) payments keep flowing through the existing
  DualFacilitatorClient exactly as before.
- X Layer (eip155:196) payments — the only rail OKX.AI A2MCP buyers
  can pay on — are verified/settled by OKX's own facilitator at
  https://web3.okx.com/api/v6/pay/x402, authenticated with OKX Web3
  API credentials (HMAC-SHA256, OK-ACCESS-* headers). Settlement asset
  is USDt0 (0x779Ded0c9e1022225f8E0630b35a9b54bE713736, 6 decimals,
  EIP-712 domain name "USDt0"-with-tau-symbol, version "1").

Why not OKX's own Python SDK (okxweb3-app-x402)? It installs a forked
top-level `x402` package that would shadow the pinned Coinbase
x402==2.9.0 this service is built on. This module instead implements
OKX's facilitator wire protocol directly (paths, HMAC signing,
{code,data,msg} envelope, syncSettle flag — all read from OKX's SDK
source, github.com/okx/payments, python/x402) on top of the existing
Coinbase x402 resource server, mirroring how the CDP client was added
as an optional, env-gated adapter.

Activation: built only when OKX_API_KEY, OKX_SECRET_KEY,
OKX_PASSPHRASE and OKX_PAY_TO_ADDRESS are all in the environment
(Fly secrets — never in code, never in this repo). Without them the
service runs on PayAI/CDP alone, exactly as before.

Protocol notes (from OKX's SDK source, Nov 26, 2026):
- POST {base}/api/v6/pay/x402/verify   body {x402Version: 2,
  paymentPayload, paymentRequirements}
- POST {base}/api/v6/pay/x402/settle   same body + {syncSettle: true}
- GET  {base}/api/v6/pay/x402/supported
- Signature: base64(HMAC-SHA256(secret, timestamp + method + path +
  body)) with an ISO-8601 UTC millisecond timestamp; headers
  OK-ACCESS-KEY / OK-ACCESS-SIGN / OK-ACCESS-TIMESTAMP /
  OK-ACCESS-PASSPHRASE.
- Responses are wrapped: {code: "0", data: {...}, msg: ""}. A non-zero
  code is an error; `data` unwraps to the standard x402 response.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

import httpx

from x402.schemas import SettleResponse, SupportedResponse, VerifyResponse

OKX_BASE_URL = os.environ.get("OKX_BASE_URL", "https://web3.okx.com")
OKX_BASE_PATH = "/api/v6/pay/x402"
XLAYER_NETWORK = "eip155:196"

# USDt0 on X Layer mainnet (OKX's pre-configured default asset for
# eip155:196). EIP-712 domain params come from OKX's network config;
# the Coinbase x402 scheme has no built-in config for X Layer, so the
# accepts option below carries them explicitly.
USDT0_ADDRESS = "0x779Ded0c9e1022225f8E0630b35a9b54bE713736"
USDT0_DECIMALS = 6
USDT0_EIP712_NAME = "USD\u20ae0"  # "USD" + U+20AE (tugrik sign) + "0"
USDT0_EIP712_VERSION = "1"

# Starter subset for the OKX.AI A2MCP listing (Alex approved Nov 26,
# 2026: ~10-20 representative endpoints). Paths must match REGISTRY
# paths in server-v5.py exactly. Chosen for category spread, simple
# OKX-side registration (no or one path parameter), and a price mix
# (14 x $0.01 + 2 x $0.02 premium, same prices as the Base rail).
OKX_STARTER_PATHS = {
    "/defi/gas-tracker",
    "/defi/tvl",
    "/defi/yields/top",
    "/defi/stablecoins",
    "/defi/wallet-analyzer/{address}",
    "/defi/token-security/{token_address}",
    "/chain/block/latest",
    "/chain/stats",
    "/chain/gas/oracle",
    "/tokens/trending",
    "/tokens/search/{query}",
    "/tokens/{address}/price",
    "/wallets/{address}/balance",
    "/wallets/{address}/ens",
    "/wallets/{address}/portfolio",
    "/dex/trending",
}


class OkxFacilitatorError(ValueError):
    """OKX facilitator returned an error envelope or malformed body."""


def _okx_timestamp() -> str:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def _dump_model(model) -> dict:
    """Dump a pydantic model the way OKX's SDK does (alias keys, no
    nulls, oversized ints stringified so json.dumps cannot lose them)."""
    raw = model.model_dump(by_alias=True, exclude_none=True)
    return json.loads(
        json.dumps(
            raw,
            default=lambda x: str(x) if isinstance(x, int) and x > 2**53 else x,
        )
    )


def _unwrap_envelope(data, endpoint: str) -> dict:
    if not isinstance(data, dict):
        raise OkxFacilitatorError(
            f"OKX API returned non-object response from {endpoint}: "
            f"{str(data)[:200]}"
        )
    code = data.get("code")
    if code is not None:
        code_int = int(code) if isinstance(code, str) else code
        if code_int != 0:
            msg = data.get("msg") or data.get("error_message") or "unknown error"
            raise OkxFacilitatorError(
                f"OKX API error (code={code_int}) from {endpoint}: {msg}"
            )
        inner = data.get("data")
        if inner is not None:
            return inner
    return data


class OkxFacilitatorClient:
    """FacilitatorClient for OKX's facilitator, speaking OKX's wire
    protocol but returning this service's (Coinbase x402 2.9.0)
    response models, so it can sit behind the resource server next to
    HTTPFacilitatorClient instances."""

    def __init__(self, api_key: str, secret_key: str, passphrase: str,
                 base_url: str = OKX_BASE_URL, timeout: float = 30.0):
        if not api_key or not secret_key or not passphrase:
            raise ValueError(
                "OKX API credentials (api_key, secret_key, passphrase) "
                "are all required"
            )
        self._api_key = api_key
        self._secret_key = secret_key
        self._passphrase = passphrase
        self._base_url = (base_url or OKX_BASE_URL).rstrip("/")
        self._timeout = timeout

    # -- auth ------------------------------------------------------
    def _auth_headers(self, method: str, path: str, body: str) -> dict:
        timestamp = _okx_timestamp()
        prehash = timestamp + method + path + body
        signature = base64.b64encode(
            hmac.new(
                self._secret_key.encode("utf-8"),
                prehash.encode("utf-8"),
                hashlib.sha256,
            ).digest()
        ).decode("utf-8")
        return {
            "Content-Type": "application/json",
            "OK-ACCESS-KEY": self._api_key,
            "OK-ACCESS-SIGN": signature,
            "OK-ACCESS-TIMESTAMP": timestamp,
            "OK-ACCESS-PASSPHRASE": self._passphrase,
        }

    # -- transport ---------------------------------------------------
    async def _request_async(self, method: str, endpoint: str,
                             body: dict | None = None) -> dict:
        path = OKX_BASE_PATH + endpoint
        body_str = json.dumps(body) if body is not None else ""
        headers = self._auth_headers(method, path, body_str)
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            if method == "GET":
                response = await client.get(self._base_url + path, headers=headers)
            else:
                response = await client.post(
                    self._base_url + path, headers=headers, content=body_str
                )
        if response.status_code < 200 or response.status_code >= 300:
            raise OkxFacilitatorError(
                f"OKX API error from {endpoint}: HTTP "
                f"{response.status_code}: {response.text[:200]}"
            )
        return _unwrap_envelope(response.json(), endpoint)

    def _request_sync(self, method: str, endpoint: str,
                      body: dict | None = None) -> dict:
        path = OKX_BASE_PATH + endpoint
        body_str = json.dumps(body) if body is not None else ""
        headers = self._auth_headers(method, path, body_str)
        with httpx.Client(timeout=self._timeout) as client:
            if method == "GET":
                response = client.get(self._base_url + path, headers=headers)
            else:
                response = client.post(
                    self._base_url + path, headers=headers, content=body_str
                )
        if response.status_code < 200 or response.status_code >= 300:
            raise OkxFacilitatorError(
                f"OKX API error from {endpoint}: HTTP "
                f"{response.status_code}: {response.text[:200]}"
            )
        return _unwrap_envelope(response.json(), endpoint)

    # -- FacilitatorClient protocol ----------------------------------
    async def verify(self, payload, requirements) -> VerifyResponse:
        body = {
            "x402Version": 2,
            "paymentPayload": _dump_model(payload),
            "paymentRequirements": _dump_model(requirements),
        }
        data = await self._request_async("POST", "/verify", body)
        return VerifyResponse.model_validate(data)

    async def settle(self, payload, requirements) -> SettleResponse:
        body = {
            "x402Version": 2,
            "paymentPayload": _dump_model(payload),
            "paymentRequirements": _dump_model(requirements),
            # Sync settle: wait for on-chain confirmation, matching the
            # OKX SDK default (sync_settle=True).
            "syncSettle": True,
        }
        data = await self._request_async("POST", "/settle", body)
        return SettleResponse.model_validate(data)

    def get_supported(self) -> SupportedResponse:
        data = self._request_sync("GET", "/supported")
        return SupportedResponse.model_validate(data)


class OkxRoutingClient:
    """Single facilitator client for the resource server: X Layer
    payments go to OKX, everything else goes to the wrapped client
    (the existing DualFacilitatorClient with PayAI/CDP). Routing is by
    requirements.network, so a payment can only ever settle through
    the facilitator of its own network — the same verify/settle
    pairing invariant DualFacilitatorClient documents, extended
    across networks. No fallback across networks, ever (a Base payment
    must not be settled by OKX and vice versa)."""

    def __init__(self, base_client, okx_client: OkxFacilitatorClient):
        self._base = base_client
        self._okx = okx_client

    def _pick(self, requirements):
        if str(getattr(requirements, "network", "")) == XLAYER_NETWORK:
            return self._okx
        return self._base

    async def verify(self, payload, requirements):
        return await self._pick(requirements).verify(payload, requirements)

    async def settle(self, payload, requirements):
        return await self._pick(requirements).settle(payload, requirements)

    def get_supported(self) -> SupportedResponse:
        base = self._base.get_supported()
        try:
            okx = self._okx.get_supported()
        except Exception as exc:  # OKX down at startup must not kill Base
            print(
                f"[okx] get_supported failed, X Layer kinds excluded: {exc}",
                file=sys.stderr,
            )
            return base
        kinds, seen = list(base.kinds), {
            (str(k.network), k.scheme, k.x402_version) for k in base.kinds
        }
        for kind in okx.kinds:
            key = (str(kind.network), kind.scheme, kind.x402_version)
            if key not in seen:
                seen.add(key)
                kinds.append(kind)
        extensions = list(base.extensions)
        for ext in okx.extensions:
            if ext not in extensions:
                extensions.append(ext)
        signers = {fam: list(addrs) for fam, addrs in (base.signers or {}).items()}
        for fam, addrs in (okx.signers or {}).items():
            bucket = signers.setdefault(fam, [])
            for addr in addrs:
                if addr not in bucket:
                    bucket.append(addr)
        return SupportedResponse(
            kinds=kinds, extensions=extensions, signers=signers
        )


def build_okx_routing_client(base_client):
    """Build the OKX routing wrapper when all OKX env vars are set;
    return None otherwise (service then runs on Base rails alone).
    Credentials come from the environment only (Fly secrets)."""
    api_key = os.environ.get("OKX_API_KEY")
    secret_key = os.environ.get("OKX_SECRET_KEY")
    passphrase = os.environ.get("OKX_PASSPHRASE")
    pay_to = os.environ.get("OKX_PAY_TO_ADDRESS")
    if not (api_key and secret_key and passphrase and pay_to):
        return None
    okx_client = OkxFacilitatorClient(
        api_key=api_key,
        secret_key=secret_key,
        passphrase=passphrase,
        base_url=OKX_BASE_URL,
    )
    return OkxRoutingClient(base_client, okx_client)


def okx_accepts_option(price: str, pay_to: str) -> dict:
    """The X Layer entry for a route's `accepts` list, in the same
    dict shape server-v5.py already uses for the Base entry. Price is
    converted to atomic USDt0 units and carried as an explicit
    AssetAmount, because the Coinbase scheme has no default asset for
    eip155:196; the EIP-712 domain extra (name/version) is supplied
    here for the same reason."""
    amount = int(Decimal(price.lstrip("$")) * (10 ** USDT0_DECIMALS))
    return {
        "scheme": "exact",
        "payTo": pay_to,
        "price": {
            "amount": str(amount),
            "asset": USDT0_ADDRESS,
            "extra": {
                "name": USDT0_EIP712_NAME,
                "version": USDT0_EIP712_VERSION,
            },
        },
        "network": XLAYER_NETWORK,
    }
