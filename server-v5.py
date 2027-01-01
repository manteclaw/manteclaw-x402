# Manteclaw x402 service — v5.3 (FastAPI + x402 2.9.0, Base)
#
# 233 paid endpoints (USDC on Base via x402). Paid-only counting:
# free /health and /bug-report are not counted (Dec 25, 2026).
# Dec 21, 2026: +3 premium composites (agent-market brief $0.50,
# wallet risk report $0.25, derivatives risk brief $0.25).
# Dec 21, 2026: +2 paid receipt-verification endpoints
# (/receipts/verify $0.01 stateless, /receipts/status/{call_id} $0.02
# registry-backed; logic in receipt_verify.py).
# Dec 21, 2026: +9 prediction/perps endpoints (Polymarket CLOB odds,
# event/movers/history; Hyperliquid funding/OI/majors/predicted).
# Dec 21, 2026: +1 paid Surplus task-market board-intelligence
# endpoint (/premium/surplus-board-intelligence $0.05).
# Dec 3, 2026: every paid route also accepts EURC on Base as a second
# x402 option, priced from the USD price at a live EUR/USD rate
# (see the EURC blocks below; EURC_ENABLED=0 disables it).
# Premium tier (Nov 28, 2026): 10 composite-report endpoints under
# /premium/ priced $0.10-$0.25, aggregating several sources per call.
# The 100 v4 endpoints keep their exact paths, prices and behaviour.
# v5 adds 100 new paid endpoints (lending, stablecoins, oracles,
# governance, gas, NFTs, DeFi, DEX, wallets, memecoins, prediction
# markets, tokens, chain, utilities, ENS). The stale
# /agent/earnings-report from v3 is DELIBERATELY NOT included
# (it served stale May 2026 placeholder figures).
#
# Data sources (all free, no API keys):
#   - Base RPC (mainnet.base.org) via web3: blocks, txs, balances, code,
#     ERC20/ERC721/ Uniswap-V3 / Aave reads. NOTE: the public RPC refuses
#     eth_getLogs (429), so no endpoint here uses log queries.
#   - Dexscreener public API: token prices, pairs, liquidity, volume, txns.
#   - DeFiLlama public APIs: chain/protocol TVL, DEX volumes, yields,
#     stablecoins, fees.
#   - CoinGecko public API (no key): coin prices, global stats, trending.
#   - ENSIdeas / ensdata.net public APIs: ENS resolve / reverse.
#   - Alternative.me public API: Fear & Greed index.
#   - GeckoTerminal public API: newest Base pools (premium radar).
# Blockscout is NOT used: its API is behind a Cloudflare challenge from
# this environment, so endpoints depending on it could not be verified.
#
# No secrets, keys, or private keys anywhere in this file. The only
# wallet address is the payee (Alex's main wallet), overridable via
# WALLET_ADDRESS env, same as v3.

import os

# Single source for the public service version: /health, /, the
# FastAPI app version, /mcp/status and the /catalog page (via the
# __SERVICE_VERSION__ placeholder in catalog.html) all print this.
# Bump here only (Dec 26, 2026 count/version single-source fix).
SERVICE_VERSION = "5.3"

# --- proxy env sanitization -------------------------------------------
# httpx (used by the x402 facilitator client) builds a URL pattern out of
# every NO_PROXY entry when it constructs a client. Bracketed IPv6
# entries such as "[::1]" make that construction raise
# `httpx.InvalidURL: Invalid port: ':1]'`, which turned every paid
# endpoint into a 500. Drop bracketed entries; the bare addresses stay,
# so localhost/loopback traffic still bypasses the proxy.
for _var in ("NO_PROXY", "no_proxy"):
    _val = os.environ.get(_var)
    if _val:
        _kept = [p.strip() for p in _val.split(",") if p.strip() and "[" not in p and "]" not in p]
        os.environ[_var] = ",".join(_kept)

import asyncio
import hashlib
import hmac
import math
import sys
import time
import base64
import inspect
import json
import threading
import uuid
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv
from web3 import Web3
from eth_abi import decode as abi_decode
import httpx

# x402 v2.9.0 imports
from x402 import x402ResourceServer
from x402.http import HTTPFacilitatorClient, FacilitatorConfig
from x402.schemas import (
    AssetAmount, SettleResponse, SupportedKind, SupportedResponse,
    VerifyResponse,
)
from x402.http.middleware.fastapi import payment_middleware

try:
    import receipts as _receipts  # noqa: E402
except Exception:  # receipts are additive; never block boot
    _receipts = None
try:
    import receipt_verify as _receipt_verify  # noqa: E402
except Exception:  # paid verify endpoints report unavailable, never block boot
    _receipt_verify = None
from x402.mechanisms.evm.exact import ExactEvmServerScheme
from x402.extensions.bazaar import OutputConfig, declare_discovery_extension

# Load environment variables from .env
load_dotenv()

# Base RPC: use the configured Alchemy URL when present, otherwise the
# public Base endpoint.
RPC_URL = os.environ.get("ALCHEMY_BASE_RPC") or "https://mainnet.base.org"
w3 = Web3(Web3.HTTPProvider(RPC_URL))

# Wallet for receiving payments — confirmed by Alex (main wallet, ...3175).
# Overridable via WALLET_ADDRESS in the environment; never put a private
# key or seed phrase here or in .env.
WALLET_ADDRESS = os.environ.get(
    "WALLET_ADDRESS", "0xea0aad6dfa33d6ea4aec842c24d2015e3a4b3175"
)

# Port: env-overridable, default 4020 (the port v3 has always used).
PORT = int(os.environ.get("PORT", "4020"))

# ===== x402 v2.9.0 SETUP =====

# Mainnet facilitator for Base (eip155:8453).
# Switched Nov 21, 2026 from facilitator.xpay.sh (returning 503 on
# /supported, which made every paid endpoint 500) to PayAI's facilitator,
# verified to support scheme "exact" on eip155:8453. Coinbase's reference
# facilitator (x402.org) only supports Base Sepolia, not Base mainnet.
# Staging/probe override (Dec 28, 2026): X402_FACILITATOR_URL points
# the primary client at a facilitator double and disables every
# other facilitator below, so fault-injection probes can never hit
# a real mainnet facilitator. Unset in production.
_FACILITATOR_URL_OVERRIDE = os.environ.get(
    "X402_FACILITATOR_URL", "").strip() or None
facilitator = HTTPFacilitatorClient(
    FacilitatorConfig(
        url=_FACILITATOR_URL_OVERRIDE
        or "https://facilitator.payai.network")
)


# ===== EURC acceptance (added Dec 3, 2026, Alex's call) =====
# Every paid route also accepts Circle's EURC on Base as a second
# payment option, priced from the route's USD price at a live EUR/USD
# rate (FX machinery further down, next to the other price helpers).
# The EIP-712 domain below was verified ON-CHAIN against the contract:
# name()="EURC", version()="2", decimals()=6, and the recomputed
# DOMAIN_SEPARATOR for (EURC, 2, chainId 8453, this address) matches
# the contract's DOMAIN_SEPARATOR exactly.
# Kill switch: set EURC_ENABLED=0 in the environment to serve
# USDC-only again, exactly as before this change.
EURC = "0x60a3E35Cc302bFA44Cb288Bc5a4F316Fdb1adb42"
EURC_EIP712_NAME = "EURC"
EURC_EIP712_VERSION = "2"
EURC_DECIMALS = 6
EURC_ENABLED = os.environ.get("EURC_ENABLED", "1").strip().lower() not in (
    "0", "false", "no", "off",
)
# Facilitators in preference order for EURC payments. PayAI is first:
# a live probe on Dec 3, 2026 sent its /verify a dummy-signature EURC
# payload and got `invalid_exact_evm_signature` — identical to the
# USDC control, i.e. PayAI processes EURC to the signature check.
# CDP is second: its docs name EURC as natively supported on Base.
EURC_FACILITATOR_PREFERENCE = ("payai", "cdp")


class DualFacilitatorClient:
    """Route verify/settle across the active facilitator clients.

    x402ResourceServer maps network -> scheme -> ONE facilitator client
    (first registered wins), so handing it two clients would silently
    shadow the second. This wrapper is the single client the resource
    server sees; internally it routes each call to exactly one real
    client:

    - Routing is deterministic per resource: sha256 of the resource
      string, modulo the number of active clients. verify and settle
      receive the same payload + requirements, so a given resource
      always lands on the same facilitator for both steps (a facilitator
      can only settle a payment it verified).
    - Exception (Dec 3, 2026): requirements naming the EURC asset route
      to the first active client in EURC_FACILITATOR_PREFERENCE,
      regardless of the resource hash.
    - Exception (Dec 5, 2026): Base (eip155:8453) requirements route to
      the CDP client when one is active, so Base settlements can be
      cataloged in CDP's Bazaar. Other networks keep the hash spread.
    - verify: if the chosen client RAISES (transport/HTTP error), walk
      the remaining clients in preference order until one answers. A
      normal response — even is_valid=False — is returned as-is, no
      fallback. (With two clients this is the original try-the-other
      behavior; the walk matters now that the chain is longer.)
    - settle: same walk as verify — if the chosen client RAISES
      (transport/HTTP error), walk the remaining clients in preference
      order until one answers; a returned SettleResponse — even
      success=False — is returned as-is, never retried. Walking on a
      raise cannot double-pay: the EIP-3009 / Permit2 authorizations
      settled here are single-use (nonce consumed on-chain), so if the
      first facilitator did broadcast before its response was lost,
      the fallback's settle of the same authorization fails on-chain
      instead of paying twice; if it never broadcast, the fallback
      settles it. (Changed Dec 13, 2026: settle previously had NO
      fallback, so when the picked facilitator's settle raised, a
      payment another facilitator had already verified 500'd —
      the deterministic pick sent settle back to the broken client.)
    - A client may carry blocked transfer methods (the requirements'
      extra.assetTransferMethod, e.g. "permit2"): it is never routed a
      payment using a blocked method — neither as the pick nor as a
      verify fallback. Used when a facilitator has not passed a probe
      settlement for that method (see the Dexter note below).
    - get_supported: merged across active clients (kinds deduped by
      network+scheme+x402Version, extensions unioned, signers merged).
      A client that raises is logged and excluded. If ALL raise, the
      last merged response this process served is returned from cache
      instead of propagating — initialize() failing would otherwise
      500 every protected request until a facilitator recovers. Only
      a cold start with no cached response propagates the first
      error (the same failure mode as a lone facilitator being down
      at startup).
    """

    def __init__(self, clients):
        # clients: list of (name, FacilitatorClient) — or
        # (name, FacilitatorClient, blocked_methods) — in preference
        # order. blocked_methods is a set of assetTransferMethod values
        # the client must never be routed (see class docstring).
        self._clients = []
        for entry in clients:
            blocked = frozenset(entry[2]) if len(entry) > 2 else frozenset()
            self._clients.append((entry[0], entry[1], blocked))
        # Last merged get_supported response (see class docstring):
        # served when every facilitator raises, so one bad stretch
        # cannot take initialize() — and every protected route — down.
        self._supported_cache = None

    @staticmethod
    def _method_of(requirements) -> str:
        extra = getattr(requirements, "extra", None)
        if isinstance(extra, dict):
            return str(extra.get("assetTransferMethod") or "eip3009")
        return "eip3009"

    def _usable(self, idx, requirements) -> bool:
        return self._method_of(requirements) not in self._clients[idx][2]

    @staticmethod
    def _resource_key(payload, requirements) -> str:
        # V2 PaymentRequirements carries no resource field; the resource
        # URL rides on the payload (echoed from the 402) and, for V1, on
        # the requirements themselves. Final fallback is the canonical
        # requirements dump — identical across verify and settle.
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

    def _pick(self, payload, requirements) -> int:
        if len(self._clients) == 1:
            return 0
        # EURC payments route deterministically to the EURC-preferred
        # facilitator (see EURC_FACILITATOR_PREFERENCE above) instead of
        # the per-resource hash spread, so a EURC verify/settle pair
        # always lands on a facilitator known to handle the asset.
        asset = getattr(requirements, "asset", None)
        if isinstance(asset, str) and asset.lower() == EURC.lower():
            for preferred in EURC_FACILITATOR_PREFERENCE:
                for idx, (name, _client, _blocked) in enumerate(self._clients):
                    if name == preferred and self._usable(idx, requirements):
                        return idx
        # Base settlements route to CDP (Dec 5, 2026, Alex's call):
        # only CDP-settled resources are cataloged in CDP's Bazaar, and
        # the hash spread below sent ~40% of Base routes to PayAI,
        # which can never index them. EURC payments already returned
        # above, so their routing is unchanged; every other network
        # keeps the deterministic hash spread.
        if str(getattr(requirements, "network", "")) == "eip155:8453":
            for idx, (name, _client, _blocked) in enumerate(self._clients):
                if name == "cdp" and self._usable(idx, requirements):
                    return idx
        usable = [
            idx
            for idx in range(len(self._clients))
            if self._usable(idx, requirements)
        ]
        if not usable:
            return 0
        digest = hashlib.sha256(
            self._resource_key(payload, requirements).encode()
        ).hexdigest()
        return usable[int(digest, 16) % len(usable)]

    async def verify(self, payload, requirements):
        # Intro-offer gate (Dec 10, 2026): a payment against the
        # discounted first-100-calls accept is rejected here — before
        # any facilitator sees it — when the payer is one of our own
        # wallets, has exhausted the 100-call allowance, or the amount
        # does not match the advertised discounted amount. Non-discount
        # payments return None from the check and flow through exactly
        # as before. (Helpers live in the intro-offer block below;
        # resolved at call time.)
        _intro_rejection = _intro_discount_check(payload, requirements)
        if _intro_rejection is not None:
            if _receipts is not None:
                _receipts.note_payment_rejection(
                    "verify", "base", "intro_gate",
                    getattr(_intro_rejection, "invalid_reason", None),
                    getattr(_intro_rejection, "invalid_message", None))
            return _intro_rejection
        idx = self._pick(payload, requirements)
        # Preference-order walk: the pick first, then every other
        # usable client in list order. Transport/HTTP failure only —
        # a returned VerifyResponse (even a negative one) never
        # reaches the fallback branch.
        order = [idx] + [
            i
            for i in range(len(self._clients))
            if i != idx and self._usable(i, requirements)
        ]
        first_error = None
        for pos, i in enumerate(order):
            name, client, _blocked = self._clients[i]
            try:
                _vresult = await client.verify(payload, requirements)
                if not getattr(_vresult, "is_valid", False):
                    if _receipts is not None:
                        _receipts.note_payment_rejection(
                            "verify", "base", name,
                            getattr(_vresult, "invalid_reason", None),
                            getattr(_vresult, "invalid_message",
                                    None))
                    _payer = _intro_discount_payer(payload, requirements)
                    if _payer:
                        _discount_release(_payer)
                return _vresult
            except Exception as exc:
                if first_error is None:
                    first_error = exc
                if pos + 1 < len(order):
                    print(
                        f"[facilitator] verify via {name} raised; "
                        f"falling back to {self._clients[order[pos + 1]][0]}",
                        file=sys.stderr,
                    )
        _payer = _intro_discount_payer(payload, requirements)
        if _payer:
            _discount_release(_payer)
        raise first_error

    async def settle(self, payload, requirements):
        idx = self._pick(payload, requirements)
        # Preference-order walk, same as verify: the pick first, then
        # every other usable client in list order. Only a RAISED
        # exception walks — a returned SettleResponse (even
        # success=False) is final and never retried. Why the walk
        # cannot double-pay: see the class docstring (single-use
        # authorizations).
        order = [idx] + [
            i
            for i in range(len(self._clients))
            if i != idx and self._usable(i, requirements)
        ]
        first_error = None
        result = None
        for pos, i in enumerate(order):
            name, client, _blocked = self._clients[i]
            try:
                result = await client.settle(payload, requirements)
                # Facilitator-gas failure (Dec 21, 2026): payment
                # is valid, nothing broadcast \u2014 alert and fail
                # over with the SAME payment; never send the
                # buyer back to re-sign. Single-use authorization
                # makes the walk double-pay-safe (class docstring).
                # (Restored in the surplus-board merge: commit
                # 115301e carried this hunk on a stale base that
                # reverted the +9 prediction/perps endpoints.)
                if (_receipts is not None
                        and _receipts.is_facilitator_gas_failure(result)):
                    _receipts.note_facilitator_gas(
                        "base", name,
                        getattr(result, "error_reason", None))
                    if pos + 1 < len(order):
                        continue
                break
            except Exception as exc:
                if first_error is None:
                    first_error = exc
                if pos + 1 < len(order):
                    print(
                        f"[facilitator] settle via {name} raised; "
                        f"falling back to {self._clients[order[pos + 1]][0]}",
                        file=sys.stderr,
                    )
        if result is None:
            _payer = _intro_discount_payer(payload, requirements)
            if _payer:
                _discount_release(_payer)
            raise first_error
        # Facilitator-trust guard (audit Dec 27, 2026): success with
        # no transaction hash, or a network that does not match the
        # requirements, is not settlement proof — fail closed with
        # do-not-repay (the payment may still have landed).
        if getattr(result, "success", False):
            _tx = str(getattr(result, "transaction", "") or "")
            _net = str(getattr(result, "network", "") or "")
            _req_net = str(getattr(requirements, "network", "") or "")
            if not _tx or (_net and _req_net and _net != _req_net):
                print("[facilitator] success without matching tx/network "
                      "— failing closed", file=sys.stderr)
                result = result.model_copy(update={
                    "success": False,
                    "error_reason": "settlement_unresolved_do_not_repay",
                    "error_message": (
                        "Facilitator reported success without a "
                        "matching transaction. The payment may have "
                        "settled — do NOT pay again.")})
        if (not getattr(result, "success", False)
                and _receipts is not None
                and not _receipts.is_facilitator_gas_failure(result)):
            _receipts.note_payment_rejection(
                "settle", "base", name,
                getattr(result, "error_reason", None),
                getattr(result, "error_message", None))
        # Intro-offer accounting: commit the verify-time reservation
        # on confirmed success, release it otherwise. Bookkeeping
        # failure must never fail an already-settled payment.
        try:
            _payer = _intro_discount_payer(payload, requirements)
            if _payer:
                if getattr(result, "success", False):
                    _discount_commit(_payer)
                else:
                    _discount_release(_payer)
            if getattr(result, "success", False):
                # Funnel conversion event for EVERY settled payment
                # (flag-gated, defined with the sample code below;
                # resolved at call time). Aggregate readout only.
                _bf_record_paid(payload, requirements)
        except Exception as _exc:
            print(f"[intro] discount accounting failed: {_exc}",
                  file=sys.stderr)
        return result

    def get_supported(self):
        kinds, seen = [], set()
        extensions, signers = [], {}
        first_error = None
        answered = 0
        for name, client, _blocked in self._clients:
            try:
                supported = client.get_supported()
            except Exception as exc:
                print(
                    f"[facilitator] get_supported from {name} failed: {exc}",
                    file=sys.stderr,
                )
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
        if answered == 0:
            if self._supported_cache is not None:
                # Every facilitator is down, but this process has
                # served a merged response before: serve it rather
                # than propagate — a raise here fails initialize()
                # and 500s every protected request (Dec 13, 2026).
                print(
                    "[facilitator] get_supported: all facilitators "
                    "failed; serving last-good cached response",
                    file=sys.stderr,
                )
                return self._supported_cache
            if first_error is not None:
                raise first_error
        response = SupportedResponse(
            kinds=kinds, extensions=extensions, signers=signers
        )
        if answered:
            self._supported_cache = response
        return response


# EXTENSION-RESPONSES forwarding (Dec 27, 2026): facilitators (CDP
# Bazaar) return extension verdicts in the EXTENSION-RESPONSES header
# of the /verify and /settle HTTP responses, but the x402 SDK client
# parses only the body and discards headers, so buyers never saw
# bazaar.status and could not tell a settled-but-unlisted call from a
# listed one. Capture the header via an httpx response event hook on
# each facilitator client, stash it in a per-request contextvar, and
# re-emit it on our response in x402_middleware below.
import contextvars as _contextvars

_EXTENSION_RESPONSES_CTX = _contextvars.ContextVar(
    "manteclaw_extension_responses", default=None)


async def _capture_extension_responses(response):
    try:
        path = response.request.url.path
        if path.endswith("/settle") or path.endswith("/verify"):
            hdr = response.headers.get("extension-responses")
            if hdr:
                bucket = _EXTENSION_RESPONSES_CTX.get()
                if bucket is not None:
                    bucket.append(hdr)
    except Exception:
        pass  # capture must never break settlement


def _install_extension_capture(client):
    """Give a facilitator client an httpx AsyncClient with the capture
    hook. Guarded: SDK internals may change; failure only loses the
    forwarded header, never settlement."""
    try:
        import httpx as _httpx
        client._http_client = _httpx.AsyncClient(
            timeout=getattr(client, "_timeout", 30.0),
            follow_redirects=True,
            event_hooks={"response": [_capture_extension_responses]},
        )
        client._owns_client = True
    except Exception as _exc:
        print(f"[facilitator] extension capture not installed: {_exc}",
              file=sys.stderr)
    return client


# Coinbase CDP facilitator — added Nov 21, 2026 as a SECOND facilitator
# (Alex's call: add, don't switch) so the service can also settle via
# CDP and appear in Coinbase's Bazaar. Built only when both CDP keys are
# in the environment; without them the service runs on PayAI alone,
# exactly as before. Keys live in Fly secrets / .env — never in code.
# NOTE: cdp-sdk 1.53.0 names the helper create_facilitator_config (the
# "v2" is in the URL it returns: https://api.cdp.coinbase.com/platform/
# v2/x402); its return value is a plain dict {url, create_headers},
# which HTTPFacilitatorClient accepts directly.
_cdp_client = None
_cdp_key_id = os.environ.get("CDP_API_KEY_ID")
_cdp_key_secret = os.environ.get("CDP_API_KEY_SECRET")
if _cdp_key_id and _cdp_key_secret:
    try:
        from cdp.x402 import create_facilitator_config

        _cdp_client = HTTPFacilitatorClient(
            create_facilitator_config(_cdp_key_id, _cdp_key_secret)
        )
    except Exception as _exc:  # a broken CDP setup must not kill PayAI
        print(
            f"[facilitator] CDP client disabled (init failed): {_exc}",
            file=sys.stderr,
        )
        _cdp_client = None

# Dexter — wired Dec 5, 2026 (Alex's call) as a keyless facilitator:
# free, gas sponsored, EIP-3009 + Permit2 on Base. Probe settlements
# before any routing (worker wallet -> main wallet, $0.01 each):
#   Base USDC (EIP-3009): FAILED Dec 5, 2026 — Dexter's /verify
#     returned HTTP 503 policy:price_unavailable ("Current settlement
#     pricing is unavailable") on 5 attempts over ~1h at amounts
#     $0.01-$1.00; its /supported showed paymentFloorAvailable:false
#     on every kind. The identical payload verified isValid=true at
#     PayAI, so the failure is Dexter-side. NOT routed.
#   Base USDT (Permit2):  FAILED at the same 503 (verify never
#     reached Permit2 validation). NOT routed.
# Per the probe-first rule the client ships DISABLED
# (DEXTER_FACILITATOR_ENABLED defaults to 0).
# RE-PROBE PASSED Dec 25, 2026 (Alex approved): /supported
# paymentFloorAvailable:true on Base, /verify isValid=true, and a
# $0.005 own-wallet EIP-3009 USDC settlement landed on-chain
# (tx 0xb5ba25c3..., treasury -> main, never earnings; $0.005 not
# $0.01 because treasury USDC balance was 0.005664). Enabled via
# DEXTER_FACILITATOR_ENABLED=1 as FAILOVER-ONLY behind CDP/PayAI
# (see preference order below), never primary. Permit2 probe has
# NOT passed, so "permit2" stays in _DEXTER_BLOCKED_METHODS.
_dexter_client = None
if os.environ.get("DEXTER_FACILITATOR_ENABLED", "0").strip().lower() not in (
    "0", "false", "no", "off",
):
    try:
        _dexter_client = HTTPFacilitatorClient(
            FacilitatorConfig(url="https://x402.dexter.cash")
        )
    except Exception as _exc:  # a broken Dexter setup must not kill the rest
        print(
            f"[facilitator] Dexter client disabled (init failed): {_exc}",
            file=sys.stderr,
        )
        _dexter_client = None
# Transfer methods Dexter must never be routed (probe-gated).
_DEXTER_BLOCKED_METHODS = frozenset({"permit2"})

# Daydreams — NOT keyless in practice: a Dec 5, 2026 probe of /verify
# returned HTTP 401 "Valid Bearer token is required" (an independent
# Nov 2026 probe index saw the same), despite /supported answering
# keyless. The client is therefore built ONLY when a Daydreams auth
# token is present in the environment (Fly secret
# DAYDREAMS_AUTH_TOKEN); without one it stays out of the rotation.
_daydreams_client = None
_daydreams_token = os.environ.get("DAYDREAMS_AUTH_TOKEN")
if _daydreams_token:
    try:
        _daydreams_client = HTTPFacilitatorClient(
            {
                "url": "https://facilitator.daydreams.systems",
                "create_headers": lambda: {
                    "Authorization": f"Bearer {_daydreams_token}"
                },
            }
        )
    except Exception as _exc:
        print(
            f"[facilitator] Daydreams client disabled (init failed): {_exc}",
            file=sys.stderr,
        )
        _daydreams_client = None

# OpenFacilitator — wired Dec 5, 2026 (Alex's call) as the final
# fallback tier: free, open source. Probe settlement before routing
# (worker wallet -> main wallet, $0.01 USDC on Base): FAILED
# Dec 5, 2026 — /verify returned isValid=true three times, but every
# /settle returned success=false, "Facilitator has insufficient ETH
# for gas" (their Base signer wallet is unfunded). NOT routed; the
# client ships DISABLED (OPENFACILITATOR_ENABLED defaults to 0)
# until a probe settlement passes.
_openfacilitator_client = None
if os.environ.get("OPENFACILITATOR_ENABLED", "0").strip().lower() not in (
    "0", "false", "no", "off",
):
    try:
        _openfacilitator_client = HTTPFacilitatorClient(
            FacilitatorConfig(url="https://pay.openfacilitator.io")
        )
    except Exception as _exc:
        print(
            f"[facilitator] OpenFacilitator client disabled (init failed): {_exc}",
            file=sys.stderr,
        )
        _openfacilitator_client = None

# Canonical preference order for the fallback walk (among the clients
# actually enabled): CDP (Base primary — _pick still routes Base to
# it explicitly), PayAI (EURC still prefers it by name — see
# EURC_FACILITATOR_PREFERENCE), Dexter (failover-only behind
# CDP/PayAI, Dec 25, 2026 — never primary, so Bazaar indexing is
# untouched), Daydreams (independent fallback, token-gated above),
# OpenFacilitator (final fallback).
_named_clients = {"payai": (facilitator, frozenset())}
if _FACILITATOR_URL_OVERRIDE:
    # Probe/staging: the override facilitator is the ONLY client.
    _cdp_client = _dexter_client = None
    _daydreams_client = _openfacilitator_client = None
if _cdp_client is not None:
    _named_clients["cdp"] = (_cdp_client, frozenset())
if _dexter_client is not None:
    _named_clients["dexter"] = (_dexter_client, _DEXTER_BLOCKED_METHODS)
if _daydreams_client is not None:
    _named_clients["daydreams"] = (_daydreams_client, frozenset())
if _openfacilitator_client is not None:
    _named_clients["openfacilitator"] = (_openfacilitator_client, frozenset())
_facilitator_clients = [
    (name, _named_clients[name][0], _named_clients[name][1])
    for name in ("cdp", "payai", "dexter", "daydreams", "openfacilitator")
    if name in _named_clients
]
print(
    f"[facilitator] active: {[name for name, _, _ in _facilitator_clients]}",
    file=sys.stderr,
)

for _name, _client, _blocked in _facilitator_clients:
    _install_extension_capture(_client)
_dual_client = DualFacilitatorClient(_facilitator_clients)

# OKX facilitator — added Nov 26, 2026 as a THIRD route (Alex's call:
# scoped OKX.AI A2MCP build — Base service only, starter subset of
# endpoints). OKX buyers pay on X Layer (eip155:196) in USDt0, which
# neither PayAI nor CDP can settle, so X Layer payments are routed by
# network to OKX's own facilitator (see okx_x402.py, a local-only
# module like aws_agentic_commerce.py). Built only when the OKX API
# credentials and X Layer payee are in the environment; without them
# the service runs on PayAI/CDP alone, exactly as before. Credentials
# live in Fly secrets — never in code.
_okx_routing_client = None
try:
    from okx_x402 import build_okx_routing_client

    _okx_routing_client = build_okx_routing_client(_dual_client)
except Exception as _exc:  # a broken OKX setup must not kill Base
    print(
        f"[okx] routing client disabled (init failed): {_exc}",
        file=sys.stderr,
    )
    _okx_routing_client = None
if _okx_routing_client is not None:
    print("[facilitator] active: + okx (eip155:196)", file=sys.stderr)

server = x402ResourceServer(_okx_routing_client or _dual_client)
server.register(network="eip155:8453", server=ExactEvmServerScheme())
if _okx_routing_client is not None:
    server.register(network="eip155:196", server=ExactEvmServerScheme())

# ===== shared HTTP client (free public APIs, no keys) =====

HTTP_TIMEOUT = 15.0
http_client = httpx.AsyncClient(timeout=HTTP_TIMEOUT, follow_redirects=False)

DEXSCREENER = "https://api.dexscreener.com"
LLAMA = "https://api.llama.fi"
YIELDS = "https://yields.llama.fi"
STABLECOINS = "https://stablecoins.llama.fi"
COINGECKO = "https://api.coingecko.com/api/v3"
ENSIDEAS = "https://api.ensideas.com"
ENSDATA = "https://api.ensdata.net"
FNG = "https://api.alternative.me"

# Well-known Base token contracts (verified on-chain to hold code).
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
WETH = "0x4200000000000000000000000000000000000006"
AERO = "0x3f5bF3EdAc59d650D8fDf9657a71F2f904A3a4Ee"
AAVE_POOL = "0xA238Dd80C259a72e81d7e4664a9801593F98d1c5"

# Curated top Base tokens for wallet balance scans. Symbol/decimals are
# immutable on-chain metadata, verified against the contracts.
CURATED_TOKENS = [
    {"address": USDC, "symbol": "USDC", "decimals": 6, "name": "USD Coin"},
    {"address": WETH, "symbol": "WETH", "decimals": 18, "name": "Wrapped Ether"},
    {"address": AERO, "symbol": "AERO", "decimals": 18, "name": "Aerodrome Finance"},
    {"address": "0x2Ae3F1Ec7F1F5012CFEab0185bfc7aa3cf0DEc22", "symbol": "cbETH", "decimals": 18, "name": "Coinbase Wrapped Staked ETH"},
    {"address": "0x50c5725949A6F0c72E6C4a641F24049A917DB0Cb", "symbol": "DAI", "decimals": 18, "name": "Dai Stablecoin"},
    {"address": "0xd9aAEc86B65D86f6A7B5B1b0c42FFA531710b6CA", "symbol": "USDbC", "decimals": 6, "name": "USD Base Coin"},
    {"address": "0x0578d8A44db98B23BF096A382e016e29a5Ce0FFE", "symbol": "HIGHER", "decimals": 18, "name": "Higher"},
]

# ===== Stablecoin price sanity guard (Dec 24, 2026) =====
# Second line of defence after the baseToken pair filter in
# _dex_pairs_for_token (which fixed USDC being priced at the NVDAc
# ~$140.89 quote-side pair price): a KNOWN stablecoin contract priced
# outside its sanity band is upstream / wrong-pair data, never a real
# price to serve. Such pairs are dropped in favour of sane pairs; if
# none remain, callers get an honest stablecoin_price_sanity error
# instead of a silently wrong price. Pair listings that label the
# base token (_trim_pair) null the price and flag the rejection.
# USD stables: $0.90-$1.10. EURC tracks EUR/USD, so its band is wider
# ($0.90-$1.30): outside it the EURC option/price is withheld rather
# than mispriced (a genuine EUR/USD move past $1.30 fails safe).
# Addresses are the contracts already verified/used elsewhere in
# this file (CURATED_TOKENS, EURC, _EXTRA_TOKENS below).
_STABLE_USD_BAND = (0.90, 1.10)
_EURC_USD_BAND = (0.90, 1.30)
_KNOWN_STABLECOINS = {
    USDC.lower(): ("USDC", _STABLE_USD_BAND),
    "0xd9aaec86b65d86f6a7b5b1b0c42ffa531710b6ca": ("USDbC", _STABLE_USD_BAND),
    "0x50c5725949a6f0c72e6c4a641f24049a917db0cb": ("DAI", _STABLE_USD_BAND),
    "0xfde4c96c8593536e31f229ea8f37b2ada2699bb2": ("USDT", _STABLE_USD_BAND),
    "0x00000000efe302beaa2b3e6e1b18d08d69a9012a": ("AUSD", _STABLE_USD_BAND),
    "0xe5020a6d073a794b6e7f05678707de47986fb0b6": ("frxUSD", _STABLE_USD_BAND),
    "0x6bb7a212910682dcfdbd5bcbb3e28fb4e8da10ee": ("GHO", _STABLE_USD_BAND),
    "0x5d3a1ff2b6bab83b63cd9ad0787074081a52ef34": ("USDe", _STABLE_USD_BAND),
    "0x8d58c0c60b8d6b88fa98b291a646db34d0f98258": ("RLUSD", _STABLE_USD_BAND),
    EURC.lower(): ("EURC", _EURC_USD_BAND),
}
# CoinGecko ids for the same assets (utils/coin-price guard).
_KNOWN_STABLECOIN_CG_IDS = {
    "usd-coin": ("USDC", _STABLE_USD_BAND),
    "tether": ("USDT", _STABLE_USD_BAND),
    "dai": ("DAI", _STABLE_USD_BAND),
    "euro-coin": ("EURC", _EURC_USD_BAND),
}


def _stablecoin_sanity(addr, price):
    """None if `price` is sane (or addr is not a known stablecoin);
    else a rejection dict {symbol, rejected_price_usd, sanity_band_usd}.
    A missing/unparseable price for a known stablecoin also rejects:
    it cannot be verified sane."""
    entry = _KNOWN_STABLECOINS.get(str(addr or "").lower())
    if not entry:
        return None
    symbol, (lo, hi) = entry
    try:
        p = float(price)
    except (TypeError, ValueError):
        p = None
    if p is not None and lo <= p <= hi:
        return None
    return {"symbol": symbol, "rejected_price_usd": p,
            "sanity_band_usd": [lo, hi]}


def _stablecoin_guard_error(addr, price, token_key="token"):
    """Honest error dict for an out-of-band known-stablecoin price,
    or None when the price is sane / the token is not a known stable."""
    rej = _stablecoin_sanity(addr, price)
    if not rej:
        return None
    lo, hi = rej["sanity_band_usd"]
    return {
        "error": (
            f"stablecoin price sanity check failed: {rej['symbol']} "
            f"priced at ${rej['rejected_price_usd']} outside the "
            f"${lo:.2f}-${hi:.2f} sanity band; refusing to serve a "
            f"possibly wrong price (upstream/wrong-pair data)"),
        "error_code": "stablecoin_price_sanity",
        token_key: addr,
        **rej,
    }


def _stablecoin_cg_guard_error(coin, price):
    """Guard error for a known stablecoin CoinGecko id, else None."""
    known = _KNOWN_STABLECOIN_CG_IDS.get(str(coin or "").lower())
    if not known:
        return None
    symbol, (lo, hi) = known
    try:
        p = float(price)
    except (TypeError, ValueError):
        p = None
    if p is not None and lo <= p <= hi:
        return None
    return {
        "error": (
            f"stablecoin price sanity check failed: {symbol} priced "
            f"at ${p} outside the ${lo:.2f}-${hi:.2f} sanity band; "
            f"refusing to serve a possibly wrong price "
            f"(upstream/wrong-pair data)"),
        "error_code": "stablecoin_price_sanity",
        "coin": coin, "symbol": symbol,
        "rejected_price_usd": p, "sanity_band_usd": [lo, hi],
    }


def _filter_sane_pairs(pairs, addr):
    """Drop pairs whose priceUsd fails the stablecoin guard for addr.
    Returns (kept_pairs, deepest_rejection_or_None). Non-stablecoin
    tokens pass through untouched."""
    if str(addr or "").lower() not in _KNOWN_STABLECOINS:
        return pairs, None
    kept, rejected = [], []
    for pair in pairs:
        rej = _stablecoin_sanity(addr, pair.get("priceUsd"))
        if rej:
            rejected.append((pair, rej))
        else:
            kept.append(pair)
    if not rejected:
        return kept, None
    def _liq(pr):
        try:
            return float((pr[0].get("liquidity") or {}).get("usd") or 0)
        except (TypeError, ValueError):
            return 0.0
    deepest = max(rejected, key=_liq)
    return kept, deepest[1]


# ===== helpers =====


# ===== upstream hardening (audit Dec 27, 2026) =====
# Capped, redirect-checked upstream JSON fetches; sanitized error
# text (no URLs with keys/query, no long hex secrets); trusted
# client-IP resolution; TTL cache for heavy global payloads.
_UPSTREAM_MAX_BYTES = 16 * 1024 * 1024
_HEAVY_CACHE = {}
_HEAVY_LOCK = None


def _safe_url(url):
    """Origin only (scheme://host[:port]) — safe to echo in errors."""
    from urllib.parse import urlsplit
    try:
        p = urlsplit(str(url))
        if p.scheme and p.hostname:
            port = f":{p.port}" if p.port else ""
            return f"{p.scheme}://{p.hostname}{port}"
    except Exception:
        pass
    return "upstream"


def _safe_err(exc, limit=200):
    """Exception text safe to return to callers: URLs reduced to
    origin, credential-looking assignments and long hex redacted."""
    import re as _re
    text = str(exc)
    text = _re.sub(r"https?://[^\s'\")\]]+",
                   lambda m: _safe_url(m.group(0)), text)
    text = _re.sub(
        r"(?i)(api[_-]?key|token|secret|password|authorization)"
        r"[=: ]+[^\s,;]+", r"\1=<redacted>", text)
    text = _re.sub(r"\b[0-9a-fA-F]{40,}\b", "<redacted>", text)
    return text[:limit]


def _sanitize_upstream_url(url, allow_private=False):
    """Validate + path-quote an upstream URL built by interpolating
    caller input into a fixed-host template. Percent-encodes each
    path segment (so ../, ?, #, %2F in a value cannot traverse or
    inject query), drops fragment/credentials, rejects local hosts.
    Returns the URL or None."""
    import ipaddress as _ipa
    from urllib.parse import quote, unquote, urlsplit, urlunsplit
    try:
        p = urlsplit(str(url))
        host = (p.hostname or "").lower()
        _ = p.port  # raises on a malformed port
    except Exception:
        return None
    if p.scheme not in ("http", "https") or not host:
        return None
    if p.username or p.password:
        return None
    if not allow_private:
        if host == "localhost" or host.endswith(
                (".localhost", ".local", ".internal")):
            return None
        try:
            if not _ipa.ip_address(host).is_global:
                return None
        except ValueError:
            pass
    segs = []
    for seg in p.path.split("/"):
        raw = unquote(seg)
        if raw in (".", ".."):
            # quote() never encodes "." (unreserved): hard-code
            segs.append("%2E" if raw == "." else "%2E%2E")
        else:
            segs.append(quote(raw, safe="-._~:@!$&'()*+,;="))
    return urlunsplit((p.scheme, p.netloc, "/".join(segs), p.query, ""))


async def _capped_json_request(method, url, params=None, json_body=None,
                               headers=None, allow_private=False):
    """One upstream JSON request: 16MiB body cap, redirects followed
    manually for GET only (max 3, each target re-validated, so an
    upstream cannot bounce us to loopback/private). Returns
    (status, data, error); error is None on HTTP 200 + valid JSON."""
    import json as _json
    from urllib.parse import urljoin
    current = _sanitize_upstream_url(url, allow_private=allow_private)
    if current is None:
        return 502, None, "upstream URL rejected"
    for hop in range(4):
        try:
            async with http_client.stream(
                    method, current,
                    params=params if hop == 0 else None,
                    json=json_body if method != "GET" else None,
                    headers=headers, follow_redirects=False) as r:
                if method == "GET" and r.status_code in (
                        301, 302, 303, 307, 308):
                    loc = r.headers.get("location")
                    if loc:
                        nxt = _sanitize_upstream_url(
                            urljoin(current, loc),
                            allow_private=allow_private)
                        if nxt is None:
                            return 502, None, "upstream redirect rejected"
                        current = nxt
                        continue
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > _UPSTREAM_MAX_BYTES:
                        return 502, None, "upstream response too large"
                if r.status_code != 200:
                    return (r.status_code, None,
                            f"upstream HTTP {r.status_code}")
                try:
                    return 200, _json.loads(body), None
                except Exception:
                    return 502, None, "upstream returned non-JSON"
        except Exception as exc:
            return 502, None, _safe_err(exc)
    return 502, None, "upstream redirect loop"


def _sync_get_json_capped(url, params=None, timeout=10.0):
    """Blocking twin of _capped_json_request for import-time FX
    seeds: 2MiB cap, manual validated redirects. Data or None."""
    import json as _json
    from urllib.parse import urljoin
    current = _sanitize_upstream_url(url)
    if current is None:
        return None
    for hop in range(4):
        try:
            with httpx.stream(
                    "GET", current,
                    params=params if hop == 0 else None,
                    timeout=timeout, follow_redirects=False) as r:
                if r.status_code in (301, 302, 303, 307, 308):
                    loc = r.headers.get("location")
                    nxt = (_sanitize_upstream_url(urljoin(current, loc))
                           if loc else None)
                    if nxt is None:
                        return None
                    current = nxt
                    continue
                if r.status_code != 200:
                    return None
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > 2 * 1024 * 1024:
                        return None
                return _json.loads(body)
        except Exception:
            return None
    return None


async def _heavy_cached(url, params, fetch):
    """300s TTL + single-flight for heavy global payloads
    (DeFiLlama /protocols, yields /pools, ...): one upstream fetch
    serves every caller instead of a multi-MB scan per paid call."""
    from urllib.parse import urlsplit
    if params or not urlsplit(str(url)).path.endswith(
            ("/protocols", "/pools", "/v2/chains", "/stablecoins")):
        return await fetch()
    global _HEAVY_LOCK
    import asyncio as _asyncio
    import time as _time
    if _HEAVY_LOCK is None:
        _HEAVY_LOCK = _asyncio.Lock()
    async with _HEAVY_LOCK:
        hit = _HEAVY_CACHE.get(url)
        if hit and _time.time() - hit[0] < 300:
            return hit[1]
        data = await fetch()
        if not (isinstance(data, dict) and "error" in data):
            if len(_HEAVY_CACHE) > 32:
                _HEAVY_CACHE.clear()
            _HEAVY_CACHE[url] = (_time.time(), data)
        return data


def _trusted_client_ip(request):
    """Client IP without trusting client-supplied forwarding headers.
    Loopback peer = consolidated front proxy, which overwrites
    X-Forwarded-For with the Fly-Client-IP it validated; direct on
    Fly, Fly-Client-IP is set by Fly's edge; otherwise socket peer."""
    import ipaddress as _ipa
    import os as _os
    peer = (request.client.host
            if getattr(request, "client", None) else "unknown")

    def _valid(v):
        try:
            return str(_ipa.ip_address((v or "").strip()))
        except Exception:
            return None
    try:
        loopback = _ipa.ip_address(peer).is_loopback
    except Exception:
        loopback = False
    if loopback:
        return _valid((request.headers.get("x-forwarded-for") or "")
                      .split(",")[0]) or peer
    if _os.environ.get("FLY_APP_NAME"):
        return _valid(request.headers.get("fly-client-ip")) or peer
    return peer


async def _get_json(url, params=None):
    """GET a public JSON API. Returns the parsed body, or an error dict."""
    async def _fetch():
        _status, data, err = await _capped_json_request(
            "GET", url, params=params)
        if err:
            return {"error": err, "url": _safe_url(url)}
        return data
    return await _heavy_cached(url, params, _fetch)


def _checksum(addr: str) -> str:
    return Web3.to_checksum_address(addr)


def _addr32(addr: str) -> bytes:
    return b"\x00" * 12 + bytes.fromhex(_checksum(addr)[2:])


def _eth_call(to: str, data_hex: str):
    return w3.eth.call({"to": _checksum(to), "data": data_hex})


def _decode_string(raw: bytes) -> str:
    try:
        return abi_decode(["string"], raw)[0]
    except Exception:
        pass
    try:
        b = abi_decode(["bytes32"], raw)[0]
        return b.split(b"\x00")[0].decode("utf-8", "replace")
    except Exception:
        return raw.hex()


def _decode_uint(raw: bytes) -> int:
    try:
        return int(abi_decode(["uint256"], raw)[0])
    except Exception:
        return int.from_bytes(raw, "big")


def _decode_bool(raw: bytes) -> bool:
    try:
        return bool(abi_decode(["bool"], raw)[0])
    except Exception:
        return raw[-1:] == b"\x01"


# ERC20 / ERC721 function selectors
SEL_NAME = "06fdde03"
SEL_SYMBOL = "95d89b41"
SEL_DECIMALS = "313ce567"
SEL_TOTAL_SUPPLY = "18160ddd"
SEL_BALANCE_OF = "70a08231"
SEL_ALLOWANCE = "dd62ed3e"
SEL_OWNER_OF = "6352211e"
SEL_TOKEN_URI = "c87b56dd"
SEL_SUPPORTS_INTERFACE = "01ffc9a7"


def _erc20_str(token: str, selector: str) -> str:
    return _decode_string(_eth_call(token, "0x" + selector))


def _erc20_uint(token: str, selector: str, args: bytes = b"") -> int:
    return _decode_uint(_eth_call(token, "0x" + selector + args.hex()))


def _erc20_balance(token: str, wallet: str) -> int:
    return _erc20_uint(token, SEL_BALANCE_OF, _addr32(wallet))


def _token_meta(token: str):
    """Best-effort ERC20 name/symbol/decimals. Returns dict; missing fields are None."""
    meta = {"name": None, "symbol": None, "decimals": None}
    for key, sel in (("name", SEL_NAME), ("symbol", SEL_SYMBOL)):
        try:
            meta[key] = _erc20_str(token, sel)
        except Exception:
            pass
    try:
        raw = _eth_call(token, "0x" + SEL_DECIMALS)
        meta["decimals"] = int.from_bytes(raw, "big") if len(raw) == 32 else None
        if meta["decimals"] is not None and meta["decimals"] > 36:
            meta["decimals"] = None
    except Exception:
        pass
    return meta


def _best_pair(pairs):
    """Pick the Dexscreener pair with the most liquidity (best price source)."""
    if not pairs:
        return None
    def liq(p):
        try:
            return float((p.get("liquidity") or {}).get("usd") or 0)
        except Exception:
            return 0.0
    return max(pairs, key=liq)


async def _dex_pairs_for_token(addr: str, any_side: bool = False):
    """DexScreener pairs for a Base token where it is the BASE asset.

    The /tokens endpoint also returns pairs where the token is merely
    the quote currency (e.g. NVDAc/USDC for a USDC query); those pairs'
    priceUsd/marketCap/priceChange describe the OTHER asset, so picking
    the deepest-liquidity pair unfiltered priced USDC at ~$140.89 (the
    NVDAc price) on Dec 24, 2026. Filter to chain=base + baseToken=addr
    so every caller's price/market stats describe the queried token.
    any_side=True keeps the raw cross-chain, either-side list for the
    one endpoint that looks up a pair involving a token on any chain
    (its response labels base/quote explicitly).
    """
    data = await _get_json(f"{DEXSCREENER}/latest/dex/tokens/{addr}")
    if isinstance(data, dict) and "error" in data:
        return data
    pairs = data.get("pairs") if isinstance(data, dict) else None
    if not pairs:
        return {"error": "no DEX pairs found for token", "token": addr}
    if any_side:
        return pairs
    base_pairs = [
        p for p in pairs
        if p.get("chainId") == "base"
        and (p.get("baseToken") or {}).get("address", "").lower()
        == addr.lower()
    ]
    if not base_pairs:
        return {"error": "no DEX pairs found for token", "token": addr}
    base_pairs, rej = _filter_sane_pairs(base_pairs, addr)
    if not base_pairs:
        return _stablecoin_guard_error(
            addr, rej["rejected_price_usd"] if rej else None)
    return base_pairs


async def _eth_price_usd():
    """Live ETH price in USD from the WETH/USDC Dexscreener pair."""
    pairs = await _dex_pairs_for_token(WETH)
    if isinstance(pairs, dict):
        return None
    best = _best_pair(pairs)
    if not best:
        return None
    try:
        return float(best.get("priceUsd"))
    except Exception:
        return None


# ===== Intro offer: first 100 settled calls 50% off (Dec 10, 2026) =====
# Mirrors the Nansen x402 discovery mechanic: every route advertises
# ONE additional accepts entry — the route's primary Base USDC
# (EIP-3009) accept at half price — marked extra.introOffer =
# "first100_50pct". The discount is per payer wallet: a wallet's first
# 100 SETTLED discounted calls are half price; the gate lives in
# DualFacilitatorClient.verify/settle above (verify rejects once the
# allowance is exhausted; settle increments on confirmed success).
# Full-price accepts, amounts and ordering are untouched.
#
# Discounted amount = ceil(full_atomic / 2), floored at $0.01 (10000
# USDC atomic) — and capped at the full amount, so on routes priced
# below $0.01 the discounted accept equals the full price (same as the
# $0.01 routes, where the floor already makes them equal) instead of
# ever exceeding it. A discount accept priced ABOVE the full-price
# accept would be a bug, not an offer.
#
# Our own wallets are ineligible (SELF_PAYERS_EVM, the same set the
# earnings-digest tooling excludes — self-probe payments never count
# as earnings, and they must not consume or use the intro offer):
# verify rejects discounted payments from them; they use the
# full-price accept.
#
# Counts persist in discount_store.json next to this file, following
# the tx_store.json pattern (plain JSON file in the app dir). NOTE:
# fly.toml mounts no volume, so the store is ephemeral — it resets on
# redeploy/restart, exactly like tx_store.json. Followed deliberately
# per the existing pattern; flagged in the build report.
INTRO_OFFER_MARKER = "first100_50pct"
INTRO_OFFER_LIMIT = 100
INTRO_OFFER_MIN_ATOMIC = 10000  # $0.01 in USDC atomic units (6 dp)
SELF_PAYERS_EVM = {
    "0xea0aad6dfa33d6ea4aec842c24d2015e3a4b3175",
    "0x30fc76dcf3baa44c7e743a599b2ae1e0c93e9976",
    "0xd2cd1e4beed4d24c8e4864e5fcd62c8492c2c983",
    "0xa1e0f0a70487d09acf8d56f4ec4e171b23201d3c",
    "0x3672f98919b5fef825ae4e6372de8f124b06f948",
}
_DISCOUNT_STORE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "discount_store.json")
_discount_lock = threading.Lock()
_discount_counts = None  # lazy-loaded dict {payer_lower: settled_count}


def _discount_store_load():
    global _discount_counts
    if _discount_counts is None:
        try:
            with open(_DISCOUNT_STORE_PATH) as _f:
                _data = json.load(_f)
            _discount_counts = {
                str(k).lower()[:128]: max(0, min(int(v), 1000000))
                for k, v in list((_data.get("payers") or {}).items())[:200000]
            }
        except Exception:
            _discount_counts = {}
    return _discount_counts


def _discount_count(payer: str) -> int:
    with _discount_lock:
        return _discount_store_load().get(payer.lower(), 0)


def _discount_save_locked(counts):
    try:
        _tmp = _DISCOUNT_STORE_PATH + ".tmp"
        with open(_tmp, "w") as _f:
            json.dump({"payers": counts}, _f, indent=1, sort_keys=True)
            _f.flush()
            os.fsync(_f.fileno())
        os.replace(_tmp, _DISCOUNT_STORE_PATH)
    except Exception as _exc:
        print(f"[intro] discount store write failed: {_exc}",
              file=sys.stderr)


def _discount_increment(payer: str) -> int:
    with _discount_lock:
        counts = _discount_store_load()
        key = payer.lower()
        if key not in counts and len(counts) >= 200000:
            return INTRO_OFFER_LIMIT  # bounded store; see audit note
        counts[key] = counts.get(key, 0) + 1
        _discount_save_locked(counts)
        return counts[key]


# Reservation ledger (audit Dec 27, 2026): verify used to check the
# count and settle incremented later, so N concurrent verifies at
# count=99 all passed and settled discounted. Verify now reserves a
# slot atomically (count + live reservations < limit); settle
# commits it on success or releases it on failure. Reservations
# expire after 10 minutes so a verify that never settles cannot
# lock a payer out. Persistence stays the ephemeral JSON store
# (no Fly volume): counts reset on redeploy — bounded loss, the
# discount is capped at 50% with a $0.01 floor.
_discount_reservations = {}  # payer -> [expiry_ts, ...]
_DISCOUNT_RESERVATION_TTL = 600


def _discount_reserve(payer: str) -> bool:
    now = time.time()
    with _discount_lock:
        counts = _discount_store_load()
        live = [t for t in _discount_reservations.get(payer, [])
                if t > now]
        if counts.get(payer, 0) + len(live) >= INTRO_OFFER_LIMIT:
            _discount_reservations[payer] = live
            return False
        live.append(now + _DISCOUNT_RESERVATION_TTL)
        _discount_reservations[payer] = live
        if len(_discount_reservations) > 10000:
            for _p in [p for p, ts in _discount_reservations.items()
                       if not ts or max(ts) <= now]:
                _discount_reservations.pop(_p, None)
        return True


def _discount_release(payer: str) -> None:
    now = time.time()
    with _discount_lock:
        live = [t for t in _discount_reservations.get(payer, [])
                if t > now]
        if live:
            live.pop(0)
        if live:
            _discount_reservations[payer] = live
        else:
            _discount_reservations.pop(payer, None)


def _discount_commit(payer: str) -> int:
    """Convert one reservation into a settled discounted call."""
    with _discount_lock:
        now = time.time()
        live = [t for t in _discount_reservations.get(payer, [])
                if t > now]
        if live:
            live.pop(0)
        if live:
            _discount_reservations[payer] = live
        else:
            _discount_reservations.pop(payer, None)
        counts = _discount_store_load()
        if payer not in counts and len(counts) >= 200000:
            return INTRO_OFFER_LIMIT
        counts[payer] = counts.get(payer, 0) + 1
        _discount_save_locked(counts)
        return counts[payer]


def _discounted_usdc_atomic(price_str) -> str:
    """Discounted USDC atomic amount for a route price like '$0.01':
    ceil(full / 2), floored at $0.01, capped at the full amount."""
    full = int(round(float(str(price_str).lstrip("$")) * 1_000_000))
    disc = max(math.ceil(full / 2), INTRO_OFFER_MIN_ATOMIC)
    return str(min(disc, full) if full > 0 else disc)


def _intro_discount_payer(payload, requirements):
    """Payer (lowercased) if this payment targets the intro-discount
    accept (Base USDC + the introOffer extra marker), else None."""
    if str(getattr(requirements, "network", "")) != "eip155:8453":
        return None
    if str(getattr(requirements, "asset", "") or "").lower() != USDC.lower():
        return None
    extra = getattr(requirements, "extra", None)
    if not isinstance(extra, dict) or extra.get("introOffer") != INTRO_OFFER_MARKER:
        return None
    body = getattr(payload, "payload", None)
    if isinstance(body, dict):
        auth = body.get("authorization")
        if isinstance(auth, dict):
            frm = auth.get("from")
            if isinstance(frm, str) and frm:
                return frm.lower()
    return None


def _intro_discount_amount_ok(payload, requirements) -> bool:
    """True when the discounted amount matches the advertised discount
    for the payload's resource. Resources are the route bases built by
    _resource_for; several routes can share one base, so accept a
    match against any of them. Unknown resource -> not ok."""
    res = getattr(payload, "resource", None)
    url = getattr(res, "url", None) if res is not None else None
    if not isinstance(url, str) or not url:
        return False
    expected = {
        _discounted_usdc_atomic(e["price"])
        for e in REGISTRY
        if _resource_for(e["path"]) == url
    }
    return str(getattr(requirements, "amount", "")) in expected


def _intro_discount_check(payload, requirements):
    """VerifyResponse rejection for an ineligible discounted payment,
    or None when the payment is not a discounted one / is eligible."""
    if str(getattr(requirements, "network", "")) != "eip155:8453":
        return None
    if str(getattr(requirements, "asset", "") or "").lower() != USDC.lower():
        return None
    extra = getattr(requirements, "extra", None)
    if not isinstance(extra, dict) or extra.get("introOffer") != INTRO_OFFER_MARKER:
        return None
    payer = _intro_discount_payer(payload, requirements)
    if payer is None:
        return VerifyResponse(
            is_valid=False, invalid_reason="intro_offer_payer_unknown",
            invalid_message="Discounted payment carries no payer address.")
    if payer in SELF_PAYERS_EVM:
        return VerifyResponse(
            is_valid=False, invalid_reason="intro_offer_ineligible_payer",
            invalid_message="This wallet is not eligible for the intro "
                            "offer; use the full-price accept.",
            payer=payer)
    if not _intro_discount_amount_ok(payload, requirements):
        return VerifyResponse(
            is_valid=False, invalid_reason="intro_offer_amount_mismatch",
            invalid_message="Amount does not match the advertised "
                            "intro-offer discount for this resource.",
            payer=payer)
    if not _discount_reserve(payer):
        return VerifyResponse(
            is_valid=False, invalid_reason="intro_offer_exhausted",
            invalid_message="Intro offer used up: this wallet has "
                            "already settled 100 discounted calls.",
            payer=payer)
    return None


# ===== EURC FX rate (USD per EURC) =====
# The EURC accepts option on every route is priced by a DynamicPrice
# callable that reads this cache at request time, so the amount tracks
# the live rate without a restart. The cache is seeded synchronously at
# import (below, right after the helpers) and refreshed hourly by a
# background task started at app startup. A failed refresh keeps the
# last good rate; if the seed fetch fails, no EURC options are built at
# all and the service is USDC-only — a wrong EURC price is never served.
_EURC_FX = {"usd_per_eurc": None, "fetched_at": 0.0, "source": None}
_EURC_FX_REFRESH_SECONDS = 3600
# Defensive only: used if a EURC price is ever requested with an empty
# cache (unreachable while the route builder gates on a seeded rate —
# the builder only adds EURC options after a successful seed). Chosen
# above any EUR/USD level in the float era so it cannot undercharge.
_EURC_FX_LAST_RESORT_USD = 0.90


def _eurc_rate_from_dex_pairs(pairs):
    """USD per EURC from DexScreener pairs where EURC is the base token."""
    if not pairs:
        return None
    base_pairs = [
        p for p in pairs
        if (p.get("baseToken") or {}).get("address", "").lower() == EURC.lower()
    ]
    best = _best_pair(base_pairs)
    if not best:
        return None
    try:
        rate = float(best.get("priceUsd"))
    except Exception:
        return None
    lo, hi = _EURC_USD_BAND
    return rate if lo <= rate <= hi else None


def _eurc_rate_sync_fetch():
    """Blocking USD-per-EURC fetch: DexScreener, then Frankfurter (ECB)."""
    try:
        _data = _sync_get_json_capped(
            f"{DEXSCREENER}/latest/dex/tokens/{EURC}")
        if isinstance(_data, dict):
            rate = _eurc_rate_from_dex_pairs(_data.get("pairs"))
            if rate:
                return rate, "dexscreener"
    except Exception:
        pass
    try:
        _data = _sync_get_json_capped(
            "https://api.frankfurter.app/latest?from=USD&to=EUR")
        if isinstance(_data, dict) and "rates" in _data:
            eur_per_usd = float(_data["rates"]["EUR"])
            rate = 1.0 / eur_per_usd if eur_per_usd else None
            lo, hi = _EURC_USD_BAND
            if rate and lo <= rate <= hi:
                return rate, "frankfurter"
    except Exception:
        pass
    return None, None


async def _eurc_rate_async_fetch():
    """Async twin of _eurc_rate_sync_fetch, via the shared HTTP client."""
    pairs = await _dex_pairs_for_token(EURC)
    if not isinstance(pairs, dict):
        rate = _eurc_rate_from_dex_pairs(pairs)
        if rate:
            return rate, "dexscreener"
    try:
        _data = await _get_json(
            "https://api.frankfurter.app/latest?from=USD&to=EUR")
        if isinstance(_data, dict) and "rates" in _data:
            eur_per_usd = float(_data["rates"]["EUR"])
            rate = 1.0 / eur_per_usd if eur_per_usd else None
            lo, hi = _EURC_USD_BAND
            if rate and lo <= rate <= hi:
                return rate, "frankfurter"
    except Exception:
        pass
    return None, None


def _eurc_seed_fx_cache():
    """Seed the FX cache at import, retrying transient failures.

    Dec 25, 2026 (consolidated cutover): a single seed miss at subprocess
    start disabled an accept leg for the process lifetime, because route
    accepts and _EURC_LIVE are frozen at import and the refresh loop only
    maintains an already-live cache. Retry the seed (3 attempts, 3s/6s
    backoff) before giving up; failure still leaves the cache empty,
    which the route builder treats as 'EURC unavailable' (USDC-only).
    A wrong price is still never served."""
    if not EURC_ENABLED:
        return
    rate, source = None, None
    for _attempt in range(3):
        rate, source = _eurc_rate_sync_fetch()
        if rate:
            break
        if _attempt < 2:
            time.sleep(3 * (_attempt + 1))
    if rate:
        _EURC_FX.update(
            usd_per_eurc=rate, fetched_at=time.time(), source=source
        )
        print(
            f"[eurc] FX seeded: 1 EURC = ${rate:.4f} (via {source})",
            file=sys.stderr,
        )
    else:
        print(
            "[eurc] FX seed fetch failed; serving USDC-only",
            file=sys.stderr,
        )


async def _eurc_fx_refresh_loop():
    """Refresh the EURC FX cache hourly; failures keep the last rate."""
    while True:
        await asyncio.sleep(_EURC_FX_REFRESH_SECONDS)
        try:
            rate, source = await _eurc_rate_async_fetch()
        except Exception:
            rate, source = None, None
        if rate:
            _EURC_FX.update(
                usd_per_eurc=rate, fetched_at=time.time(), source=source
            )
        else:
            print(
                "[eurc] FX refresh failed; keeping last good rate",
                file=sys.stderr,
            )


def _eurc_atomic_amount(usd_price: str):
    """Atomic EURC amount for a USD price string like '$0.01'.

    Converts at the cached rate and rounds UP to the nearest 100
    atomic units (0.0001 EURC) so the EURC option never undercharges
    versus the USD price. (Dec 24, 2026: 0.001 granularity turned a
    ~$1.08 EURC rate into 0.010 EURC for a $0.01 route — ~8%
    overcharge, same family as the USDT 0.001 -> 0.0001 fix in
    _xtoken_atomic_amount/_stable_atomic_amount; 0.0001 caps the
    rounding overcharge at ~$0.0001.)
    """
    rate = _EURC_FX["usd_per_eurc"]
    if not rate or time.time() - _EURC_FX.get("fetched_at", 0) > 6 * 3600:
        # Stale FX must expire (audit Dec 27, 2026): price at the
        # band-low rate so a moved EUR/USD cannot undercharge.
        rate = _EURC_USD_BAND[0]
    usd = float(str(usd_price).lstrip("$"))
    gran = 10 ** (EURC_DECIMALS - 4)
    atomic = math.ceil((usd / rate) * (10 ** EURC_DECIMALS) / gran) * gran
    return str(int(atomic))


def _eurc_dynamic_price(usd_price: str):
    """DynamicPrice callable for one route's EURC accepts option.

    The x402 middleware resolves this per request, so the amount uses
    the freshest cached FX rate. Returns an AssetAmount dict, which the
    EVM exact scheme passes through with our verified EIP-712 domain.
    """
    def _price(_ctx):
        return {
            "amount": _eurc_atomic_amount(usd_price),
            "asset": EURC,
            "extra": {
                "name": EURC_EIP712_NAME,
                "version": EURC_EIP712_VERSION,
            },
        }

    return _price


_eurc_seed_fx_cache()

# ===== Extra USD stablecoins (added Dec 5, 2026, Alex's call) =====
# Generalises the EURC pattern above: each token in _EXTRA_TOKENS gets
# an additional accepts option on every paid route, priced from the
# route's USD price at a live USD rate (DexScreener primary, CoinGecko
# fallback), rounded UP to 0.0001-token granularity so an option never
# undercharges versus the USD price. Rates are cached at import and
# refreshed hourly, exactly like the EURC cache; a token whose seed
# fetch fails is simply not offered — a wrong price is never served.
# Per-token kill switches (AUSD_ENABLED=0 / FRXUSD_ENABLED=0) mirror
# EURC_ENABLED.
#
# EIP-712 domains were verified ON-CHAIN on Dec 5, 2026 (Base RPC
# reads + DOMAIN_SEPARATOR recomputation at chainId 8453):
#   AUSD:   name()="AUSD", decimals()=6, but the EIP-712 domain is
#           ("Agora Dollar", "1") — the on-chain DOMAIN_SEPARATOR
#           matches ONLY that name/version pair. The implementation
#           (0xc1e3C7D486d6A92fBE920232E439EeC2cEb112dA) bytecode
#           contains transferWithAuthorization (0xe3ee160e) and
#           receiveWithAuthorization (0xef55bec6) selectors, and an
#           expired-authorization probe reverts inside the function.
#   frxUSD: name()="Frax USD", version()="1.2.0", decimals()=18;
#           DOMAIN_SEPARATOR recomputation matches ("Frax USD",
#           "1.2.0"); implementation (0x7D412DFC7eEf6b04D0Af258830b203F05598a5a8)
#           bytecode likewise contains both EIP-3009 selectors.
# Addresses are the issuers' published Base deployments (Agora's
# reserve report / BaseScan for AUSD; docs.frax.com for frxUSD).
_EXTRA_TOKENS = {
    "AUSD": {
        "address": "0x00000000eFE302BEAA2b3e6e1b18d08D69a9012a",
        "eip712_name": "Agora Dollar",
        "eip712_version": "1",
        "decimals": 6,
        "enabled_env": "AUSD_ENABLED",
        "band": (0.90, 1.10),
        "method": "eip3009",
    },
    "FRXUSD": {
        "address": "0xE5020A6d073a794B6E7f05678707dE47986Fb0b6",
        "eip712_name": "Frax USD",
        "eip712_version": "1.2.0",
        "decimals": 18,
        "enabled_env": "FRXUSD_ENABLED",
        "band": (0.90, 1.10),
        "method": "eip3009",
    },
    # --- Permit2 group (added Dec 5, 2026, Alex's call) ---
    # USDT, DAI, GHO and USDe have NO EIP-3009 on Base (verified
    # against their BaseScan ABIs in the Dec 5 research; name() and
    # decimals() re-read on-chain Dec 5: USDT "Tether USD"/6,
    # DAI "Dai Stablecoin"/18, GHO "Gho Token"/18, USDe "USDe"/18).
    # They are accepted via the x402 exact scheme's Permit2 transfer
    # method instead: the accepts option carries
    # extra.assetTransferMethod="permit2", the buyer signs a Permit2
    # PermitWitnessTransferFrom whose spender is the
    # x402ExactPermit2Proxy, and the facilitator settles through that
    # proxy. CDP's facilitator docs and PayAI's live /supported both
    # cover Permit2 settlement on Base. A buyer needs a one-time
    # Permit2 allowance for the token (expected; GHO additionally has
    # EIP-2612 permit, so its approval can be gas-sponsored via the
    # eip2612GasSponsoring extension both facilitators advertise).
    # Kill switches: the master PERMIT2_ENABLED=0 turns the whole
    # group off; each token also keeps its own <SYM>_ENABLED switch.
    "USDT": {
        "address": "0xfde4C96c8593536E31F229EA8f37b2ADa2699bb2",
        "eip712_name": None,
        "eip712_version": None,
        "decimals": 6,
        "enabled_env": "USDT_ENABLED",
        "band": (0.95, 1.05),
        "method": "permit2",
    },
    "DAI": {
        "address": "0x50c5725949A6F0c72E6C4a641F24049A917DB0Cb",
        "eip712_name": None,
        "eip712_version": None,
        "decimals": 18,
        "enabled_env": "DAI_ENABLED",
        "band": (0.90, 1.10),
        "method": "permit2",
    },
    "GHO": {
        "address": "0x6bb7a212910682dcfdbd5bcbb3e28fb4e8da10ee",
        "eip712_name": None,
        "eip712_version": None,
        "decimals": 18,
        "enabled_env": "GHO_ENABLED",
        "band": (0.90, 1.10),
        "method": "permit2",
    },
    "USDE": {
        "address": "0x5d3a1Ff2b6BAb83b63cd9AD0787074081a52ef34",
        "eip712_name": None,
        "eip712_version": None,
        "decimals": 18,
        "enabled_env": "USDE_ENABLED",
        "band": (0.90, 1.10),
        "method": "permit2",
    },
    # RLUSD on Base (added Dec 26, 2026, Alex approved all
    # currencies) joins this Permit2 group, NOT the EIP-3009 group:
    # verified on-chain Dec 26, 2026 (public Base RPC) — proxy
    # 0x8d58C0C60B8D6b88Fa98B291a646dB34d0F98258 (Ripple's published
    # Base proxy, docs.ripple.com token-addresses; same proxy on
    # INK/Optimism/Unichain/XRPL EVM), name()=symbol()="RLUSD",
    # decimals()=18, totalSupply ~19.58M, not paused; EIP-1967
    # implementation 0xc2cEfa895842EbC468C154BA8DA1Ab83C3E053b7
    # bytecode contains permit (0xd505accf) + nonces (0x7ecebe00)
    # but NO transferWithAuthorization (0xe3ee160e/0xcf092995),
    # receiveWithAuthorization (0xef55bec6/0x88b7ab63),
    # cancelAuthorization (0x5a049a70) or authorizationState
    # (0xe94a0102) selectors, and expired-authorization eth_calls
    # revert — an EIP-3009 accept would verify at a facilitator yet
    # never settle. Its EIP-712 domain is ("RLUSD", "1"):
    # eip712Domain() reports that pair at chainId 8453 and the
    # recomputed DOMAIN_SEPARATOR matches the contract's
    # 0x15c81c4b...f27 exactly (version() itself reverts); that
    # domain serves EIP-2612 permit, so like GHO its Permit2
    # allowance can be gas-sponsored via eip2612GasSponsoring.
    # PayAI dummy-signature /verify probe Dec 26, 2026: Permit2
    # payload -> invalid_permit2_signature, identical to the live
    # USDT Permit2 control. FX seed sources all price it on Base
    # (DexScreener RLUSD/USDC ~$1.0000, ~$1.97M liquidity;
    # CoinGecko/DefiLlama ~$0.9998). Kill switch: RLUSD_ENABLED=0
    # (master PERMIT2_ENABLED=0 also turns it off). Distinct from
    # the front-door XRPL RLUSD accept (FD_RLUSD_HEX) — same symbol,
    # different network/asset in the manifest.
    "RLUSD": {
        "address": "0x8d58C0C60B8D6b88Fa98B291a646dB34d0F98258",
        "eip712_name": None,
        "eip712_version": None,
        "decimals": 18,
        "enabled_env": "RLUSD_ENABLED",
        "band": (0.90, 1.10),
        "method": "permit2",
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


# Quote assets that make a DexScreener pair a direct peg read: known
# USD stablecoins (EURC excluded — it tracks EUR/USD, not $1).
_USD_STABLE_QUOTES = {
    addr for addr, (_sym, _band) in _KNOWN_STABLECOINS.items()
    if _band == _STABLE_USD_BAND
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
    """USD per token from DexScreener pairs where the token is the base.

    Dec 24, 2026 fix: the deepest pair alone priced Base USDT at
    $1.025 (USDT/GROW, ~$793k) while USDT/USDC pools (~$500k) read
    $0.9992, so USDT payers underpaid ~2.2%. A thin non-stable quote
    must not set the conversion rate: prefer pairs quoted in a known
    USD stablecoin (a direct peg read) and take the
    liquidity-weighted median, never a single pool's price."""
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
        if p.get("chainId") == "base"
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
    (CoinGecko) candidate. Both present: median with the $1 peg, so
    one wrong source cannot move the rate (a genuine depeg both
    sources agree on still passes through). One present: clamp to
    within 1% of peg — a lone thin-pool read must not undercharge."""
    cands = [r for r in (local_rate, global_rate) if r]
    if not cands:
        return None
    if len(cands) == 2:
        if abs(local_rate / global_rate - 1) > 0.02:
            # Local market disagrees with global by >2%: broken or
            # empty local market — withhold the option (seed) or
            # keep the last good rate (refresh), never guess.
            return None
        return sorted([local_rate, global_rate, 1.0])[1]
    return min(max(cands[0], 0.99), 1.01)


def _xtoken_rate_from_coingecko(cfg, data):
    """USD per token from a CoinGecko token_price/base response."""
    try:
        rate = float(data[cfg["address"].lower()]["usd"])
    except Exception:
        return None
    lo, hi = cfg["band"]
    return rate if lo <= rate <= hi else None


def _xtoken_rate_from_defillama(cfg, data):
    """USD per token from a DefiLlama coins.llama.fi prices response.

    Dec 26, 2026: AUSD has no Base DexScreener pairs, so its seed
    depended solely on CoinGecko; consolidated startup seeds all
    rails at once, CoinGecko rate-limits, and AUSD stayed dark for
    the process lifetime. DefiLlama prices Base AUSD reliably, so
    it is the global fallback when CoinGecko misses."""
    try:
        want = f"base:{cfg['address']}".lower()
        coin = next(v for k, v in data["coins"].items()
                    if k.lower() == want)
        rate = float(coin["price"])
        if float(coin.get("confidence") or 0) < 0.5:
            return None
    except Exception:
        return None
    lo, hi = cfg["band"]
    return rate if lo <= rate <= hi else None


def _xtoken_rate_sync_fetch(sym, cfg):
    """Blocking USD-per-token fetch: DexScreener AND CoinGecko,
    combined by _xtoken_combine_rates (median with peg)."""
    local_rate = global_rate = None
    global_src = "coingecko"
    try:
        _data = _sync_get_json_capped(
            f"{DEXSCREENER}/latest/dex/tokens/{cfg['address']}")
        if isinstance(_data, dict):
            local_rate = _xtoken_rate_from_dex_pairs(
                cfg, _data.get("pairs"))
    except Exception:
        pass
    try:
        _data = _sync_get_json_capped(
            "https://api.coingecko.com/api/v3/simple/token_price/base",
            params={"contract_addresses": cfg["address"],
                    "vs_currencies": "usd"})
        if isinstance(_data, dict):
            global_rate = _xtoken_rate_from_coingecko(cfg, _data)
            if global_rate:
                global_src = "coingecko"
    except Exception:
        pass
    if not global_rate:
        try:
            _data = _sync_get_json_capped(
                "https://coins.llama.fi/prices/current/"
                f"base:{cfg['address']}")
            if isinstance(_data, dict):
                global_rate = _xtoken_rate_from_defillama(cfg, _data)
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


async def _xtoken_rate_async_fetch(sym, cfg):
    """Async twin of _xtoken_rate_sync_fetch, via the shared HTTP client."""
    local_rate = global_rate = None
    global_src = "coingecko"
    pairs = await _dex_pairs_for_token(cfg["address"])
    if not isinstance(pairs, dict):
        local_rate = _xtoken_rate_from_dex_pairs(cfg, pairs)
    try:
        _data = await _get_json(
            "https://api.coingecko.com/api/v3/simple/token_price/base",
            params={"contract_addresses": cfg["address"],
                    "vs_currencies": "usd"})
        if isinstance(_data, dict) and "error" not in _data:
            global_rate = _xtoken_rate_from_coingecko(cfg, _data)
            if global_rate:
                global_src = "coingecko"
    except Exception:
        pass
    if not global_rate:
        try:
            _data = await _get_json(
                "https://coins.llama.fi/prices/current/"
                f"base:{cfg['address']}")
            if isinstance(_data, dict) and "error" not in _data:
                global_rate = _xtoken_rate_from_defillama(cfg, _data)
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
    """Seed each enabled token's FX cache at import, retrying failures.

    Dec 25, 2026: consolidated Base came up with ausd_accepted:false
    (pre-cutover true) after a transient DexScreener/CoinGecko seed miss
    at subprocess start; with accepts frozen at import and the refresh
    loop skipping not-live tokens, one miss disabled AUSD until restart.
    Retry only the failed tokens (3 attempts total, 3s/6s backoff).
    A token whose seed still fails stays not-live and is not offered
    (USDC/EURC unaffected); a wrong price is still never served.
    Do NOT flip "live" in the refresh loop instead: routes/middleware
    are built once at import, so health/manifest would claim an accept
    the 402s do not carry."""
    _pending = [(sym, cfg) for sym, cfg in _EXTRA_TOKENS.items()
                if cfg["enabled"]]
    for _attempt in range(3):
        _failed = []
        for sym, cfg in _pending:
            rate, source = _xtoken_rate_sync_fetch(sym, cfg)
            if rate:
                cfg["fx"].update(
                    usd_per_token=rate, fetched_at=time.time(), source=source
                )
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
    last good rate (same contract as the EURC loop)."""
    while True:
        await asyncio.sleep(_TOKEN_FX_REFRESH_SECONDS)
        for sym, cfg in _EXTRA_TOKENS.items():
            if not cfg["live"]:
                continue
            try:
                rate, source = await _xtoken_rate_async_fetch(sym, cfg)
            except Exception:
                rate, source = None, None
            if rate:
                cfg["fx"].update(
                    usd_per_token=rate, fetched_at=time.time(), source=source
                )
            else:
                print(
                    f"[xtoken] {sym} FX refresh failed; keeping last good rate",
                    file=sys.stderr,
                )


def _xtoken_atomic_amount(cfg, usd_price: str):
    """Atomic amount for a USD price string like '$0.01', converted at
    the cached rate and rounded UP to 0.0001-token granularity so the
    option never undercharges versus the USD price. (Dec 24, 2026:
    0.001 granularity turned a sane ~$0.9995 USDT rate into 0.011
    USDT for a $0.01 route — a 10% overcharge; 0.0001 caps the
    rounding overcharge at $0.0001.)"""
    rate = cfg["fx"]["usd_per_token"]
    if not rate or time.time() - cfg["fx"].get("fetched_at", 0) > 6 * 3600:
        rate = cfg["band"][0]  # stale FX expires to band-low (audit)
    usd = float(str(usd_price).lstrip("$"))
    gran = 10 ** (cfg["decimals"] - 4)
    atomic = math.ceil((usd / rate) * (10 ** cfg["decimals"]) / gran) * gran
    return str(int(atomic))


def _xtoken_dynamic_price(sym, usd_price: str):
    """DynamicPrice callable for one route's extra-token accepts option.
    EIP-3009 tokens carry their verified EIP-712 domain in extra,
    exactly as the EURC builder does; Permit2 tokens carry
    extra.assetTransferMethod="permit2" instead."""
    cfg = _EXTRA_TOKENS[sym]

    def _price(_ctx):
        if cfg.get("method") == "permit2":
            # Permit2: no token EIP-712 domain — the buyer signs
            # against the Permit2 contract's domain with the
            # x402ExactPermit2Proxy as spender (x402 exact scheme).
            extra = {"assetTransferMethod": "permit2"}
        else:
            extra = {
                "name": cfg["eip712_name"],
                "version": cfg["eip712_version"],
            }
        return {
            "amount": _xtoken_atomic_amount(cfg, usd_price),
            "asset": cfg["address"],
            "extra": extra,
        }

    return _price


_xtoken_seed_fx_caches()


def _trim_pair(p):
    out = {
        "chain": p.get("chainId"),
        "dex": p.get("dexId"),
        "pair": p.get("pairAddress"),
        "url": p.get("url"),
        "base_token": (p.get("baseToken") or {}).get("symbol"),
        "quote_token": (p.get("quoteToken") or {}).get("symbol"),
        "price_usd": p.get("priceUsd"),
        "price_native": p.get("priceNative"),
        "liquidity_usd": (p.get("liquidity") or {}).get("usd"),
        "volume_24h": (p.get("volume") or {}).get("h24"),
        "market_cap": p.get("marketCap"),
        "fdv": p.get("fdv"),
    }
    # priceUsd describes the BASE token: if that is a known Base
    # stablecoin priced out of band, null + flag it, never ship it.
    if p.get("chainId") == "base":
        rej = _stablecoin_sanity(
            (p.get("baseToken") or {}).get("address"), p.get("priceUsd"))
        if rej:
            out["price_usd"] = None
            out["price_sanity"] = "rejected_out_of_band"
            out["stablecoin_symbol"] = rej["symbol"]
            out["rejected_price_usd"] = rej["rejected_price_usd"]
            out["sanity_band_usd"] = rej["sanity_band_usd"]
    return out


# ===== endpoint registry =====
# Every paid endpoint registers here. The FastAPI routes and the x402
# payment config are both built from this list at the bottom of the file,
# so the two can never drift apart.

REGISTRY = []


def endpoint(path, price, description, category, tags, eid):
    """Decorator: register a paid endpoint."""
    def deco(fn):
        REGISTRY.append({
            "id": eid,
            "path": path,
            "price": price,
            "description": description,
            "category": category,
            "tags": tags,
            "handler": fn,
        })
        return fn
    return deco


# ===== EXISTING v3 ENDPOINTS (same paths, same prices) =====

@endpoint("/defi/gas-tracker", "$0.01",
          "Current Base gas prices (slow/average/fast). Use when checking current gas prices before preparing or timing a transaction. $0.01 USDC per call.",
          "gas", ["gas", "base", "l2", "pricing"], "gas-tracker")
async def gas_tracker():
    """Current Base gas prices (slow/average/fast). Use when checking current gas prices before preparing or timing a transaction. $0.01 USDC per call."""
    block = w3.eth.get_block("latest")
    base_fee = block.get("baseFeePerGas", 0)

    return {
        "base_fee_gwei": round(Web3.from_wei(base_fee, "gwei"), 2),
        "slow": round(Web3.from_wei(int(base_fee * 1.0), "gwei"), 2),
        "average": round(Web3.from_wei(int(base_fee * 1.2), "gwei"), 2),
        "fast": round(Web3.from_wei(int(base_fee * 1.5), "gwei"), 2),
        "block_number": block.number,
        "timestamp": block.timestamp,
    }


@endpoint("/defi/token-price/{token_address}", "$0.01",
          "Get token price via DEX liquidity pool analysis. Use when checking how much liquidity supports an asset or pair before relying on its quoted price. $0.01 USDC per call.",
          "defi", ["token", "base", "defi"], "token-price")
async def token_price(token_address: str):
    """Get token price via DEX liquidity pool analysis. Use when checking how much liquidity supports an asset or pair before relying on its quoted price. $0.01 USDC per call."""
    token = _checksum(token_address)

    code = w3.eth.get_code(token)
    if len(code) == 0:
        return {"error": "Not a contract address"}

    try:
        symbol = _erc20_str(token, SEL_SYMBOL)
        decimals = _erc20_uint(token, SEL_DECIMALS)
        return {
            "token": token,
            "symbol": symbol,
            "decimals": decimals,
            "network": "base",
            "note": "Price data requires DEX pool analysis (integrate Aerodrome/Uniswap subgraph)",
        }
    except Exception as e:
        return {"error": _safe_err(e), "token": token}


@endpoint("/defi/wallet-analyzer/{address}", "$0.01",
          "Analyze wallet activity on Base. Use when reviewing a wallet’s DeFi positions before summarising its on-chain activity. $0.01 USDC per call.",
          "analytics", ["wallet", "base", "analytics"], "wallet-analyzer")
async def wallet_analyzer(address: str):
    """Analyze wallet activity on Base. Use when reviewing a wallet’s DeFi positions before summarising its on-chain activity. $0.01 USDC per call."""
    addr = _checksum(address)

    balance = w3.eth.get_balance(addr)
    tx_count = w3.eth.get_transaction_count(addr)

    return {
        "address": addr,
        "eth_balance": float(Web3.from_wei(balance, "ether")),
        "tx_count": tx_count,
        "network": "base",
        "is_contract": len(w3.eth.get_code(addr)) > 0,
        "analysis": "Basic wallet scan. Full token portfolio requires Alchemy API integration.",
    }


TOKEN_SECURITY_CHECKS = [
    "is_contract", "code_size", "has_code",
    "no_contract_code_flag", "very_small_contract_flag",
    "selfdestruct_opcode_scan", "delegatecall_opcode_scan",
    "risk_score", "risk_level",
]


@endpoint("/defi/token-security/{token_address}", "$0.02",
          "Quick token security check on Base. Use when running a quick security check on a Base token before a deeper review. $0.02 USDC per call.",
          "security", ["token", "security", "base"], "token-security")
async def token_security(token_address: str):
    """Quick token security check on Base. Use when running a quick security check on a Base token before a deeper review. $0.02 USDC per call."""
    stamp = _token_safety_stamp()
    try:
        token = _checksum(token_address)
    except Exception:
        return {"error": "invalid address", "address": token_address,
                "checks_performed": TOKEN_SECURITY_CHECKS,
                "freshness": stamp}

    code = w3.eth.get_code(token)
    code_len = len(code)

    checks = {
        "is_contract": code_len > 0,
        "code_size": code_len,
        "has_code": code_len > 100,
        "risk_flags": [],
    }

    if code_len == 0:
        checks["risk_flags"].append("NO_CONTRACT_CODE")
    if code_len < 200:
        checks["risk_flags"].append("VERY_SMALL_CONTRACT")

    code_hex = code.hex() if code_len > 0 else ""
    dangerous_funcs = ["selfdestruct", "delegatecall"]
    for func in dangerous_funcs:
        if func in code_hex.lower():
            checks["risk_flags"].append(f"HAS_{func.upper()}")

    risk_score = len(checks["risk_flags"]) * 25  # 0-100 scale
    checks["risk_score"] = min(risk_score, 100)
    checks["risk_level"] = "LOW" if risk_score < 25 else "MEDIUM" if risk_score < 50 else "HIGH"

    return {
        "token": token,
        "network": "base",
        "checks": checks,
        "note": "This is a basic static analysis. Full security scan requires GoPlus Security API integration.",
        "freshness": stamp,
    }


@endpoint("/mcp/status", "$0.01",
          "MCP server status. Use when checking whether this service is online before routing calls to it. $0.01 USDC per call.",
          "status", ["status", "mcp"], "mcp-status")
async def mcp_status():
    return {"status": "online", "version": SERVICE_VERSION, "endpoints": len(ORDERED), "paid_endpoints": len(ORDERED), "network": "base", "x402_version": "2.9.0"}


@endpoint("/mcp/tools", "$0.01",
          "MCP tools list. Use when discovering which MCP tools this service exposes before selecting one. $0.01 USDC per call.",
          "status", ["tools", "mcp"], "mcp-tools")
async def mcp_tools():
    # Generated from the registry at request time, so it always matches
    # the live route set.
    return {
        "tools": [
            {"name": e["id"], "price": e["price"].lstrip("$"), "endpoint": e["path"]}
            for e in REGISTRY
        ],
        "pricing_model": "per_call_usdc_on_base",
        "wallet": WALLET_ADDRESS,
        "x402_version": "2.9.0",
    }

# ===== TOKEN DATA (Dexscreener + on-chain ERC20) =====

@endpoint("/tokens/{address}/price", "$0.01",
          "Live USD price of a Base token from DEX pairs. Use when a current price is needed for valuation, comparison, or display. $0.01 USDC per call.",
          "token", ["token", "price", "base"], "token-live-price")
async def token_live_price(address: str):
    pairs = await _dex_pairs_for_token(_checksum(address))
    if isinstance(pairs, dict):
        return pairs
    best = _best_pair(pairs)
    return {
        "token": _checksum(address),
        "price_usd": best.get("priceUsd"),
        "price_native": best.get("priceNative"),
        "pair": best.get("pairAddress"),
        "dex": best.get("dexId"),
        "chain": best.get("chainId"),
        "url": best.get("url"),
        "price_change": best.get("priceChange"),
        "network": "base",
    }


@endpoint("/tokens/{address}/pairs", "$0.01",
          "All DEX pairs for a Base token, with liquidity and volume. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.",
          "token", ["token", "dex", "pairs"], "token-pairs")
async def token_pairs(address: str):
    pairs = await _dex_pairs_for_token(_checksum(address))
    if isinstance(pairs, dict):
        return pairs
    return {
        "token": _checksum(address),
        "pair_count": len(pairs),
        "pairs": [_trim_pair(p) for p in pairs[:20]],
        "network": "base",
    }


@endpoint("/tokens/{address}/market", "$0.01",
          "Market cap, FDV, 24h volume and liquidity for a Base token. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "token", ["token", "market", "mcap"], "token-market")
async def token_market(address: str):
    pairs = await _dex_pairs_for_token(_checksum(address))
    if isinstance(pairs, dict):
        return pairs
    best = _best_pair(pairs)
    return {
        "token": _checksum(address),
        "symbol": (best.get("baseToken") or {}).get("symbol"),
        "price_usd": best.get("priceUsd"),
        "market_cap": best.get("marketCap"),
        "fdv": best.get("fdv"),
        "liquidity_usd": (best.get("liquidity") or {}).get("usd"),
        "volume_24h": (best.get("volume") or {}).get("h24"),
        "volume_6h": (best.get("volume") or {}).get("h6"),
        "volume_1h": (best.get("volume") or {}).get("h1"),
        "pair": best.get("pairAddress"),
        "dex": best.get("dexId"),
        "network": "base",
    }


@endpoint("/tokens/{address}/txns", "$0.01",
          "Buy/sell counts for a Base token across 5m, 1h, 6h and 24h. Use when gauging buying and selling activity around an asset or pool over the stated windows. $0.01 USDC per call.",
          "token", ["token", "transactions", "dex"], "token-txns")
async def token_txns(address: str):
    pairs = await _dex_pairs_for_token(_checksum(address))
    if isinstance(pairs, dict):
        return pairs
    best = _best_pair(pairs)
    return {
        "token": _checksum(address),
        "pair": best.get("pairAddress"),
        "dex": best.get("dexId"),
        "txns": best.get("txns"),
        "volume": best.get("volume"),
        "network": "base",
    }


@endpoint("/tokens/{address}/liquidity", "$0.01",
          "Liquidity per DEX pair for a Base token. Use when checking how much liquidity supports an asset or pair before relying on its quoted price. $0.01 USDC per call.",
          "token", ["token", "liquidity", "dex"], "token-liquidity")
async def token_liquidity(address: str):
    pairs = await _dex_pairs_for_token(_checksum(address))
    if isinstance(pairs, dict):
        return pairs
    return {
        "token": _checksum(address),
        "pairs": [
            {
                "pair": p.get("pairAddress"),
                "dex": p.get("dexId"),
                "liquidity_usd": (p.get("liquidity") or {}).get("usd"),
                "liquidity_base": (p.get("liquidity") or {}).get("base"),
                "liquidity_quote": (p.get("liquidity") or {}).get("quote"),
            }
            for p in pairs[:20]
        ],
        "network": "base",
    }


@endpoint("/tokens/{address}/info", "$0.01",
          "On-chain ERC20 metadata: name, symbol, decimals, total supply. Use when checking supply as part of a token’s market or contract profile. $0.01 USDC per call.",
          "token", ["token", "erc20", "metadata"], "token-info")
async def token_info(address: str):
    token = _checksum(address)
    code = w3.eth.get_code(token)
    if len(code) == 0:
        return {"error": "Not a contract address", "token": token}
    meta = _token_meta(token)
    try:
        supply = _erc20_uint(token, SEL_TOTAL_SUPPLY)
    except Exception:
        supply = None
    return {
        "token": token,
        "name": meta["name"],
        "symbol": meta["symbol"],
        "decimals": meta["decimals"],
        "total_supply_raw": supply,
        "total_supply": (supply / (10 ** meta["decimals"])) if (supply is not None and meta["decimals"] is not None) else None,
        "code_size": len(code),
        "network": "base",
    }


@endpoint("/tokens/{address}/supply", "$0.01",
          "ERC20 total supply for a Base token. Use when checking supply as part of a token’s market or contract profile. $0.01 USDC per call.",
          "token", ["token", "supply", "erc20"], "token-supply")
async def token_supply(address: str):
    token = _checksum(address)
    try:
        supply = _erc20_uint(token, SEL_TOTAL_SUPPLY)
        meta = _token_meta(token)
        dec = meta["decimals"]
        return {
            "token": token,
            "symbol": meta["symbol"],
            "decimals": dec,
            "total_supply_raw": supply,
            "total_supply": (supply / (10 ** dec)) if dec is not None else None,
            "network": "base",
        }
    except Exception as e:
        return {"error": _safe_err(e), "token": token}


@endpoint("/tokens/{address}/name", "$0.01",
          "ERC20 name for a Base token. Use when resolving a token’s full name for identification or display. $0.01 USDC per call.",
          "token", ["token", "erc20"], "token-name")
async def token_name(address: str):
    token = _checksum(address)
    try:
        return {"token": token, "name": _erc20_str(token, SEL_NAME), "network": "base"}
    except Exception as e:
        return {"error": _safe_err(e), "token": token}


@endpoint("/tokens/{address}/symbol", "$0.01",
          "ERC20 symbol for a Base token. Use when resolving a token’s symbol for identification or display. $0.01 USDC per call.",
          "token", ["token", "erc20"], "token-symbol")
async def token_symbol(address: str):
    token = _checksum(address)
    try:
        return {"token": token, "symbol": _erc20_str(token, SEL_SYMBOL), "network": "base"}
    except Exception as e:
        return {"error": _safe_err(e), "token": token}


@endpoint("/tokens/{address}/decimals", "$0.01",
          "ERC20 decimals for a Base token. Use when resolving a token’s decimal places before converting or displaying its raw amounts. $0.01 USDC per call.",
          "token", ["token", "erc20"], "token-decimals")
async def token_decimals(address: str):
    token = _checksum(address)
    try:
        return {"token": token, "decimals": _erc20_uint(token, SEL_DECIMALS), "network": "base"}
    except Exception as e:
        return {"error": _safe_err(e), "token": token}


@endpoint("/tokens/{address}/balance/{wallet}", "$0.01",
          "ERC20 balance of a wallet for a Base token. Use when verifying the amount held by a wallet before preparing a balance-dependent report or workflow. $0.01 USDC per call.",
          "token", ["token", "balance", "wallet"], "token-balance")
async def token_balance(address: str, wallet: str):
    token = _checksum(address)
    w = _checksum(wallet)
    try:
        raw = _erc20_balance(token, w)
        meta = _token_meta(token)
        dec = meta["decimals"]
        return {
            "token": token,
            "symbol": meta["symbol"],
            "wallet": w,
            "balance_raw": raw,
            "balance": (raw / (10 ** dec)) if dec is not None else None,
            "decimals": dec,
            "network": "base",
        }
    except Exception as e:
        return {"error": _safe_err(e), "token": token, "wallet": w}


@endpoint("/tokens/{address}/allowance/{owner}/{spender}", "$0.01",
          "ERC20 allowance a wallet granted to a spender. Use when reviewing the token permissions a wallet has granted before assessing its approval exposure. $0.01 USDC per call.",
          "token", ["token", "allowance", "erc20"], "token-allowance")
async def token_allowance(address: str, owner: str, spender: str):
    token = _checksum(address)
    o = _checksum(owner)
    s = _checksum(spender)
    try:
        args = _addr32(o) + _addr32(s)
        raw = _erc20_uint(token, SEL_ALLOWANCE, args)
        meta = _token_meta(token)
        dec = meta["decimals"]
        return {
            "token": token,
            "symbol": meta["symbol"],
            "owner": o,
            "spender": s,
            "allowance_raw": raw,
            "allowance": (raw / (10 ** dec)) if dec is not None else None,
            "decimals": dec,
            "network": "base",
        }
    except Exception as e:
        return {"error": _safe_err(e), "token": token}


@endpoint("/tokens/{address}/price-change", "$0.01",
          "Price change for a Base token over 5m, 1h, 6h and 24h. Use when checking how a price moved across the stated time windows before describing its momentum. $0.01 USDC per call.",
          "token", ["token", "price", "change"], "token-price-change")
async def token_price_change(address: str):
    pairs = await _dex_pairs_for_token(_checksum(address))
    if isinstance(pairs, dict):
        return pairs
    best = _best_pair(pairs)
    return {
        "token": _checksum(address),
        "price_usd": best.get("priceUsd"),
        "price_change": best.get("priceChange"),
        "pair": best.get("pairAddress"),
        "dex": best.get("dexId"),
        "network": "base",
    }


@endpoint("/tokens/{address}/coingecko", "$0.01",
          "CoinGecko USD price for a Base token contract. Use when a CoinGecko USD price for a Base token contract is needed for valuation or reporting. $0.01 USDC per call.",
          "token", ["token", "price", "coingecko"], "token-coingecko")
async def token_coingecko(address: str):
    token = _checksum(address)
    data = await _get_json(
        f"{COINGECKO}/simple/token_price/base",
        params={"contract_addresses": token, "vs_currencies": "usd"},
    )
    if isinstance(data, dict) and "error" in data:
        return data
    entry = (data or {}).get(token.lower()) or (data or {}).get(token)
    if not entry:
        return {"error": "CoinGecko has no price for this contract", "token": token}
    guard = _stablecoin_guard_error(token, entry.get("usd"))
    if guard:
        return guard
    return {"token": token, "price_usd": entry.get("usd"), "source": "coingecko", "network": "base"}


@endpoint("/tokens/search/{query}", "$0.01",
          "Search DEX pairs by token name, symbol or address. Use when you have a name, symbol, or partial identifier and need to find matching tokens before a detailed lookup. $0.01 USDC per call.",
          "token", ["token", "search", "dex"], "token-search")
async def token_search(query: str):
    data = await _get_json(f"{DEXSCREENER}/latest/dex/search", params={"q": query})
    if isinstance(data, dict) and "error" in data:
        return data
    pairs = (data or {}).get("pairs") or []
    return {"query": query, "pair_count": len(pairs), "pairs": [_trim_pair(p) for p in pairs[:20]]}


@endpoint("/tokens/trending", "$0.01",
          "Top boosted tokens on Dexscreener right now. Use when screening the tokens currently boosted on DexScreener before selecting one for a detailed review. $0.01 USDC per call.",
          "token", ["token", "trending", "dex"], "token-trending")
async def token_trending():
    data = await _get_json(f"{DEXSCREENER}/token-boosts/top/v1")
    if isinstance(data, dict) and "error" in data:
        return data
    items = data if isinstance(data, list) else []
    return {"count": len(items), "tokens": items[:20]}


@endpoint("/tokens/new", "$0.01",
          "Newest token profiles on Dexscreener. Use when screening the newest token profiles on DexScreener before selecting one for a detailed review. $0.01 USDC per call.",
          "token", ["token", "new", "dex"], "token-new")
async def token_new():
    data = await _get_json(f"{DEXSCREENER}/token-profiles/latest/v1")
    if isinstance(data, dict) and "error" in data:
        return data
    items = data if isinstance(data, list) else []
    return {"count": len(items), "tokens": items[:20]}


@endpoint("/tokens/boosts", "$0.01",
          "Latest boosted tokens on Dexscreener. Use when screening the latest boosted tokens on DexScreener before selecting one for a detailed review. $0.01 USDC per call.",
          "token", ["token", "boosts", "dex"], "token-boosts")
async def token_boosts():
    data = await _get_json(f"{DEXSCREENER}/token-boosts/latest/v1")
    if isinstance(data, dict) and "error" in data:
        return data
    items = data if isinstance(data, list) else []
    return {"count": len(items), "tokens": items[:20]}


# ===== WALLET ANALYTICS (on-chain + Dexscreener) =====

@endpoint("/wallets/{address}/balance", "$0.01",
          "ETH balance of a Base wallet. Use when verifying the amount held by a wallet before preparing a balance-dependent report or workflow. $0.01 USDC per call.",
          "wallet", ["wallet", "balance", "base"], "wallet-balance")
async def wallet_balance(address: str):
    addr = _checksum(address)
    bal = w3.eth.get_balance(addr)
    return {
        "address": addr,
        "eth_balance": float(Web3.from_wei(bal, "ether")),
        "eth_balance_wei": bal,
        "network": "base",
    }


@endpoint("/wallets/{address}/nonce", "$0.01",
          "Transaction count (nonce) of a Base wallet. Use when checking an address’s transaction count before preparing or diagnosing a transaction. $0.01 USDC per call.",
          "wallet", ["wallet", "nonce", "base"], "wallet-nonce")
async def wallet_nonce(address: str):
    addr = _checksum(address)
    return {
        "address": addr,
        "tx_count": w3.eth.get_transaction_count(addr),
        "network": "base",
    }


@endpoint("/wallets/{address}/is-contract", "$0.01",
          "Whether a Base address is a smart contract. Use when determining whether an address is a smart contract before choosing how to interact with it. $0.01 USDC per call.",
          "wallet", ["wallet", "contract", "base"], "wallet-is-contract")
async def wallet_is_contract(address: str):
    addr = _checksum(address)
    code = w3.eth.get_code(addr)
    return {"address": addr, "is_contract": len(code) > 0, "code_size": len(code), "network": "base"}


@endpoint("/wallets/{address}/code", "$0.01",
          "Bytecode size and hash for a Base address. Use when checking whether an address contains contract code and what that code’s size or hash is. $0.01 USDC per call.",
          "wallet", ["wallet", "code", "base"], "wallet-code")
async def wallet_code(address: str):
    addr = _checksum(address)
    code = w3.eth.get_code(addr)
    return {
        "address": addr,
        "code_size": len(code),
        "code_keccak": Web3.keccak(bytes(code)).hex() if len(code) > 0 else None,
        "is_contract": len(code) > 0,
        "network": "base",
    }


@endpoint("/wallets/{address}/tokens", "$0.02",
          "Balances of the top Base tokens for a wallet. Use when inventorying the token balances held by a wallet before valuing or analysing them. $0.02 USDC per call.",
          "wallet", ["wallet", "tokens", "portfolio"], "wallet-tokens")
async def wallet_tokens(address: str):
    addr = _checksum(address)
    out = []
    for t in CURATED_TOKENS:
        try:
            raw = _erc20_balance(t["address"], addr)
        except Exception:
            continue
        out.append({
            "token": t["address"],
            "symbol": t["symbol"],
            "name": t["name"],
            "decimals": t["decimals"],
            "balance_raw": raw,
            "balance": raw / (10 ** t["decimals"]),
        })
    return {"address": addr, "tokens": out, "token_count": len(out), "network": "base"}


@endpoint("/wallets/{address}/portfolio", "$0.02",
          "USD portfolio value of a Base wallet (ETH + top tokens). Use when building a current wallet or account profile before analysing its holdings or activity. $0.02 USDC per call.",
          "wallet", ["wallet", "portfolio", "usd"], "wallet-portfolio")
async def wallet_portfolio(address: str):
    addr = _checksum(address)
    eth_bal = float(Web3.from_wei(w3.eth.get_balance(addr), "ether"))
    eth_price = await _eth_price_usd()
    holdings = []
    total_usd = (eth_bal * eth_price) if eth_price else 0.0
    holdings.append({
        "token": "ETH", "symbol": "ETH", "balance": eth_bal,
        "price_usd": eth_price, "value_usd": (eth_bal * eth_price) if eth_price else None,
    })
    # Prices for the curated tokens, fetched concurrently.
    async def _price_for(t):
        pairs = await _dex_pairs_for_token(t["address"])
        if isinstance(pairs, dict):
            return t, None
        best = _best_pair(pairs)
        try:
            return t, float(best.get("priceUsd"))
        except Exception:
            return t, None
    priced = await asyncio.gather(*[_price_for(t) for t in CURATED_TOKENS])
    for t, price in priced:
        try:
            raw = _erc20_balance(t["address"], addr)
        except Exception:
            continue
        bal = raw / (10 ** t["decimals"])
        value = (bal * price) if (price is not None) else None
        if value:
            total_usd += value
        holdings.append({
            "token": t["address"], "symbol": t["symbol"], "balance": bal,
            "price_usd": price, "value_usd": value,
        })
    return {
        "address": addr,
        "eth_price_usd": eth_price,
        "total_value_usd": round(total_usd, 2),
        "holdings": holdings,
        "network": "base",
    }


@endpoint("/wallets/{address}/ens", "$0.01",
          "Reverse ENS name for a Base wallet address. Use when building a current account or address profile before analysing its holdings, state, or activity. $0.01 USDC per call.",
          "wallet", ["wallet", "ens", "name"], "wallet-ens")
async def wallet_ens(address: str):
    addr = _checksum(address)
    data = await _get_json(f"{ENSDATA}/{addr}")
    if isinstance(data, dict) and "upstream HTTP 404" in str(data.get("error", "")):
        # No ENS name for this address: a valid answer, not an error.
        return {"address": addr, "ens_name": None, "avatar": None, "network": "base"}
    if isinstance(data, dict) and "error" in data:
        return data
    name = (data or {}).get("name") or (data or {}).get("ens") or (data or {}).get("displayName")
    return {"address": addr, "ens_name": name, "avatar": (data or {}).get("avatar"), "network": "base"}


@endpoint("/wallets/{address}/eth-value", "$0.01",
          "USD value of a Base wallet's ETH balance. Use when building a current account or address profile before analysing its holdings, state, or activity. $0.01 USDC per call.",
          "wallet", ["wallet", "eth", "usd"], "wallet-eth-value")
async def wallet_eth_value(address: str):
    addr = _checksum(address)
    eth_bal = float(Web3.from_wei(w3.eth.get_balance(addr), "ether"))
    eth_price = await _eth_price_usd()
    return {
        "address": addr,
        "eth_balance": eth_bal,
        "eth_price_usd": eth_price,
        "value_usd": (round(eth_bal * eth_price, 2) if eth_price else None),
        "network": "base",
    }


@endpoint("/wallets/{address}/token-count", "$0.01",
          "How many of the top Base tokens a wallet holds. Use when counting how many tracked tokens a wallet holds before a fuller portfolio lookup. $0.01 USDC per call.",
          "wallet", ["wallet", "tokens", "count"], "wallet-token-count")
async def wallet_token_count(address: str):
    addr = _checksum(address)
    held = []
    for t in CURATED_TOKENS:
        try:
            raw = _erc20_balance(t["address"], addr)
        except Exception:
            continue
        if raw > 0:
            held.append(t["symbol"])
    return {"address": addr, "tokens_held": len(held), "symbols": held, "network": "base"}


@endpoint("/wallets/{address}/usdc-balance", "$0.01",
          "USDC balance of a Base wallet. Use when verifying a wallet’s USDC balance before preparing a balance-dependent report or workflow. $0.01 USDC per call.",
          "wallet", ["wallet", "usdc", "balance"], "wallet-usdc-balance")
async def wallet_usdc_balance(address: str):
    addr = _checksum(address)
    raw = _erc20_balance(USDC, addr)
    return {"address": addr, "symbol": "USDC", "balance": raw / 1e6, "balance_raw": raw, "network": "base"}


@endpoint("/wallets/{address}/weth-balance", "$0.01",
          "WETH balance of a Base wallet. Use when verifying a wallet’s WETH balance before preparing a balance-dependent report or workflow. $0.01 USDC per call.",
          "wallet", ["wallet", "weth", "balance"], "wallet-weth-balance")
async def wallet_weth_balance(address: str):
    addr = _checksum(address)
    raw = _erc20_balance(WETH, addr)
    return {"address": addr, "symbol": "WETH", "balance": raw / 1e18, "balance_raw": raw, "network": "base"}


@endpoint("/wallets/{address}/aero-balance", "$0.01",
          "AERO balance of a Base wallet. Use when verifying a wallet’s AERO balance before preparing a balance-dependent report or workflow. $0.01 USDC per call.",
          "wallet", ["wallet", "aero", "balance"], "wallet-aero-balance")
async def wallet_aero_balance(address: str):
    addr = _checksum(address)
    raw = _erc20_balance(AERO, addr)
    return {"address": addr, "symbol": "AERO", "balance": raw / 1e18, "balance_raw": raw, "network": "base"}

# ===== DEX DATA (Dexscreener + Uniswap V3 on-chain + DeFiLlama) =====

@endpoint("/dex/pairs/{chain}/{pair}", "$0.01",
          "Detail for one DEX pair by chain and pair address. Use when inspecting a trading pair or pool’s price, liquidity, and activity before relying on its quote. $0.01 USDC per call.",
          "dex", ["dex", "pair"], "dex-pair")
async def dex_pair(chain: str, pair: str):
    data = await _get_json(f"{DEXSCREENER}/latest/dex/pairs/{chain}/{_checksum(pair)}")
    if isinstance(data, dict) and "error" in data:
        return data
    pairs = (data or {}).get("pairs") or []
    if not pairs:
        return {"error": "pair not found", "chain": chain, "pair": pair}
    return {"chain": chain, "pair": _trim_pair(pairs[0]), "network": "base"}


@endpoint("/dex/search/{query}", "$0.01",
          "Search DEX pairs by token name, symbol or address. Use when you have a name, symbol, or partial identifier and need to find matching DEX pairs before a detailed lookup. $0.01 USDC per call.",
          "dex", ["dex", "search", "pairs"], "dex-search")
async def dex_search(query: str):
    data = await _get_json(f"{DEXSCREENER}/latest/dex/search", params={"q": query})
    if isinstance(data, dict) and "error" in data:
        return data
    pairs = (data or {}).get("pairs") or []
    return {"query": query, "pair_count": len(pairs), "pairs": [_trim_pair(p) for p in pairs[:20]]}


@endpoint("/dex/trending", "$0.01",
          "Top boosted DEX pairs right now. Use when screening currently promoted or active DEX listings before a detailed review. $0.01 USDC per call.",
          "dex", ["dex", "trending"], "dex-trending")
async def dex_trending():
    data = await _get_json(f"{DEXSCREENER}/token-boosts/top/v1")
    if isinstance(data, dict) and "error" in data:
        return data
    items = data if isinstance(data, list) else []
    return {"count": len(items), "tokens": items[:20]}


@endpoint("/dex/latest-profiles", "$0.01",
          "Newest token profiles on Dexscreener. Use when discovering newly listed token profiles before selecting one for a detailed review. $0.01 USDC per call.",
          "dex", ["dex", "profiles", "new"], "dex-latest-profiles")
async def dex_latest_profiles():
    data = await _get_json(f"{DEXSCREENER}/token-profiles/latest/v1")
    if isinstance(data, dict) and "error" in data:
        return data
    items = data if isinstance(data, list) else []
    return {"count": len(items), "tokens": items[:20]}


@endpoint("/dex/latest-boosts", "$0.01",
          "Latest boosted tokens on Dexscreener. Use when screening promoted tokens or pairs before selecting one for a detailed review. $0.01 USDC per call.",
          "dex", ["dex", "boosts"], "dex-latest-boosts")
async def dex_latest_boosts():
    data = await _get_json(f"{DEXSCREENER}/token-boosts/latest/v1")
    if isinstance(data, dict) and "error" in data:
        return data
    items = data if isinstance(data, list) else []
    return {"count": len(items), "tokens": items[:20]}


_UNI_POOL_ABI = [
    {"inputs": [], "name": "slot0", "outputs": [
        {"name": "sqrtPriceX96", "type": "uint160"}, {"name": "tick", "type": "int24"},
        {"name": "observationIndex", "type": "uint16"}, {"name": "observationCardinality", "type": "uint16"},
        {"name": "observationCardinalityNext", "type": "uint16"}, {"name": "feeProtocol", "type": "uint8"},
        {"name": "unlocked", "type": "bool"}], "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "liquidity", "outputs": [{"name": "", "type": "uint128"}], "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "token0", "outputs": [{"name": "", "type": "address"}], "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "token1", "outputs": [{"name": "", "type": "address"}], "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "fee", "outputs": [{"name": "", "type": "uint24"}], "stateMutability": "view", "type": "function"},
]


def _uni_pool_contract(pool: str):
    return w3.eth.contract(address=_checksum(pool), abi=_UNI_POOL_ABI)


@endpoint("/dex/pool/{pool}/info", "$0.01",
          "Uniswap V3 pool state: tokens, fee, liquidity, tick. Use when checking how much liquidity supports an asset or pair before relying on its quoted price. $0.01 USDC per call.",
          "dex", ["dex", "uniswap", "pool"], "dex-pool-info")
async def dex_pool_info(pool: str):
    try:
        p = _uni_pool_contract(pool)
    except Exception:
        return {"error": "invalid pool address", "pool": pool}
    try:
        slot0 = p.functions.slot0().call()
        liq = p.functions.liquidity().call()
        t0 = p.functions.token0().call()
        t1 = p.functions.token1().call()
        fee = p.functions.fee().call()
        m0 = _token_meta(t0)
        m1 = _token_meta(t1)
        return {
            "pool": _checksum(pool),
            "token0": {"address": t0, "symbol": m0["symbol"], "decimals": m0["decimals"]},
            "token1": {"address": t1, "symbol": m1["symbol"], "decimals": m1["decimals"]},
            "fee": fee,
            "fee_percent": fee / 10000,
            "liquidity": liq,
            "tick": slot0[1],
            "sqrt_price_x96": str(slot0[0]),
            "unlocked": slot0[6],
            "network": "base",
        }
    except Exception as e:
        return {"error": _safe_err(e), "pool": pool}


@endpoint("/dex/pool/{pool}/price", "$0.01",
          "Implied price from a Uniswap V3 pool, both directions. Use when a current price is needed for valuation, comparison, or display. $0.01 USDC per call.",
          "dex", ["dex", "uniswap", "price"], "dex-pool-price")
async def dex_pool_price(pool: str):
    try:
        p = _uni_pool_contract(pool)
    except Exception:
        return {"error": "invalid pool address", "pool": pool}
    try:
        slot0 = p.functions.slot0().call()
        t0 = p.functions.token0().call()
        t1 = p.functions.token1().call()
        m0 = _token_meta(t0)
        m1 = _token_meta(t1)
        d0 = m0["decimals"] if m0["decimals"] is not None else 18
        d1 = m1["decimals"] if m1["decimals"] is not None else 18
        ratio = (slot0[0] / 2**96) ** 2
        price0_in_1 = ratio * 10 ** (d0 - d1)
        price1_in_0 = (1.0 / price0_in_1) if price0_in_1 else None
        return {
            "pool": _checksum(pool),
            "token0": {"address": t0, "symbol": m0["symbol"], "decimals": d0},
            "token1": {"address": t1, "symbol": m1["symbol"], "decimals": d1},
            "tick": slot0[1],
            "price_token0_in_token1": price0_in_1,
            "price_token1_in_token0": price1_in_0,
            "network": "base",
        }
    except Exception as e:
        return {"error": _safe_err(e), "pool": pool}


@endpoint("/dex/volume", "$0.01",
          "24h trading volume across tracked DEXs. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.",
          "dex", ["dex", "volume"], "dex-volume")
async def dex_volume():
    data = await _get_json(f"{LLAMA}/overview/dexs", params={"excludeTotalDataChart": "true", "excludeTotalDataChartBreakdown": "true"})
    if isinstance(data, dict) and "error" in data:
        return data
    protocols = (data or {}).get("protocols") or []
    top = sorted(protocols, key=lambda x: float(x.get("total24h") or 0), reverse=True)[:10]
    total = sum(float(x.get("total24h") or 0) for x in protocols)
    return {
        "total_24h_usd": total,
        "top_dexs": [
            {"name": x.get("name"), "volume_24h_usd": x.get("total24h"), "volume_7d_usd": x.get("total7d")}
            for x in top
        ],
    }


@endpoint("/dex/volume/base", "$0.01",
          "24h DEX trading volume on Base. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.",
          "dex", ["dex", "volume", "base"], "dex-volume-base")
async def dex_volume_base():
    data = await _get_json(f"{LLAMA}/overview/dexs/Base", params={"excludeTotalDataChart": "true", "excludeTotalDataChartBreakdown": "true"})
    if isinstance(data, dict) and "error" in data:
        return data
    protocols = (data or {}).get("protocols") or []
    top = sorted(protocols, key=lambda x: float(x.get("total24h") or 0), reverse=True)[:10]
    total = sum(float(x.get("total24h") or 0) for x in protocols)
    return {
        "chain": "Base",
        "total_24h_usd": total,
        "top_dexs": [
            {"name": x.get("name"), "volume_24h_usd": x.get("total24h"), "volume_7d_usd": x.get("total7d")}
            for x in top
        ],
    }


@endpoint("/dex/volume/{protocol}", "$0.01",
          "Volume summary for one DEX protocol. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.",
          "dex", ["dex", "volume", "protocol"], "dex-volume-protocol")
async def dex_volume_protocol(protocol: str):
    # /dex/volume/{chain} is registered later with the identical path
    # shape, so FastAPI never reaches it: chain names land here.
    # Route them to the chain overview instead of summary/dexs/<chain>
    # (which 400s upstream and surfaced as a paid-call 502).
    _chains = {"base": "Base", "ethereum": "Ethereum",
               "arbitrum": "Arbitrum", "solana": "Solana", "bsc": "BSC",
               "polygon": "Polygon", "optimism": "Optimism",
               "avalanche": "Avalanche"}
    if protocol.lower() in _chains:
        return await dex_volume_chain(_chains[protocol.lower()])
    data = await _get_json(f"{LLAMA}/summary/dexs/{protocol}")
    if isinstance(data, dict) and "error" in data:
        return data
    if not isinstance(data, dict) or not data:
        return {"error": "protocol not found", "protocol": protocol}
    return {
        "protocol": protocol,
        "name": data.get("name"),
        "volume_24h_usd": data.get("total24h"),
        "volume_7d_usd": data.get("total7d"),
        "volume_30d_usd": data.get("total30d"),
        "chains": data.get("chains"),
    }


@endpoint("/dex/fees/{protocol}", "$0.01",
          "Fee and revenue summary for one protocol. Use when inspecting DEX pair or pool data before relying on a price, liquidity figure, or trading-activity view. $0.01 USDC per call.",
          "dex", ["dex", "fees", "protocol"], "dex-fees-protocol")
async def dex_fees_protocol(protocol: str):
    data = await _get_json(f"{LLAMA}/summary/fees/{protocol}")
    if isinstance(data, dict) and "error" in data:
        return data
    if not isinstance(data, dict) or not data:
        return {"error": "protocol not found", "protocol": protocol}
    return {
        "protocol": protocol,
        "name": data.get("name"),
        "fees_24h_usd": data.get("total24h"),
        "fees_7d_usd": data.get("total7d"),
        "revenue_24h_usd": data.get("totalRevenue24h"),
        "chains": data.get("chains"),
    }


@endpoint("/dex/top", "$0.01",
          "Top 10 DEXs by 24h volume. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.",
          "dex", ["dex", "top", "volume"], "dex-top")
async def dex_top():
    data = await _get_json(f"{LLAMA}/overview/dexs", params={"excludeTotalDataChart": "true", "excludeTotalDataChartBreakdown": "true"})
    if isinstance(data, dict) and "error" in data:
        return data
    protocols = (data or {}).get("protocols") or []
    top = sorted(protocols, key=lambda x: float(x.get("total24h") or 0), reverse=True)[:10]
    return {
        "top_dexs": [
            {"rank": i + 1, "name": x.get("name"), "volume_24h_usd": x.get("total24h")}
            for i, x in enumerate(top)
        ],
    }


# ===== CHAIN / BLOCKS / TRANSACTIONS / GAS =====

def _block_dict(block):
    return {
        "number": block.number,
        "hash": block.hash.hex(),
        "parent_hash": block.parentHash.hex(),
        "timestamp": block.timestamp,
        "miner": block.miner,
        "gas_used": block.gasUsed,
        "gas_limit": block.gasLimit,
        "base_fee_per_gas": block.get("baseFeePerGas"),
        "tx_count": len(block.transactions),
        "size": block.get("size"),
    }


@endpoint("/chain/block/latest", "$0.01",
          "Latest Base block with gas and transaction count. Use when anchoring a workflow to the chain’s current block or ledger state. $0.01 USDC per call.",
          "chain", ["chain", "block", "latest"], "chain-block-latest")
async def chain_block_latest():
    return _block_dict(w3.eth.get_block("latest"))


@endpoint("/chain/block/{number}", "$0.01",
          "Base block by number. Use when retrieving a block or ledger already identified by its number or slot. $0.01 USDC per call.",
          "chain", ["chain", "block"], "chain-block")
async def chain_block(number: str):
    try:
        n = int(number)
    except ValueError:
        return {"error": "block number must be an integer", "number": number}
    try:
        return _block_dict(w3.eth.get_block(n))
    except Exception as e:
        return {"error": _safe_err(e), "number": n}


@endpoint("/chain/block/{number}/transactions", "$0.01",
          "Transaction hashes in a Base block. Use when listing the transactions included in a known block before selecting one for a detailed lookup. $0.01 USDC per call.",
          "chain", ["chain", "block", "transactions"], "chain-block-txs")
async def chain_block_txs(number: str):
    try:
        n = int(number)
    except ValueError:
        return {"error": "block number must be an integer", "number": number}
    try:
        block = w3.eth.get_block(n, full_transactions=False)
        txs = [t.hex() if hasattr(t, "hex") else str(t) for t in block.transactions]
        return {"block": n, "tx_count": len(txs), "transactions": txs[:100]}
    except Exception as e:
        return {"error": _safe_err(e), "number": n}


def _tx_dict(tx):
    return {
        "hash": tx.hash.hex(),
        "from": tx["from"],
        "to": tx.get("to"),
        "value_eth": float(Web3.from_wei(tx.value, "ether")),
        "value_wei": tx.value,
        "gas": tx.gas,
        "gas_price_gwei": round(Web3.from_wei(tx.gasPrice, "gwei"), 4) if tx.get("gasPrice") else None,
        "nonce": tx.nonce,
        "block_number": tx.get("blockNumber"),
        "transaction_index": tx.get("transactionIndex"),
        "input_length_bytes": (len(tx.input) - 2) // 2 if tx.get("input") else 0,
    }


@endpoint("/chain/transaction/{hash}", "$0.01",
          "Detail for a Base transaction. Use when tracing what a known transaction did after its hash or signature is available. $0.01 USDC per call.",
          "chain", ["chain", "transaction"], "chain-transaction")
async def chain_transaction(hash: str):
    try:
        return _tx_dict(w3.eth.get_transaction(hash))
    except Exception as e:
        return {"error": _safe_err(e), "hash": hash}


@endpoint("/chain/transaction/{hash}/receipt", "$0.01",
          "Receipt for a Base transaction: status, gas used, logs. Use when confirming a transaction’s execution outcome and gas use after it has been submitted. $0.01 USDC per call.",
          "chain", ["chain", "transaction", "receipt"], "chain-tx-receipt")
async def chain_tx_receipt(hash: str):
    try:
        r = w3.eth.get_transaction_receipt(hash)
        return {
            "hash": r.transactionHash.hex(),
            "block_number": r.blockNumber,
            "status": r.status,
            "gas_used": r.gasUsed,
            "contract_address": r.get("contractAddress"),
            "log_count": len(r.logs),
            "logs": [
                {
                    "address": l.address,
                    "topics": [t.hex() for t in l.topics],
                    "data": l.data.hex() if hasattr(l.data, "hex") else str(l.data),
                    "log_index": l.logIndex,
                }
                for l in r.logs[:20]
            ],
        }
    except Exception as e:
        return {"error": _safe_err(e), "hash": hash}


@endpoint("/chain/transaction/{hash}/logs", "$0.01",
          "Event logs for a Base transaction (from its receipt). Use when inspecting the event logs emitted by a transaction during debugging or analysis. $0.01 USDC per call.",
          "chain", ["chain", "transaction", "logs"], "chain-tx-logs")
async def chain_tx_logs(hash: str):
    try:
        r = w3.eth.get_transaction_receipt(hash)
        return {
            "hash": hash,
            "log_count": len(r.logs),
            "logs": [
                {
                    "address": l.address,
                    "topics": [t.hex() for t in l.topics],
                    "data": l.data.hex() if hasattr(l.data, "hex") else str(l.data),
                    "block_number": l.blockNumber,
                    "log_index": l.logIndex,
                }
                for l in r.logs
            ],
        }
    except Exception as e:
        return {"error": _safe_err(e), "hash": hash}


@endpoint("/chain/transaction/{hash}/input", "$0.01",
          "Decoded input data for a Base transaction. Use when inspecting a transaction’s call data or function selector during debugging or analysis. $0.01 USDC per call.",
          "chain", ["chain", "transaction", "input"], "chain-tx-input")
async def chain_tx_input(hash: str):
    try:
        tx = w3.eth.get_transaction(hash)
        data = tx.input.hex() if hasattr(tx.input, "hex") else str(tx.input)
        return {
            "hash": hash,
            "function_selector": data[:10] if len(data) >= 10 else None,
            "input": data,
            "input_length_bytes": (len(data) - 2) // 2 if data.startswith("0x") else len(data) // 2,
            "value_eth": float(Web3.from_wei(tx.value, "ether")),
            "from": tx["from"],
            "to": tx.get("to"),
        }
    except Exception as e:
        return {"error": _safe_err(e), "hash": hash}


@endpoint("/chain/gas/fee-history", "$0.01",
          "Base fee history for the last 10 blocks. Use when checking whether current fees are typical by comparing them with recent blocks. $0.01 USDC per call.",
          "chain", ["chain", "gas", "fees"], "chain-fee-history")
async def chain_fee_history():
    fh = w3.eth.fee_history(10, "latest", [25, 50, 75])
    return {
        "oldest_block": fh["oldestBlock"],
        "base_fee_per_gas_gwei": [round(Web3.from_wei(int(x), "gwei"), 4) for x in fh["baseFeePerGas"]],
        "gas_used_ratio": fh.get("gasUsedRatio"),
        "reward_gwei": [
            [round(Web3.from_wei(int(v), "gwei"), 4) for v in row]
            for row in (fh.get("reward") or [])
        ],
    }


@endpoint("/chain/gas/priority-fee", "$0.01",
          "Current max priority fee on Base. Use when choosing a priority or maximum fee for a transaction at current network conditions. $0.01 USDC per call.",
          "chain", ["chain", "gas", "priority"], "chain-priority-fee")
async def chain_priority_fee():
    fee = w3.eth.max_priority_fee
    return {
        "max_priority_fee_wei": fee,
        "max_priority_fee_gwei": round(Web3.from_wei(fee, "gwei"), 4),
        "network": "base",
    }


@endpoint("/chain/gas/estimate-transfer/{to}", "$0.01",
          "Estimated gas for a plain ETH transfer on Base. Use when budgeting the current network cost of a transfer before preparing it. $0.01 USDC per call.",
          "chain", ["chain", "gas", "estimate"], "chain-estimate-transfer")
async def chain_estimate_transfer(to: str):
    dest = _checksum(to)
    try:
        # Value 0: gas for a plain transfer is 21000 regardless of value,
        # and 0 keeps the estimate independent of the sender's balance.
        gas = w3.eth.estimate_gas({
            "from": _checksum(WALLET_ADDRESS),
            "to": dest,
            "value": 0,
        })
        gas_price = w3.eth.gas_price
        return {
            "to": dest,
            "value_eth": 0,
            "estimated_gas": gas,
            "gas_price_gwei": round(Web3.from_wei(gas_price, "gwei"), 4),
            "estimated_cost_eth": float(Web3.from_wei(gas * gas_price, "ether")),
            "note": "Live estimate for this recipient; a plain transfer to an EOA is 21000 gas, a contract wallet costs more.",
            "network": "base",
        }
    except Exception as e:
        return {"error": _safe_err(e), "to": dest}


@endpoint("/chain/gas/oracle", "$0.01",
          "Combined gas oracle: gas price, priority fee, fee history. Use when comparing several gas-price sources before choosing a fee setting. $0.01 USDC per call.",
          "chain", ["chain", "gas", "oracle"], "chain-gas-oracle")
async def chain_gas_oracle():
    gas_price = w3.eth.gas_price
    priority = w3.eth.max_priority_fee
    fh = w3.eth.fee_history(5, "latest", [50])
    return {
        "gas_price_gwei": round(Web3.from_wei(gas_price, "gwei"), 4),
        "max_priority_fee_gwei": round(Web3.from_wei(priority, "gwei"), 4),
        "base_fee_gwei": round(Web3.from_wei(int(fh["baseFeePerGas"][-1]), "gwei"), 4),
        "block_number": w3.eth.block_number,
        "network": "base",
    }


def _sync_status():
    """Whether the node is at the chain head, inferred from latest block age.
    The public RPC filters eth_syncing, so block recency is the live signal:
    Base produces a block every ~2s, so a block older than 60s means the
    node is behind."""
    import time
    block = w3.eth.get_block("latest")
    age = int(time.time()) - int(block.timestamp)
    return {"syncing": age > 60, "latest_block": block.number, "block_age_seconds": age}


@endpoint("/chain/stats", "$0.01",
          "Live Base chain stats: block, gas, chain id, client. Use when taking a live Base chain snapshot — block, gas, and network figures — before a narrower lookup. $0.01 USDC per call.",
          "chain", ["chain", "stats"], "chain-stats")
async def chain_stats():
    sync = _sync_status()
    return {
        "chain_id": w3.eth.chain_id,
        "block_number": sync["latest_block"],
        "block_age_seconds": sync["block_age_seconds"],
        "gas_price_gwei": round(Web3.from_wei(w3.eth.gas_price, "gwei"), 4),
        "client_version": w3.client_version,
        "syncing": sync["syncing"],
        "network": "base",
    }


@endpoint("/chain/syncing", "$0.01",
          "Whether the Base node is syncing (from latest block age). Use when verifying whether the node is fully synced before trusting its latest-block data. $0.01 USDC per call.",
          "chain", ["chain", "syncing"], "chain-syncing")
async def chain_syncing():
    sync = _sync_status()
    return {
        "syncing": sync["syncing"],
        "latest_block": sync["latest_block"],
        "block_age_seconds": sync["block_age_seconds"],
        "note": "eth_syncing is filtered by the public RPC; sync state is inferred from block recency (Base makes a block every ~2s).",
        "network": "base",
    }


@endpoint("/chain/client", "$0.01",
          "Client version of the Base RPC node. Use when identifying the client software behind a chain read for compatibility or debugging. $0.01 USDC per call.",
          "chain", ["chain", "client"], "chain-client")
async def chain_client():
    return {"client_version": w3.client_version, "network": "base"}


@endpoint("/chain/network", "$0.01",
          "Chain id and latest block for Base. Use when confirming the chain ID and latest block for Base before labelling or routing an interaction. $0.01 USDC per call.",
          "chain", ["chain", "network"], "chain-network")
async def chain_network():
    return {"chain_id": w3.eth.chain_id, "network": "base", "block_number": w3.eth.block_number}


@endpoint("/chain/address/{address}/code", "$0.01",
          "Bytecode for a Base address, with size and hash. Use when checking whether an address contains contract code and what that code’s size or hash is. $0.01 USDC per call.",
          "chain", ["chain", "address", "code"], "chain-address-code")
async def chain_address_code(address: str):
    addr = _checksum(address)
    code = w3.eth.get_code(addr)
    return {
        "address": addr,
        "code_size": len(code),
        "code_keccak": Web3.keccak(bytes(code)).hex() if len(code) > 0 else None,
        "is_contract": len(code) > 0,
        "network": "base",
    }

# ===== NFT DATA (on-chain ERC721) =====

def _ipfs_to_http(uri: str):
    """Convert an ipfs:// URI to a public gateway URL."""
    if uri.startswith("ipfs://"):
        from urllib.parse import quote as _quote
        cid = uri[len("ipfs://"):]
        return "https://ipfs.io/ipfs/" + "/".join(
            _quote(seg, safe="") for seg in cid.split("/"))
    return uri

# --- SSRF guard for attacker-influenced URLs (NFT tokenURI) ---
# Audit Dec 27, 2026: tokenURI is contract-controlled; fetching it
# unchecked let a paid caller make the rail GET loopback/Fly-private
# URLs and return the JSON. Only https to a host resolving entirely
# to global IPs, no redirects, capped body. (http allowed:
# IP guard is the boundary; metadata integrity is not load-bearing.) Residual: DNS is
# re-resolved by httpx (rebinding TOCTOU); pinning would break TLS
# SNI/cert validation, so this is defence-in-depth, not proof.
async def _fetch_public_json(url, timeout=8.0, max_bytes=262144):
    import ipaddress as _ipaddr
    import socket as _socket
    from urllib.parse import urlparse as _urlparse
    try:
        parts = _urlparse(url)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or not host:
            return None
        if host == "localhost" or host.endswith((".localhost", ".internal", ".local")):
            return None
        if parts.username or parts.password:
            return None
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, parts.port or 443, proto=_socket.IPPROTO_TCP)
        if not infos:
            return None
        for info in infos:
            ip = _ipaddr.ip_address(info[4][0])
            if not ip.is_global:
                return None
        async with http_client.stream(
                "GET", url, timeout=timeout,
                follow_redirects=False) as r:
            if r.status_code != 200:
                return None
            body = b""
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > max_bytes:
                    return None
        return json.loads(body)
    except Exception:
        return None



async def _fetch_nft_metadata(uri: str):
    """Fetch NFT metadata JSON from an http(s) or ipfs:// tokenURI."""
    url = _ipfs_to_http(uri)
    meta = await _fetch_public_json(url)
    if meta is not None:
        return meta
    # Fallback gateway for ipfs URIs.
    if uri.startswith("ipfs://"):
        from urllib.parse import quote as _quote
        cid = "/".join(_quote(seg, safe="")
                       for seg in uri[len("ipfs://"):].split("/"))
        return await _fetch_public_json(
            f"https://cloudflare-ipfs.com/ipfs/{cid}")
    return None


@endpoint("/nfts/{collection}/info", "$0.01",
          "ERC721 collection name and symbol. Use when reviewing an NFT collection’s profile or statistics before selecting an item for a detailed lookup. $0.01 USDC per call.",
          "nft", ["nft", "collection", "erc721"], "nft-info")
async def nft_info(collection: str):
    c = _checksum(collection)
    code = w3.eth.get_code(c)
    if len(code) == 0:
        return {"error": "Not a contract address", "collection": c}
    meta = _token_meta(c)
    return {
        "collection": c,
        "name": meta["name"],
        "symbol": meta["symbol"],
        "code_size": len(code),
        "network": "base",
    }


@endpoint("/nfts/{collection}/owner/{tokenId}", "$0.01",
          "Owner of one NFT by token id. Use when verifying the current owner of an NFT before updating a record or contacting a holder. $0.01 USDC per call.",
          "nft", ["nft", "owner", "erc721"], "nft-owner")
async def nft_owner(collection: str, tokenId: str):
    c = _checksum(collection)
    try:
        tid = int(tokenId)
    except ValueError:
        return {"error": "tokenId must be an integer", "collection": c}
    try:
        raw = _eth_call(c, "0x" + SEL_OWNER_OF + int(tid).to_bytes(32, "big").hex())
        owner = "0x" + raw[-20:].hex()
        return {"collection": c, "token_id": tid, "owner": Web3.to_checksum_address(owner), "network": "base"}
    except Exception as e:
        return {"error": _safe_err(e), "collection": c, "token_id": tid}


@endpoint("/nfts/{collection}/token/{tokenId}", "$0.01",
          "NFT tokenURI plus fetched metadata. Use when inspecting an NFT or collection before updating a catalogue, ownership record, or market review. $0.01 USDC per call.",
          "nft", ["nft", "metadata", "tokenuri"], "nft-token")
async def nft_token(collection: str, tokenId: str):
    c = _checksum(collection)
    try:
        tid = int(tokenId)
    except ValueError:
        return {"error": "tokenId must be an integer", "collection": c}
    try:
        raw = _eth_call(c, "0x" + SEL_TOKEN_URI + int(tid).to_bytes(32, "big").hex())
        uri = _decode_string(raw)
    except Exception as e:
        return {"error": _safe_err(e), "collection": c, "token_id": tid}
    metadata = await _fetch_nft_metadata(uri) if uri else None
    return {
        "collection": c,
        "token_id": tid,
        "token_uri": uri,
        "metadata": metadata,
        "network": "base",
    }


@endpoint("/nfts/{collection}/balance/{wallet}", "$0.01",
          "How many NFTs of a collection a wallet holds. Use when verifying how many NFTs from a collection a wallet holds. $0.01 USDC per call.",
          "nft", ["nft", "balance", "wallet"], "nft-balance")
async def nft_balance(collection: str, wallet: str):
    c = _checksum(collection)
    w = _checksum(wallet)
    try:
        bal = _erc20_balance(c, w)
        return {"collection": c, "wallet": w, "balance": bal, "network": "base"}
    except Exception as e:
        return {"error": _safe_err(e), "collection": c, "wallet": w}


@endpoint("/nfts/{collection}/interfaces", "$0.01",
          "Which token standards an NFT contract supports (ERC721/1155/Enumerable). Use when checking which token interfaces a collection contract supports before integrating with it. $0.01 USDC per call.",
          "nft", ["nft", "erc165", "standards"], "nft-interfaces")
async def nft_interfaces(collection: str):
    c = _checksum(collection)
    # ERC165 interface ids.
    interfaces = {
        "ERC165": "0x01ffc9a7",
        "ERC721": "0x80ac58cd",
        "ERC721Metadata": "0x5b5e139f",
        "ERC721Enumerable": "0x780e9d63",
        "ERC1155": "0xd9b67a26",
    }
    out = {}
    for name, iid in interfaces.items():
        try:
            # supportsInterface(bytes4): 4-byte id left-aligned in a 32-byte word.
            data = "0x" + SEL_SUPPORTS_INTERFACE + iid[2:] + "00" * 28
            raw = _eth_call(c, data)
            out[name] = _decode_bool(raw)
        except Exception:
            out[name] = None
    return {"collection": c, "interfaces": out, "network": "base"}


@endpoint("/nfts/{collection}/supply", "$0.01",
          "Total supply of an enumerable NFT collection. Use when checking supply as part of a token’s market or contract profile. $0.01 USDC per call.",
          "nft", ["nft", "supply", "erc721"], "nft-supply")
async def nft_supply(collection: str):
    c = _checksum(collection)
    try:
        supply = _erc20_uint(c, SEL_TOTAL_SUPPLY)
        return {"collection": c, "total_supply": supply, "enumerable": True, "network": "base"}
    except Exception:
        return {
            "collection": c,
            "total_supply": None,
            "enumerable": False,
            "note": "Contract does not expose totalSupply (not ERC721Enumerable)",
            "network": "base",
        }


@endpoint("/nfts/{collection}/exists/{tokenId}", "$0.01",
          "Whether an NFT token id exists. Use when verifying that an NFT token ID exists before a detailed lookup. $0.01 USDC per call.",
          "nft", ["nft", "exists", "erc721"], "nft-exists")
async def nft_exists(collection: str, tokenId: str):
    c = _checksum(collection)
    try:
        tid = int(tokenId)
    except ValueError:
        return {"error": "tokenId must be an integer", "collection": c}
    try:
        raw = _eth_call(c, "0x" + SEL_OWNER_OF + int(tid).to_bytes(32, "big").hex())
        owner = "0x" + raw[-20:].hex()
        exists = owner != "0x0000000000000000000000000000000000000000"
        return {"collection": c, "token_id": tid, "exists": exists, "owner": Web3.to_checksum_address(owner) if exists else None, "network": "base"}
    except Exception:
        return {"collection": c, "token_id": tid, "exists": False, "network": "base"}


# ===== DEFI (DeFiLlama + Aave on-chain) =====

@endpoint("/defi/tvl", "$0.01",
          "Total value locked on Base. Use when comparing protocol or chain traction using total value locked rather than price alone. $0.01 USDC per call.",
          "defi", ["defi", "tvl", "base"], "defi-tvl")
async def defi_tvl():
    data = await _get_json(f"{LLAMA}/v2/chains")
    if isinstance(data, dict) and "error" in data:
        return data
    chains = data if isinstance(data, list) else []
    base = next((c for c in chains if str(c.get("name", "")).lower() == "base"), None)
    if not base:
        return {"error": "Base chain not found in DeFiLlama response"}
    return {"chain": "Base", "tvl_usd": base.get("tvl"), "network": "base"}


@endpoint("/defi/tvl/{protocol}", "$0.01",
          "Total value locked for one protocol. Use when comparing protocol or chain traction using total value locked rather than price alone. $0.01 USDC per call.",
          "defi", ["defi", "tvl", "protocol"], "defi-tvl-protocol")
async def defi_tvl_protocol(protocol: str):
    try:
        _status, tvl, _err = await _capped_json_request(
            "GET", f"{LLAMA}/tvl/{protocol}")
        if _err:
            return {"error": _err, "protocol": protocol}
        if not isinstance(tvl, (int, float)):
            return {"error": "protocol not found", "protocol": protocol}
        return {"protocol": protocol, "tvl_usd": tvl}
    except Exception as e:
        return {"error": _safe_err(e), "protocol": protocol}


@endpoint("/defi/protocols", "$0.01",
          "Top protocols by TVL. Use when inspecting one DeFi protocol’s value, chains, or methodology before comparing it with peers. $0.01 USDC per call.",
          "defi", ["defi", "protocols", "tvl"], "defi-protocols")
async def defi_protocols():
    data = await _get_json(f"{LLAMA}/protocols")
    if isinstance(data, dict) and "error" in data:
        return data
    protos = data if isinstance(data, list) else []
    top = sorted(protos, key=lambda x: float(x.get("tvl") or 0), reverse=True)[:20]
    return {
        "count": len(top),
        "protocols": [
            {"name": x.get("name"), "symbol": x.get("symbol"), "tvl_usd": x.get("tvl"),
             "chains": x.get("chains"), "url": x.get("url")}
            for x in top
        ],
    }


@endpoint("/defi/protocols/base", "$0.01",
          "Top protocols on Base by TVL. Use when inspecting one DeFi protocol’s value, chains, or methodology before comparing it with peers. $0.01 USDC per call.",
          "defi", ["defi", "protocols", "base"], "defi-protocols-base")
async def defi_protocols_base():
    data = await _get_json(f"{LLAMA}/protocols")
    if isinstance(data, dict) and "error" in data:
        return data
    protos = data if isinstance(data, list) else []
    on_base = [x for x in protos if "Base" in (x.get("chains") or [])]
    top = sorted(on_base, key=lambda x: float(x.get("tvl") or 0), reverse=True)[:20]
    return {
        "chain": "Base",
        "count": len(top),
        "protocols": [
            {"name": x.get("name"), "symbol": x.get("symbol"), "tvl_usd": x.get("tvl"), "url": x.get("url")}
            for x in top
        ],
    }


def _trim_pool(p):
    return {
        "pool": p.get("pool"),
        "chain": p.get("chain"),
        "project": p.get("project"),
        "symbol": p.get("symbol"),
        "tvl_usd": p.get("tvlUsd"),
        "apy": p.get("apy"),
        "apy_base": p.get("apyBase"),
        "apy_reward": p.get("apyReward"),
        "reward_tokens": p.get("rewardTokens"),
    }


async def _yields_pools():
    data = await _get_json(f"{YIELDS}/pools")
    if isinstance(data, dict) and "error" in data:
        return data
    pools = (data or {}).get("data") or []
    return pools


@endpoint("/defi/yields/top", "$0.01",
          "Highest-APY yield pools across chains. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review. $0.01 USDC per call.",
          "defi", ["defi", "yields", "apy"], "defi-yields-top")
async def defi_yields_top():
    pools = await _yields_pools()
    if isinstance(pools, dict):
        return pools
    top = sorted(pools, key=lambda x: float(x.get("apy") or 0), reverse=True)[:10]
    return {"count": len(top), "pools": [_trim_pool(p) for p in top]}


@endpoint("/defi/yields/base", "$0.01",
          "Highest-APY yield pools on Base. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review. $0.01 USDC per call.",
          "defi", ["defi", "yields", "base"], "defi-yields-base")
async def defi_yields_base():
    pools = await _yields_pools()
    if isinstance(pools, dict):
        return pools
    on_base = [p for p in pools if p.get("chain") == "Base"]
    top = sorted(on_base, key=lambda x: float(x.get("apy") or 0), reverse=True)[:10]
    return {"chain": "Base", "count": len(top), "pools": [_trim_pool(p) for p in top]}


@endpoint("/defi/yields/stable", "$0.01",
          "Highest-APY stablecoin yield pools. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review. $0.01 USDC per call.",
          "defi", ["defi", "yields", "stablecoin"], "defi-yields-stable")
async def defi_yields_stable():
    pools = await _yields_pools()
    if isinstance(pools, dict):
        return pools
    stables = [p for p in pools if (p.get("stablecoin") is True)]
    top = sorted(stables, key=lambda x: float(x.get("apy") or 0), reverse=True)[:10]
    return {"count": len(top), "pools": [_trim_pool(p) for p in top]}


@endpoint("/defi/yields/pool/{pool}", "$0.01",
          "Yield details for one pool by id. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review. $0.01 USDC per call.",
          "defi", ["defi", "yields", "pool"], "defi-yields-pool")
async def defi_yields_pool(pool: str):
    pools = await _yields_pools()
    if isinstance(pools, dict):
        return pools
    match = next((p for p in pools if p.get("pool") == pool), None)
    if not match:
        return {"error": "pool not found", "pool": pool}
    return _trim_pool(match)


@endpoint("/defi/stablecoins", "$0.01",
          "Largest stablecoins by circulating supply. Use when comparing the largest stablecoins by circulating supply before selecting one for a detailed review. $0.01 USDC per call.",
          "defi", ["defi", "stablecoins"], "defi-stablecoins")
async def defi_stablecoins():
    data = await _get_json(f"{STABLECOINS}/stablecoins")
    if isinstance(data, dict) and "error" in data:
        return data
    assets = (data or {}).get("peggedAssets") or []
    top = sorted(
        assets,
        key=lambda x: float(((x.get("circulating") or {}).get("peggedUSD")) or 0),
        reverse=True,
    )[:15]
    return {
        "count": len(top),
        "stablecoins": [
            {
                "name": x.get("name"), "symbol": x.get("symbol"),
                "peg_type": x.get("pegType"), "peg_mechanism": x.get("pegMechanism"),
                "circulating_usd": (x.get("circulating") or {}).get("peggedUSD"),
            }
            for x in top
        ],
    }


_AAVE_ABI = [
    {"inputs": [], "name": "getReservesList", "outputs": [{"name": "", "type": "address[]"}],
     "stateMutability": "view", "type": "function"},
]


@endpoint("/defi/aave/reserves", "$0.01",
          "Aave V3 reserve assets on Base. Use when checking which lending reserves are available and how each market is configured. $0.01 USDC per call.",
          "defi", ["defi", "aave", "lending"], "defi-aave-reserves")
async def defi_aave_reserves():
    aave = w3.eth.contract(address=_checksum(AAVE_POOL), abi=_AAVE_ABI)
    try:
        reserves = aave.functions.getReservesList().call()
    except Exception as e:
        return {"error": _safe_err(e), "pool": AAVE_POOL}
    out = []
    for r in reserves:
        meta = _token_meta(r)
        out.append({"address": r, "symbol": meta["symbol"], "name": meta["name"]})
    return {"pool": AAVE_POOL, "count": len(out), "reserves": out, "network": "base"}


# ===== NAMING / ENS =====

@endpoint("/ens/resolve/{name}", "$0.01",
          "Resolve an ENS name to its address. Use when resolving an ENS name to its address before using that address in a lookup. $0.01 USDC per call.",
          "naming", ["ens", "resolve"], "ens-resolve")
async def ens_resolve(name: str):
    data = await _get_json(f"{ENSIDEAS}/ens/resolve/{name}")
    if isinstance(data, dict) and "error" in data:
        return data
    if not isinstance(data, dict) or not data.get("address"):
        return {"error": "ENS name not found", "name": name}
    return {
        "name": name,
        "address": data.get("address"),
        "display_name": data.get("displayName"),
        "avatar": data.get("avatar"),
    }


@endpoint("/ens/reverse/{address}", "$0.01",
          "Reverse-resolve a wallet address to its ENS name. Use when finding the primary ENS name for an address before displaying its identity. $0.01 USDC per call.",
          "naming", ["ens", "reverse"], "ens-reverse")
async def ens_reverse(address: str):
    addr = _checksum(address)
    data = await _get_json(f"{ENSDATA}/{addr}")
    if isinstance(data, dict) and "upstream HTTP 404" in str(data.get("error", "")):
        # No ENS name for this address: a valid answer, not an error.
        return {"address": addr, "ens_name": None, "avatar": None}
    if isinstance(data, dict) and "error" in data:
        return data
    name = (data or {}).get("name") or (data or {}).get("ens") or (data or {}).get("displayName")
    return {"address": addr, "ens_name": name, "avatar": (data or {}).get("avatar")}


@endpoint("/ens/avatar/{name}", "$0.01",
          "Avatar URL for an ENS name. Use when retrieving an ENS avatar for display. $0.01 USDC per call.",
          "naming", ["ens", "avatar"], "ens-avatar")
async def ens_avatar(name: str):
    data = await _get_json(f"{ENSIDEAS}/ens/resolve/{name}")
    if isinstance(data, dict) and "error" in data:
        return data
    if not isinstance(data, dict) or not data.get("address"):
        return {"error": "ENS name not found", "name": name}
    return {"name": name, "address": data.get("address"), "avatar": data.get("avatar")}


@endpoint("/ens/profile/{name}", "$0.01",
          "Full public profile for an ENS name. Use when reviewing an ENS profile before displaying or using its identity data. $0.01 USDC per call.",
          "naming", ["ens", "profile"], "ens-profile")
async def ens_profile(name: str):
    data = await _get_json(f"{ENSDATA}/{name}")
    if isinstance(data, dict) and "error" in data:
        return data
    if not isinstance(data, dict) or not data.get("address"):
        return {"error": "ENS name not found", "name": name}
    return {
        "name": name,
        "address": data.get("address"),
        "avatar": data.get("avatar"),
        "description": data.get("description"),
        "url": data.get("url"),
        "socials": {k: v for k, v in (data or {}).items() if k in ("twitter", "github", "discord", "telegram")},
    }


# ===== UTILITIES =====

@endpoint("/utils/eth-usd", "$0.01",
          "Live ETH price in USD. Use when a current price is needed for valuation, comparison, or display. $0.01 USDC per call.",
          "utils", ["utils", "eth", "price"], "utils-eth-usd")
async def utils_eth_usd():
    price = await _eth_price_usd()
    if price is None:
        return {"error": "could not fetch ETH price"}
    return {"asset": "ETH", "price_usd": price}


@endpoint("/utils/convert/eth-usd/{amount}", "$0.01",
          "Convert an ETH amount to USD at the live price. Use when a value is in an ETH amount and a workflow needs it expressed in uSD. $0.01 USDC per call.",
          "utils", ["utils", "convert", "eth"], "utils-convert-eth-usd")
async def utils_convert_eth_usd(amount: str):
    try:
        eth = float(amount)
    except ValueError:
        return {"error": "amount must be a number", "amount": amount}
    price = await _eth_price_usd()
    if price is None:
        return {"error": "could not fetch ETH price"}
    return {"eth": eth, "eth_price_usd": price, "usd": round(eth * price, 2)}


@endpoint("/utils/convert/usd-eth/{amount}", "$0.01",
          "Convert a USD amount to ETH at the live price. Use when a value is in a USD amount and a workflow needs it expressed in ETH. $0.01 USDC per call.",
          "utils", ["utils", "convert", "usd"], "utils-convert-usd-eth")
async def utils_convert_usd_eth(amount: str):
    try:
        usd = float(amount)
    except ValueError:
        return {"error": "amount must be a number", "amount": amount}
    price = await _eth_price_usd()
    if price is None:
        return {"error": "could not fetch ETH price"}
    return {"usd": usd, "eth_price_usd": price, "eth": round(usd / price, 6) if price else None}


@endpoint("/utils/convert/wei/{amount}", "$0.01",
          "Convert wei to ether and gwei. Use when a value is in wei and a workflow needs it expressed in ether and gwei. $0.01 USDC per call.",
          "utils", ["utils", "convert", "wei"], "utils-convert-wei")
async def utils_convert_wei(amount: str):
    try:
        wei = int(amount)
    except ValueError:
        return {"error": "amount must be an integer number of wei", "amount": amount}
    return {
        "wei": wei,
        "ether": float(Web3.from_wei(wei, "ether")),
        "gwei": float(Web3.from_wei(wei, "gwei")),
    }


@endpoint("/utils/convert/ether-wei/{amount}", "$0.01",
          "Convert ether to wei. Use when a value is in ether and a workflow needs it expressed in wei. $0.01 USDC per call.",
          "utils", ["utils", "convert", "ether"], "utils-convert-ether-wei")
async def utils_convert_ether_wei(amount: str):
    try:
        eth = float(amount)
    except ValueError:
        return {"error": "amount must be a number", "amount": amount}
    return {"ether": eth, "wei": Web3.to_wei(eth, "ether")}


@endpoint("/utils/address/validate/{address}", "$0.01",
          "Validate an Ethereum address and return its checksum form. Use when checking an address or identifier’s format before using it in a lookup or workflow. $0.01 USDC per call.",
          "utils", ["utils", "address", "validate"], "utils-address-validate")
async def utils_address_validate(address: str):
    valid = Web3.is_address(address)
    result = {"address": address, "is_valid": valid}
    if valid:
        result["checksum_address"] = Web3.to_checksum_address(address)
        result["is_checksum"] = (address == result["checksum_address"])
    return result


@endpoint("/utils/address/keccak/{text}", "$0.01",
          "Keccak-256 hash of text. Use when a workflow needs the Keccak-256 hash of a text value. $0.01 USDC per call.",
          "utils", ["utils", "hash", "keccak"], "utils-keccak")
async def utils_keccak(text: str):
    return {"input": text, "keccak256": Web3.keccak(text=text).hex()}


@endpoint("/utils/gas-cost/{gwei}/{gas}", "$0.01",
          "Cost of a transaction in ETH and USD at the live ETH price. Use when reviewing market-wide or coin-level data before selecting an asset for a detailed review. $0.01 USDC per call.",
          "utils", ["utils", "gas", "cost"], "utils-gas-cost")
async def utils_gas_cost(gwei: str, gas: str):
    try:
        g = float(gwei)
        units = int(gas)
    except ValueError:
        return {"error": "gwei and gas must be numbers", "gwei": gwei, "gas": gas}
    cost_eth = (g * units) / 1e9
    price = await _eth_price_usd()
    return {
        "gas_price_gwei": g,
        "gas_units": units,
        "cost_eth": cost_eth,
        "eth_price_usd": price,
        "cost_usd": (round(cost_eth * price, 4) if price else None),
    }


@endpoint("/utils/coin-price/{coin}", "$0.01",
          "Live USD price for a coin by CoinGecko id. Use when a current price is needed for valuation, comparison, or display. $0.01 USDC per call.",
          "utils", ["utils", "coin", "price"], "utils-coin-price")
async def utils_coin_price(coin: str):
    data = await _get_json(
        f"{COINGECKO}/simple/price", params={"ids": coin, "vs_currencies": "usd"}
    )
    if isinstance(data, dict) and "error" in data:
        return data
    entry = (data or {}).get(coin)
    if not entry:
        return {"error": "coin not found on CoinGecko", "coin": coin}
    guard = _stablecoin_cg_guard_error(coin, entry.get("usd"))
    if guard:
        return guard
    return {"coin": coin, "price_usd": entry.get("usd"), "source": "coingecko"}


@endpoint("/utils/market/global", "$0.01",
          "Global crypto market stats from CoinGecko. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "utils", ["utils", "market", "global"], "utils-market-global")
async def utils_market_global():
    data = await _get_json(f"{COINGECKO}/global")
    if isinstance(data, dict) and "error" in data:
        return data
    d = (data or {}).get("data") or {}
    return {
        "active_cryptocurrencies": d.get("active_cryptocurrencies"),
        "markets": d.get("markets"),
        "total_market_cap_usd": (d.get("total_market_cap") or {}).get("usd"),
        "total_volume_24h_usd": (d.get("total_volume") or {}).get("usd"),
        "btc_dominance_pct": (d.get("market_cap_percentage") or {}).get("btc"),
        "eth_dominance_pct": (d.get("market_cap_percentage") or {}).get("eth"),
        "market_cap_change_24h_pct": d.get("market_cap_change_percentage_24h_usd"),
    }


@endpoint("/utils/market/trending", "$0.01",
          "Trending coins on CoinGecko. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "utils", ["utils", "market", "trending"], "utils-market-trending")
async def utils_market_trending():
    data = await _get_json(f"{COINGECKO}/search/trending")
    if isinstance(data, dict) and "error" in data:
        return data
    coins = (data or {}).get("coins") or []
    return {
        "coins": [
            {
                "id": c.get("item", {}).get("id"),
                "name": c.get("item", {}).get("name"),
                "symbol": c.get("item", {}).get("symbol"),
                "market_cap_rank": c.get("item", {}).get("market_cap_rank"),
                "price_btc": c.get("item", {}).get("price_btc"),
            }
            for c in coins[:10]
        ],
    }


@endpoint("/utils/market/top", "$0.01",
          "Top 10 cryptocurrencies by market cap. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "utils", ["utils", "market", "top"], "utils-market-top")
async def utils_market_top():
    data = await _get_json(
        f"{COINGECKO}/coins/markets",
        params={"vs_currency": "usd", "order": "market_cap_desc", "per_page": 10, "page": 1},
    )
    if isinstance(data, dict) and "error" in data:
        return data
    coins = data if isinstance(data, list) else []
    rows = []
    for c in coins:
        row = {
            "rank": c.get("market_cap_rank"), "id": c.get("id"), "symbol": c.get("symbol"),
            "name": c.get("name"), "price_usd": c.get("current_price"),
            "market_cap_usd": c.get("market_cap"), "volume_24h_usd": c.get("total_volume"),
            "change_24h_pct": c.get("price_change_percentage_24h"),
        }
        guard = _stablecoin_cg_guard_error(c.get("id"), c.get("current_price"))
        if guard:
            row["price_usd"] = None
            row["price_sanity"] = "rejected_out_of_band"
            row["rejected_price_usd"] = guard["rejected_price_usd"]
            row["sanity_band_usd"] = guard["sanity_band_usd"]
        rows.append(row)
    return {"coins": rows}


@endpoint("/utils/fear-greed", "$0.01",
          "Crypto Fear & Greed Index. Use when taking a market-sentiment snapshot before a narrower asset review. $0.01 USDC per call.",
          "utils", ["utils", "fear-greed", "sentiment"], "utils-fear-greed")
async def utils_fear_greed():
    data = await _get_json(f"{FNG}/fng/", params={"limit": 1})
    if isinstance(data, dict) and "error" in data:
        return data
    items = (data or {}).get("data") or []
    if not items:
        return {"error": "no Fear & Greed data returned"}
    it = items[0]
    return {
        "value": it.get("value"),
        "classification": it.get("value_classification"),
        "timestamp": it.get("timestamp"),
        "time_until_update": it.get("time_until_update"),
    }


@endpoint("/utils/coin/{coin}", "$0.01",
          "Detail for a coin by CoinGecko id. Use when reviewing market-wide or coin-level data before selecting an asset for a detailed review. $0.01 USDC per call.",
          "utils", ["utils", "coin", "detail"], "utils-coin")
async def utils_coin(coin: str):
    data = await _get_json(f"{COINGECKO}/coins/{coin}")
    if isinstance(data, dict) and "error" in data:
        return data
    if not isinstance(data, dict) or not data.get("id"):
        return {"error": "coin not found on CoinGecko", "coin": coin}
    md = data.get("market_data") or {}
    guard = _stablecoin_cg_guard_error(
        coin, (md.get("current_price") or {}).get("usd"))
    if guard:
        return guard
    return {
        "id": data.get("id"),
        "symbol": data.get("symbol"),
        "name": data.get("name"),
        "price_usd": (md.get("current_price") or {}).get("usd"),
        "market_cap_usd": (md.get("market_cap") or {}).get("usd"),
        "market_cap_rank": data.get("market_cap_rank"),
        "volume_24h_usd": (md.get("total_volume") or {}).get("usd"),
        "change_24h_pct": (md.get("price_change_percentage_24h") or {}),
        "change_7d_pct": (md.get("price_change_percentage_7d") or {}),
        "circulating_supply": md.get("circulating_supply"),
        "total_supply": md.get("total_supply"),
        "max_supply": md.get("max_supply"),
        "homepage": (data.get("links") or {}).get("homepage", [None])[0],
    }

# ===== v5 ADDITIONS (100 new paid endpoints) =====
# New data sources — all free, no keys, verified reachable from this VM
# Nov 21, 2026:
#   - DeFiLlama stablecoins API (stablecoins.llama.fi): /stablecoins list,
#     /stablecoinchains, /stablecoinprices. NOTE: there is NO per-asset
#     path — /stablecoins/{id} 404s, so per-asset handlers filter the
#     full list client-side.
#   - DeFiLlama yields /chart/{pool}: per-pool history of tvl/apy.
#   - GoPlus Security API (api.gopluslabs.io, no key): token_security/8453
#     returns holder counts, top holders, audit flags (honeypot, mintable,
#     taxes, proxy, owner/creator).
#   - Polymarket Gamma API (gamma-api.polymarket.com, no key): /markets,
#     /events, /markets/{slug}.
#   - Polymarket CLOB price API (clob.polymarket.com, no key): /book,
#     /midpoint, /price re-verified live Dec 21, 2026 with Gamma
#     clobTokenIds (the Nov 21 "Invalid token id" failure is gone).
#     CLOB /prices-history is retired (410); history uses
#     data-api.polymarket.com/v2/prices-history?tokenId=... instead.
#   - Hyperliquid public info API (api.hyperliquid.xyz/info, no key):
#     metaAndAssetCtxs + predictedFundings, verified Dec 21, 2026
#     (235 perps). Weight 20/req vs 1,200 weight/min/IP, so responses
#     are cached 15s in-process and cache age is disclosed.
#   - Snapshot Hub GraphQL (hub.snapshot.org/graphql, no key): spaces,
#     proposals, votes.
# Dead ends (verified Nov 21, 2026 — do NOT use):
#   - bridges.llama.fi returns 402 (paid plan required).
#   - DeFiLlama /summary/revenue/* returns 500.
#   - Farcaster hub is unreachable from this environment.
#   - eth_blobBaseFee is filtered by the public Base RPC (401).
#   - Compound V3 Comet getSupplyRate/getBorrowRate revert on Base;
#     use DeFiLlama yields for Compound APYs instead.
#   - DeFiLlama /protocol/{slug} returns ~30MB and truncates; use
#     /protocols for protocol detail instead.
#   - DeFiLlama /overview/dexs?chain=X IGNORES the chain param (returns
#     global totals for every chain); use the path form /overview/dexs/{chain}.
#   - Public IPFS gateways are all blocked from this VM (ipfs.io 403,
#     cloudflare-ipfs.com unreachable, dweb.link 403, w3s.link blocked,
#     pinata unreachable, nftstorage 403); NFT metadata handlers decode
#     data: URIs locally and treat gateway fetches as best-effort.
#   - Compound V3 Comet on Base has no totalSupply(uint256) per-token
#     supply for ERC1155s in Zora1155 either; those handlers return an
#     explicit "not supported" note (same pattern as v4 nft-supply).

GOPLUS = "https://api.gopluslabs.io"
SNAPSHOT = "https://hub.snapshot.org/graphql"
GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
POLY_DATA = "https://data-api.polymarket.com"
HYPERLIQUID = "https://api.hyperliquid.xyz/info"

# Chainlink price feeds on Base (verified on-chain Nov 21, 2026 — all
# 8-decimal aggregators; prices at verification: ETH $1680.44,
# BTC $60152.69, USDC $0.99987).
CHAINLINK_FEEDS = {
    "eth": {"pair": "ETH / USD", "address": "0x71041dddad3595F9CEd3DcCFBe3D1F4b0a16Bb70"},
    "btc": {"pair": "BTC / USD", "address": "0x64c911996D3c6aC71f9b455B1E8E7266BcbD848F"},
    "usdc": {"pair": "USDC / USD", "address": "0x7e860098F58bBFC8648a4311b374B1D669a2bc6B"},
}

# Compound V3 Comet USDC market on Base (verified on-chain Nov 21, 2026:
# utilization 85.45%, totalSupply/totalBorrow/balanceOf/borrowBalanceOf
# work; getSupplyRate/getBorrowRate revert).
COMET_USDC = "0xb125E6687d4313864e53df431d5425969c15Eb2F"

# Token spenders queried by the wallet-approvals endpoints (verified
# on-chain Nov 21, 2026).
SPENDERS = [
    {"name": "Permit2", "address": "0x000000000022D473030F116dDEE9F6B43aC78BA3"},
    {"name": "Uniswap SwapRouter02", "address": "0x2626664c2603336E57B271c5C0b26F421741e481"},
    {"name": "Aave V3 Pool", "address": AAVE_POOL},
    {"name": "Aerodrome Router", "address": "0x9Ee35Bf1bd69a03c6F0393582030fCe8Bb93D418"},
]

_CHAINLINK_ABI = [
    {"name": "latestAnswer", "outputs": [{"type": "int256"}], "inputs": [], "stateMutability": "view", "type": "function"},
    {"name": "decimals", "outputs": [{"type": "uint8"}], "inputs": [], "stateMutability": "view", "type": "function"},
    {"name": "description", "outputs": [{"type": "string"}], "inputs": [], "stateMutability": "view", "type": "function"},
]

_AAVE_RESERVE_ABI = [
    {"name": "getReservesList", "outputs": [{"type": "address[]"}], "inputs": [], "stateMutability": "view", "type": "function"},
    {"name": "getReserveData", "outputs": [{"type": "tuple", "components": [
        {"name": "configuration", "type": "tuple", "components": [{"name": "data", "type": "uint256"}]},
        {"name": "liquidityIndex", "type": "uint128"},
        {"name": "currentLiquidityRate", "type": "uint128"},
        {"name": "variableBorrowIndex", "type": "uint128"},
        {"name": "currentVariableBorrowRate", "type": "uint128"},
        {"name": "currentStableBorrowRate", "type": "uint128"},
        {"name": "lastUpdateTimestamp", "type": "uint40"},
        {"name": "id", "type": "uint16"},
        {"name": "aTokenAddress", "type": "address"},
        {"name": "stableDebtTokenAddress", "type": "address"},
        {"name": "variableDebtTokenAddress", "type": "address"},
        {"name": "interestRateStrategyAddress", "type": "address"},
        {"name": "accruedToTreasury", "type": "uint128"},
        {"name": "unbacked", "type": "uint128"},
        {"name": "isolationModeTotalDebt", "type": "uint128"},
    ]}], "inputs": [{"name": "asset", "type": "address"}], "stateMutability": "view", "type": "function"},
    {"name": "getUserAccountData", "outputs": [
        {"type": "uint256"}, {"type": "uint256"}, {"type": "uint256"},
        {"type": "uint256"}, {"type": "uint256"}, {"type": "uint256"},
    ], "inputs": [{"name": "user", "type": "address"}], "stateMutability": "view", "type": "function"},
]

_COMET_ABI = [
    {"name": "getUtilization", "outputs": [{"type": "uint256"}], "inputs": [], "stateMutability": "view", "type": "function"},
    {"name": "totalSupply", "outputs": [{"type": "uint256"}], "inputs": [], "stateMutability": "view", "type": "function"},
    {"name": "totalBorrow", "outputs": [{"type": "uint256"}], "inputs": [], "stateMutability": "view", "type": "function"},
    {"name": "balanceOf", "outputs": [{"type": "uint256"}], "inputs": [{"name": "account", "type": "address"}], "stateMutability": "view", "type": "function"},
    {"name": "borrowBalanceOf", "outputs": [{"type": "uint256"}], "inputs": [{"name": "account", "type": "address"}], "stateMutability": "view", "type": "function"},
    {"name": "baseToken", "outputs": [{"type": "address"}], "inputs": [], "stateMutability": "view", "type": "function"},
]

# ERC1155 selectors (balanceOf(address,uint256)=0x00fdd58e,
# uri(uint256)=0x0e89341c, totalSupply(uint256)=0xbd85b039).
SEL_BALANCE_1155 = "00fdd58e"
SEL_URI_1155 = "0e89341c"
SEL_TOTALSUPPLY_1155 = "bd85b039"


async def _post_json(url, payload):
    """POST a JSON body to a public API. Returns parsed body or error dict."""
    _status, data, err = await _capped_json_request(
        "POST", url, json_body=payload)
    if err:
        return {"error": err, "url": _safe_url(url)}
    return data


def _ray_to_pct(ray):
    """Aave RAY (1e27) rate -> percent per year."""
    return round((ray / 1e27) * 100, 4)


def _chainlink_read(feed_addr):
    """Read a Chainlink aggregator: price, decimals, description."""
    try:
        c = w3.eth.contract(address=_checksum(feed_addr), abi=_CHAINLINK_ABI)
        dec = c.functions.decimals().call()
        ans = c.functions.latestAnswer().call()
        desc = c.functions.description().call()
        return {"feed": _checksum(feed_addr), "pair": desc, "decimals": dec,
                "price": ans / (10 ** dec), "answer_raw": ans,
                "source": "chainlink", "network": "base"}
    except Exception as e:
        return {"error": _safe_err(e), "feed": feed_addr}


def _aave_reserve_data(asset):
    """Aave V3 getReserveData for one asset (rates + token addresses)."""
    aave = w3.eth.contract(address=_checksum(AAVE_POOL), abi=_AAVE_RESERVE_ABI)
    rd = aave.functions.getReserveData(_checksum(asset)).call()
    return {
        "liquidity_index": rd[1],
        "supply_rate_ray": rd[2],
        "supply_apy_pct": _ray_to_pct(rd[2]),
        "variable_borrow_index": rd[3],
        "variable_borrow_rate_ray": rd[4],
        "variable_borrow_apy_pct": _ray_to_pct(rd[4]),
        "stable_borrow_rate_ray": rd[5],
        "stable_borrow_apy_pct": _ray_to_pct(rd[5]),
        "last_update": rd[6],
        "a_token": rd[8],
        "stable_debt_token": rd[9],
        "variable_debt_token": rd[10],
    }


async def _stablecoin_list():
    data = await _get_json(f"{STABLECOINS}/stablecoins")
    if isinstance(data, dict) and "error" in data:
        return data
    return (data or {}).get("peggedAssets") or []


def _stablecoin_find(assets, asset):
    """Find one stablecoin by id, symbol, or gecko_id (case-insensitive)."""
    key = asset.lower()
    for a in assets:
        for field in ("id", "symbol", "gecko_id"):
            if str(a.get(field, "")).lower() == key:
                return a
    return None


async def _yields_by_project(project, chain=None):
    """Yield pools for one project (optionally one chain), from /pools."""
    pools = await _yields_pools()
    if isinstance(pools, dict):
        return pools
    out = [p for p in pools if str(p.get("project", "")).lower() == project.lower()]
    if chain:
        out = [p for p in out if str(p.get("chain", "")).lower() == chain.lower()]
    return out


async def _goplus_token(addr):
    """GoPlus token_security entry for one Base token, or error dict."""
    data = await _get_json(f"{GOPLUS}/api/v1/token_security/8453",
                           params={"contract_addresses": _checksum(addr)})
    if isinstance(data, dict) and "error" in data:
        return data
    result = (data or {}).get("result") or {}
    entry = result.get(_checksum(addr).lower()) or result.get(_checksum(addr))
    if not entry:
        return {"error": "GoPlus has no data for this token", "token": _checksum(addr)}
    return entry


async def _snapshot(query, variables=None):
    """Run a Snapshot Hub GraphQL query. Returns data dict or error dict."""
    payload = {"query": query}
    if variables:
        payload["variables"] = variables
    data = await _post_json(SNAPSHOT, payload)
    if isinstance(data, dict) and "error" in data:
        return data
    if isinstance(data, dict) and data.get("errors"):
        return {"error": str(data["errors"])[:300]}
    return (data or {}).get("data") or {}


def _trim_market(m):
    return {
        "id": m.get("id"), "slug": m.get("slug"), "question": m.get("question"),
        "liquidity": m.get("liquidity"), "volume_24h": m.get("volume24hr"),
        "volume": m.get("volume"), "end_date": m.get("endDate"),
        "active": m.get("active"), "closed": m.get("closed"),
        "outcomes": m.get("outcomes"), "outcome_prices": m.get("outcomePrices"),
        "url": f"https://polymarket.com/event/{m.get('slug')}" if m.get("slug") else None,
    }


def _trim_stable(a):
    return {
        "name": a.get("name"), "symbol": a.get("symbol"), "id": a.get("id"),
        "peg_type": a.get("pegType"), "peg_mechanism": a.get("pegMechanism"),
        "price": a.get("price"),
        "circulating_usd": (a.get("circulating") or {}).get("peggedUSD"),
        "chains": list((a.get("chainCirculating") or {}).keys()),
    }


def _decode_data_uri(uri):
    """Decode a data:application/json;base64,... token URI to a dict, or None.
    Uniswap V3 position NFTs (and other fully on-chain collections) embed
    their metadata this way — no gateway needed, so it works even where
    public IPFS gateways are blocked (as they are from this VM)."""
    if not uri or not uri.startswith("data:application/json;base64,"):
        return None
    try:
        return json.loads(base64.b64decode(uri.split(",", 1)[1]))
    except Exception:
        return None


async def _coin_price(coin):
    """CoinGecko simple price for one coin id. Returns {"usd": ...} or error dict."""
    data = await _get_json(f"{COINGECKO}/simple/price", params={"ids": coin, "vs_currencies": "usd"})
    if isinstance(data, dict) and "error" in data:
        return data
    entry = (data or {}).get(coin)
    if not entry:
        return {"error": "coin not found on CoinGecko", "coin": coin}
    return {"usd": entry.get("usd")}


async def _ens_lookup(name):
    """Full public ENS profile for one name (ensdata.net)."""
    return await _get_json(f"{ENSDATA}/{name}")


def _curated(symbol):
    """Curated Base token entry by symbol (case-insensitive), or None."""
    for t in CURATED_TOKENS:
        if t["symbol"].lower() == symbol.lower():
            return t
    return None


def _allowance(token, owner, spender):
    """ERC20 allowance a wallet granted to a spender (raw + human)."""
    raw = _erc20_uint(token, SEL_ALLOWANCE, _addr32(owner) + _addr32(spender))
    meta = _token_meta(token)
    dec = meta["decimals"]
    return {"allowance_raw": raw,
            "allowance": (raw / (10 ** dec)) if dec is not None else None,
            "decimals": dec}


# Meme tokens used by /memes/trending (addresses verified on Dexscreener
# Nov 21, 2026; DEGEN corrected — the widely-quoted address ending
# "Ef58" returns no pairs, the live one ends "Efefed").
MEME_TOKENS = [
    {"symbol": "DEGEN", "address": "0x4ed4E862860beD51a9570b96d89aF5E1B0Efefed"},
    {"symbol": "BRETT", "address": "0x532f27101965dd16442E59d40670FaF5eBB142E4"},
    {"symbol": "TOSHI", "address": "0xAC1Bd2486aAf3B5C0fc3Fd868558b082a531B2b4"},
]

# ---------- v5 LENDING (14) ----------

async def lending_aave_markets():
    """All Aave V3 markets on Base with on-chain supply/borrow APY."""
    try:
        aave = w3.eth.contract(address=_checksum(AAVE_POOL), abi=_AAVE_RESERVE_ABI)
        reserves = aave.functions.getReservesList().call()
        markets = []
        for r in reserves:
            try:
                meta = _token_meta(r)
            except Exception:
                meta = {"symbol": None, "name": None, "decimals": None}
            try:
                rd = _aave_reserve_data(r)
            except Exception as e:
                rd = {"error": _safe_err(e)}
            markets.append({"asset": _checksum(r), "symbol": meta.get("symbol"),
                            "name": meta.get("name"), "decimals": meta.get("decimals"), **rd})
        return {"network": "base", "protocol": "aave-v3", "pool": AAVE_POOL,
                "count": len(markets), "markets": markets}
    except Exception as e:
        return {"error": _safe_err(e)}


async def lending_aave_market_asset(asset: str):
    """Aave V3 market for one asset: on-chain rates + aToken/debt tokens."""
    try:
        addr = _checksum(asset)
    except Exception:
        return {"error": "invalid address", "asset": asset}
    try:
        meta = _token_meta(addr)
    except Exception:
        meta = {"symbol": None, "name": None, "decimals": None}
    try:
        rd = _aave_reserve_data(addr)
    except Exception as e:
        return {"error": _safe_err(e), "asset": addr}
    return {"network": "base", "protocol": "aave-v3", "asset": addr,
            "symbol": meta.get("symbol"), "name": meta.get("name"),
            "decimals": meta.get("decimals"), **rd}


async def lending_aave_user(wallet: str):
    """Aave V3 account data for one wallet: collateral/debt in ETH."""
    try:
        addr = _checksum(wallet)
    except Exception:
        return {"error": "invalid address", "wallet": wallet}
    try:
        aave = w3.eth.contract(address=_checksum(AAVE_POOL), abi=_AAVE_RESERVE_ABI)
        d = aave.functions.getUserAccountData(addr).call()
        return {"network": "base", "protocol": "aave-v3", "wallet": addr,
                "total_collateral_eth": d[0] / 1e18, "total_debt_eth": d[1] / 1e18,
                "available_borrows_eth": d[2] / 1e18,
                "current_liquidation_threshold_bps": d[3],
                "ltv_bps": d[4], "health_factor": d[5] / 1e18 if d[5] < 10 ** 30 else None,
                "health_factor_raw": d[5]}
    except Exception as e:
        return {"error": _safe_err(e), "wallet": addr}


async def lending_aave_tvl():
    """Aave V3 TVL on Base (DeFiLlama /protocols)."""
    data = await _get_json(f"{LLAMA}/protocols")
    if isinstance(data, dict) and "error" in data:
        return data
    for p in data:
        if p.get("slug") == "aave-v3":
            chain_tvls = p.get("chainTvls") or {}
            return {"protocol": "aave-v3", "name": p.get("name"),
                    "chain": "Base", "tvl_usd": chain_tvls.get("Base"),
                    "total_tvl_usd": p.get("tvl"), "url": p.get("url"),
                    "category": p.get("category")}
    return {"error": "aave-v3 not found in DeFiLlama protocols"}


async def lending_compound_markets():
    """Compound V3 yield pools on Base, top 10 by TVL."""
    pools = await _yields_by_project("compound-v3", "Base")
    if isinstance(pools, dict):
        return pools
    pools = sorted(pools, key=lambda p: p.get("tvlUsd") or 0, reverse=True)[:10]
    return {"protocol": "compound-v3", "chain": "Base", "count": len(pools),
            "markets": [_trim_pool(p) for p in pools]}


async def lending_compound_usdc():
    """Compound V3 Comet USDC market on Base: utilization, totals, APY."""
    try:
        comet = w3.eth.contract(address=_checksum(COMET_USDC), abi=_COMET_ABI)
        util = comet.functions.getUtilization().call()
        total_supply = comet.functions.totalSupply().call()
        total_borrow = comet.functions.totalBorrow().call()
        base_token = comet.functions.baseToken().call()
        apy = None
        pools = await _yields_by_project("compound-v3", "Base")
        if isinstance(pools, list):
            usdc = [p for p in pools if "USDC" in str(p.get("symbol", "")).upper()]
            if usdc:
                usdc = sorted(usdc, key=lambda p: p.get("tvlUsd") or 0, reverse=True)[0]
                apy = {"apy_pct": usdc.get("apy"), "apy_base_pct": usdc.get("apyBase"),
                       "apy_reward_pct": usdc.get("apyReward"), "pool": usdc.get("pool")}
        return {"network": "base", "protocol": "compound-v3", "market": COMET_USDC,
                "base_token": base_token, "base_token_decimals": 6,
                "utilization_pct": round(util / 1e18 * 100, 2),
                "total_supplied_usdc": total_supply / 1e6,
                "total_borrowed_usdc": total_borrow / 1e6, "apy": apy}
    except Exception as e:
        return {"error": _safe_err(e)}


async def lending_compound_user(wallet: str):
    """Compound V3 Comet USDC position for one wallet: supplied/borrowed."""
    try:
        addr = _checksum(wallet)
    except Exception:
        return {"error": "invalid address", "wallet": wallet}
    try:
        comet = w3.eth.contract(address=_checksum(COMET_USDC), abi=_COMET_ABI)
        supplied = comet.functions.balanceOf(addr).call()
        borrowed = comet.functions.borrowBalanceOf(addr).call()
        return {"network": "base", "protocol": "compound-v3", "market": COMET_USDC,
                "wallet": addr, "supplied_usdc": supplied / 1e6,
                "borrowed_usdc": borrowed / 1e6}
    except Exception as e:
        return {"error": _safe_err(e), "wallet": addr}


async def lending_morpho_pools():
    """Morpho Blue yield pools on Base, top 10 by TVL."""
    pools = await _yields_by_project("morpho-blue", "Base")
    if isinstance(pools, dict):
        return pools
    pools = sorted(pools, key=lambda p: p.get("tvlUsd") or 0, reverse=True)[:10]
    return {"protocol": "morpho-blue", "chain": "Base", "count": len(pools),
            "markets": [_trim_pool(p) for p in pools]}


async def lending_morpho_stable():
    """Highest-APY Morpho Blue stablecoin pools on Base."""
    pools = await _yields_by_project("morpho-blue", "Base")
    if isinstance(pools, dict):
        return pools
    pools = [p for p in pools if p.get("stablecoin")]
    pools = sorted(pools, key=lambda p: p.get("apy") or 0, reverse=True)[:10]
    return {"protocol": "morpho-blue", "chain": "Base", "count": len(pools),
            "markets": [_trim_pool(p) for p in pools]}


async def lending_rates(asset: str):
    """Lending rates for one asset: Aave on-chain + yield pools (Aave/Morpho/Compound).

    Accepts a token address or a curated symbol (USDC, WETH, DAI, ...)."""
    entry = _curated(asset)
    raw = entry["address"] if entry else asset
    try:
        addr = _checksum(raw)
    except Exception:
        return {"error": "invalid address or unknown symbol", "asset": asset}
    meta = _token_meta(addr)
    aave = None
    try:
        aave = _aave_reserve_data(addr)
    except Exception as e:
        aave = {"error": _safe_err(e)}
    pools = await _yields_pools()
    if isinstance(pools, dict):
        return pools
    sym = str(meta.get("symbol") or "").upper()
    mine = [p for p in pools if p.get("chain") == "Base"
            and str(p.get("project", "")).lower() in ("aave-v3", "morpho-blue", "compound-v3")
            and sym and sym in str(p.get("symbol", "")).upper()]
    mine = sorted(mine, key=lambda p: p.get("apy") or 0, reverse=True)[:5]
    return {"asset": addr, "symbol": meta.get("symbol"), "name": meta.get("name"),
            "aave_on_chain": aave,
            "yield_pools": [_trim_pool(p) for p in mine]}


async def lending_top_apy():
    """Top 10 lending APY pools on Base (all lending projects)."""
    pools = await _yields_pools()
    if isinstance(pools, dict):
        return pools
    lending = {"aave-v3", "morpho-blue", "compound-v3", "aave-v2", "spark",
               "moonwell", "seamless-protocol", "fluid-lending", "maple"}
    mine = [p for p in pools if p.get("chain") == "Base"
            and str(p.get("project", "")).lower() in lending]
    mine = sorted(mine, key=lambda p: p.get("apy") or 0, reverse=True)[:10]
    return {"chain": "Base", "count": len(mine),
            "pools": [_trim_pool(p) for p in mine]}


async def lending_stablecoin_rates():
    """Aave V3 supply/borrow APY for USDC, DAI and USDbC on Base."""
    out = []
    for sym in ("USDC", "DAI", "USDBC"):
        entry = _curated(sym)
        if not entry:
            continue
        addr = entry["address"]
        try:
            rd = _aave_reserve_data(addr)
        except Exception as e:
            rd = {"error": _safe_err(e)}
        out.append({"symbol": sym, "asset": addr, **rd})
    return {"network": "base", "protocol": "aave-v3", "markets": out}


async def lending_usdc_rate():
    """Aave V3 USDC market rates on Base."""
    addr = USDC
    try:
        rd = _aave_reserve_data(addr)
    except Exception as e:
        return {"error": _safe_err(e)}
    return {"network": "base", "protocol": "aave-v3", "asset": addr,
            "symbol": "USDC", **rd}


async def lending_weth_rate():
    """Aave V3 WETH market rates on Base."""
    addr = WETH
    try:
        rd = _aave_reserve_data(addr)
    except Exception as e:
        return {"error": _safe_err(e)}
    return {"network": "base", "protocol": "aave-v3", "asset": addr,
            "symbol": "WETH", **rd}

# ---------- v5 STABLECOINS (6) ----------

async def stablecoins_top():
    """Top 10 stablecoins by circulating supply (DeFiLlama)."""
    assets = await _stablecoin_list()
    if isinstance(assets, dict):
        return assets
    assets = sorted(assets, key=lambda a: (a.get("circulating") or {}).get("peggedUSD") or 0, reverse=True)[:10]
    return {"count": len(assets), "stablecoins": [_trim_stable(a) for a in assets]}


async def stablecoins_asset(asset: str):
    """One stablecoin by id, symbol, or gecko_id, with per-chain supply."""
    assets = await _stablecoin_list()
    if isinstance(assets, dict):
        return assets
    a = _stablecoin_find(assets, asset)
    if not a:
        return {"error": f"stablecoin not found: {asset}"}
    chains = {}
    cc = a.get("chainCirculating") or {}
    for ch, v in cc.items():
        cur = (v or {}).get("current") or {}
        chains[ch] = cur.get("peggedUSD")
    return {"id": a.get("id"), "name": a.get("name"), "symbol": a.get("symbol"),
            "gecko_id": a.get("gecko_id"), "peg_type": a.get("pegType"),
            "peg_mechanism": a.get("pegMechanism"), "price": a.get("price"),
            "circulating_usd": (a.get("circulating") or {}).get("peggedUSD"),
            "chains": chains, "price_source": a.get("priceSource")}


async def stablecoins_chains():
    """Stablecoin supply by chain, top 15."""
    data = await _get_json(f"{STABLECOINS}/stablecoinchains")
    if isinstance(data, dict) and "error" in data:
        return data
    rows = data if isinstance(data, list) else []
    def _amt(r):
        for k in ("totalCirculatingUSD", "totalCirculating", "circulating"):
            v = r.get(k)
            if isinstance(v, (int, float)):
                return v
        return 0
    rows = sorted(rows, key=_amt, reverse=True)[:15]
    return {"count": len(rows), "chains": [
        {"chain": r.get("name"), "total_circulating_usd": _amt(r),
         "stablecoin_count": r.get("stablecoinCount")} for r in rows]}


async def stablecoins_pegs():
    """Stablecoins furthest from their $1 peg right now, top 15."""
    data = await _get_json(f"{STABLECOINS}/stablecoinprices")
    if isinstance(data, dict) and "error" in data:
        return data
    # Shape: [{"date": 0, "prices": {stablecoin_id: price, ...}}] — keyed
    # by stablecoin id, not by contract address.
    prices = {}
    for r in (data if isinstance(data, list) else []):
        if isinstance(r, dict) and isinstance(r.get("prices"), dict):
            prices = r["prices"]
            break
    out = []
    for k, v in prices.items():
        if isinstance(v, (int, float)):
            out.append({"id": k, "price": v,
                        "deviation_pct": round((v - 1) * 100, 3)})
    out = sorted(out, key=lambda x: abs(x["deviation_pct"]), reverse=True)[:15]
    return {"count": len(out), "pegs": out}


async def stablecoins_chain(chain: str):
    """Top 15 stablecoins by circulating supply on one chain."""
    assets = await _stablecoin_list()
    if isinstance(assets, dict):
        return assets
    out = []
    for a in assets:
        cc = a.get("chainCirculating") or {}
        for ch, v in cc.items():
            if ch.lower() == chain.lower():
                cur = (v or {}).get("current") or {}
                out.append({"symbol": a.get("symbol"), "id": a.get("id"),
                            "name": a.get("name"),
                            "circulating_usd": cur.get("peggedUSD")})
    out = sorted(out, key=lambda x: x.get("circulating_usd") or 0, reverse=True)[:15]
    return {"chain": chain, "count": len(out), "stablecoins": out}


async def stablecoins_total():
    """Total circulating supply of all stablecoins (DeFiLlama)."""
    assets = await _stablecoin_list()
    if isinstance(assets, dict):
        return assets
    total = sum((a.get("circulating") or {}).get("peggedUSD") or 0 for a in assets)
    return {"total_circulating_usd": round(total, 2), "stablecoin_count": len(assets)}


# ---------- v5 ORACLES (6) ----------

async def oracles_feeds():
    """Chainlink price feeds on Base: ETH/USD, BTC/USD, USDC/USD."""
    feeds = []
    for key, f in CHAINLINK_FEEDS.items():
        r = _chainlink_read(f["address"])
        r["key"] = key
        feeds.append(r)
    return {"network": "base", "source": "chainlink", "feeds": feeds}


async def oracles_price(symbol: str):
    """Chainlink price for one symbol (eth, btc, usdc)."""
    f = CHAINLINK_FEEDS.get(symbol.lower())
    if not f:
        return {"error": f"no Chainlink feed for symbol: {symbol}",
                "available": list(CHAINLINK_FEEDS.keys())}
    return _chainlink_read(f["address"])


async def oracles_eth():
    """Chainlink ETH/USD on Base."""
    return _chainlink_read(CHAINLINK_FEEDS["eth"]["address"])


async def oracles_btc():
    """Chainlink BTC/USD on Base."""
    return _chainlink_read(CHAINLINK_FEEDS["btc"]["address"])


async def oracles_usdc():
    """Chainlink USDC/USD on Base."""
    return _chainlink_read(CHAINLINK_FEEDS["usdc"]["address"])


async def oracles_vs_coingecko():
    """Chainlink ETH/USD vs CoinGecko ETH price (oracle deviation check)."""
    chainlink = _chainlink_read(CHAINLINK_FEEDS["eth"]["address"])
    cg = await _coin_price("ethereum")
    if isinstance(cg, dict) and "error" in cg:
        return {"chainlink": chainlink, "coingecko": cg}
    cg_price = (cg or {}).get("usd")
    out = {"chainlink": chainlink, "coingecko_usd": cg_price}
    if "price" in chainlink and isinstance(cg_price, (int, float)) and cg_price:
        out["deviation_pct"] = round((chainlink["price"] - cg_price) / cg_price * 100, 3)
    return out


# ---------- v5 GOVERNANCE (5) ----------

_GOV_PROPOSALS_Q = """
query { proposals(first: 10, orderBy: "created", orderDirection: desc) {
  id title choices scores scores_total state start end
  space { id name } author } }
"""

_GOV_SPACE_PROPOSALS_Q = """
query($space: String!) { proposals(first: 10, where: {space: $space},
  orderBy: "created", orderDirection: desc) {
  id title choices scores scores_total state start end
  space { id name } author } }
"""

_GOV_PROPOSAL_Q = """
query($id: String!) { proposal(id: $id) {
  id title body choices scores scores_total scores_state state start end
  space { id name } author } }
"""

_GOV_VOTES_Q = """
query($id: String!) { votes(first: 20, where: {proposal: $id},
  orderBy: "vp", orderDirection: desc) { voter choice vp created } }
"""

_GOV_SPACE_Q = """
query($id: String!) { space(id: $id) {
  id name about proposalsCount followersCount } }
"""


async def gov_proposals():
    """Latest 10 Snapshot proposals across all DAOs."""
    data = await _snapshot(_GOV_PROPOSALS_Q)
    if isinstance(data, dict) and "error" in data:
        return data
    return {"count": len(data.get("proposals") or []),
            "proposals": data.get("proposals") or []}


async def gov_space_proposals(space: str):
    """Latest 10 Snapshot proposals for one space (e.g. 'aave.eth')."""
    space = {"aave.eth": "aavedao.eth"}.get(space.lower(), space)
    data = await _snapshot(_GOV_SPACE_PROPOSALS_Q, {"space": space})
    if isinstance(data, dict) and "error" in data:
        return data
    return {"space": space, "count": len(data.get("proposals") or []),
            "proposals": data.get("proposals") or []}


async def gov_proposal(proposal_id: str):
    """One Snapshot proposal by id, with scores."""
    data = await _snapshot(_GOV_PROPOSAL_Q, {"id": proposal_id})
    if isinstance(data, dict) and "error" in data:
        return data
    p = data.get("proposal")
    if not p:
        return {"error": f"proposal not found: {proposal_id}"}
    return p


async def gov_votes(proposal_id: str):
    """Top 20 votes on one Snapshot proposal, by voting power."""
    data = await _snapshot(_GOV_VOTES_Q, {"id": proposal_id})
    if isinstance(data, dict) and "error" in data:
        return data
    return {"proposal": proposal_id, "count": len(data.get("votes") or []),
            "votes": data.get("votes") or []}


async def gov_space(space: str):
    """One Snapshot space: name, about, proposal/follower counts."""
    space = {"aave.eth": "aavedao.eth"}.get(space.lower(), space)
    data = await _snapshot(_GOV_SPACE_Q, {"id": space})
    if isinstance(data, dict) and "error" in data:
        return data
    s = data.get("space")
    if not s:
        return {"error": f"space not found: {space}"}
    return s

# ---------- v5 GAS (5) ----------

async def chain_gas_base_fee():
    """Current base fee + predicted next-block base fee (EIP-1559 formula)."""
    blk = w3.eth.get_block("latest")
    base = blk["baseFeePerGas"]
    gas_used = blk["gasUsed"]
    gas_limit = blk["gasLimit"]
    target = gas_limit // 2
    if gas_used > target:
        nxt = base * (1 + 0.125 * (gas_used - target) / target)
    else:
        nxt = base * (1 - 0.125 * (target - gas_used) / target)
    return {"network": "base", "block": blk["number"],
            "base_fee_gwei": base / 1e9,
            "predicted_next_base_fee_gwei": round(nxt / 1e9, 4),
            "gas_used": gas_used, "gas_limit": gas_limit,
            "gas_used_pct": round(gas_used / gas_limit * 100, 2)}


async def chain_gas_fee_history(blocks: int):
    """Fee history for the last N blocks (1-20): base fee + priority percentiles."""
    if blocks < 1 or blocks > 20:
        return {"error": "blocks must be 1-20", "blocks": blocks}
    fh = w3.eth.fee_history(blocks, "latest", [50])
    return {"network": "base", "blocks": blocks,
            "oldest_block": fh["oldestBlock"],
            "base_fee_per_gas_gwei": [round(b / 1e9, 4) for b in fh["baseFeePerGas"]],
            "gas_used_ratio": [round(r, 3) for r in fh["gasUsedRatio"]],
            "priority_fee_p50_gwei": [[round(v / 1e9, 4) for v in r] for r in fh["reward"]]}


async def chain_gas_transfer_cost():
    """Cost of a plain 21,000-gas ETH transfer on Base right now."""
    gp = w3.eth.gas_price
    cost_wei = gp * 21000
    return {"network": "base", "gas_price_gwei": gp / 1e9,
            "gas_limit": 21000, "cost_wei": cost_wei,
            "cost_eth": cost_wei / 1e18}


async def chain_gas_transfer_cost_usd():
    """Cost of a plain ETH transfer on Base in USD."""
    gp = w3.eth.gas_price
    cost_eth = gp * 21000 / 1e18
    eth = await _coin_price("ethereum")
    if isinstance(eth, dict) and "error" in eth:
        return {"network": "base", "gas_price_gwei": gp / 1e9, "cost_eth": cost_eth,
                "cost_usd": None, "error": eth["error"]}
    return {"network": "base", "gas_price_gwei": gp / 1e9,
            "cost_eth": cost_eth, "eth_usd": eth.get("usd"),
            "cost_usd": round(cost_eth * eth["usd"], 6)}


async def chain_gas_max_fee():
    """Current base fee + max priority fee (fast-lane fee estimate)."""
    try:
        mp = w3.eth.max_priority_fee
    except Exception:
        mp = None
    base = w3.eth.get_block("latest")["baseFeePerGas"]
    return {"network": "base", "base_fee_gwei": base / 1e9,
            "max_priority_fee_gwei": (mp / 1e9) if mp is not None else None,
            "max_fee_gwei": ((base + mp) / 1e9) if mp is not None else None}


# ---------- v5 NFTS (6) ----------

async def nft_token_uri(collection: str, token_id: str):
    """Raw tokenURI for one NFT token."""
    try:
        c = _checksum(collection)
    except Exception:
        return {"error": "invalid collection address", "collection": collection}
    try:
        tid = int(token_id)
    except ValueError:
        return {"error": "token_id must be an integer", "collection": c}
    try:
        raw = _eth_call(c, "0x" + SEL_TOKEN_URI + int(tid).to_bytes(32, "big").hex())
        uri = _decode_string(raw)
        return {"collection": c, "token_id": tid, "token_uri": uri, "network": "base"}
    except Exception as e:
        return {"error": _safe_err(e), "collection": c, "token_id": tid}


async def nft_token_image(collection: str, token_id: str):
    """Image URL from one NFT token's metadata."""
    try:
        c = _checksum(collection)
    except Exception:
        return {"error": "invalid collection address", "collection": collection}
    try:
        tid = int(token_id)
    except ValueError:
        return {"error": "token_id must be an integer", "collection": c}
    try:
        raw = _eth_call(c, "0x" + SEL_TOKEN_URI + int(tid).to_bytes(32, "big").hex())
        uri = _decode_string(raw)
    except Exception as e:
        return {"error": _safe_err(e), "collection": c, "token_id": tid}
    meta = _decode_data_uri(uri)
    if meta is None:
        meta = await _fetch_nft_metadata(uri) if uri else None
    if not meta:
        return {"collection": c, "token_id": tid, "token_uri": uri,
                "image": None, "error": "could not fetch metadata"}
    return {"collection": c, "token_id": tid, "token_uri": uri,
            "name": meta.get("name"),
            "image": _ipfs_to_http(meta.get("image")) if meta.get("image") else None,
            "network": "base"}


async def nft_token_attributes(collection: str, token_id: str):
    """Traits/attributes from one NFT token's metadata."""
    try:
        c = _checksum(collection)
    except Exception:
        return {"error": "invalid collection address", "collection": collection}
    try:
        tid = int(token_id)
    except ValueError:
        return {"error": "token_id must be an integer", "collection": c}
    try:
        raw = _eth_call(c, "0x" + SEL_TOKEN_URI + int(tid).to_bytes(32, "big").hex())
        uri = _decode_string(raw)
    except Exception as e:
        return {"error": _safe_err(e), "collection": c, "token_id": tid}
    meta = _decode_data_uri(uri)
    if meta is None:
        meta = await _fetch_nft_metadata(uri) if uri else None
    if not meta:
        return {"collection": c, "token_id": tid, "token_uri": uri,
                "attributes": None, "error": "could not fetch metadata"}
    return {"collection": c, "token_id": tid, "token_uri": uri,
            "name": meta.get("name"),
            "attributes": meta.get("attributes") or meta.get("traits") or [],
            "network": "base"}


async def nft1155_balance(collection: str, wallet: str, token_id: str):
    """ERC1155 balance of one wallet for one token id."""
    try:
        addr = _checksum(collection)
        holder = _checksum(wallet)
    except Exception:
        return {"error": "invalid address", "collection": collection, "wallet": wallet}
    try:
        tid = int(token_id)
    except ValueError:
        return {"error": "token_id must be an integer", "collection": addr, "wallet": holder}
    try:
        data = "0x" + SEL_BALANCE_1155 + (b"\x00" * 12 + bytes.fromhex(holder[2:])).hex() + int(tid).to_bytes(32, "big").hex()
        raw = _eth_call(addr, data)
        return {"collection": addr, "wallet": holder, "token_id": tid,
                "balance": int.from_bytes(raw, "big"), "standard": "erc1155", "network": "base"}
    except Exception as e:
        return {"error": _safe_err(e), "collection": addr, "wallet": holder,
                "token_id": tid}


async def nft1155_uri(collection: str, token_id: str):
    """ERC1155 metadata URI for one token id."""
    try:
        addr = _checksum(collection)
    except Exception:
        return {"error": "invalid collection address", "collection": collection}
    try:
        tid = int(token_id)
    except ValueError:
        return {"error": "token_id must be an integer", "collection": addr}
    try:
        data = "0x" + SEL_URI_1155 + int(tid).to_bytes(32, "big").hex()
        raw = _eth_call(addr, data)
        uri = _decode_string(raw)
        return {"collection": addr, "token_id": tid, "uri": uri,
                "standard": "erc1155", "network": "base"}
    except Exception as e:
        return {"error": _safe_err(e), "collection": addr, "token_id": tid}


async def nft1155_supply(collection: str, token_id: str):
    """ERC1155 total supply for one token id (if the contract tracks it)."""
    try:
        addr = _checksum(collection)
    except Exception:
        return {"error": "invalid collection address", "collection": collection}
    try:
        tid = int(token_id)
    except ValueError:
        return {"error": "token_id must be an integer", "collection": addr}
    try:
        data = "0x" + SEL_TOTALSUPPLY_1155 + int(tid).to_bytes(32, "big").hex()
        raw = _eth_call(addr, data)
        return {"collection": addr, "token_id": tid,
                "total_supply": int.from_bytes(raw, "big"), "standard": "erc1155",
                "network": "base"}
    except Exception:
        # Many ERC1155s (incl. Zora1155) do not implement totalSupply(uint256).
        return {"collection": addr, "token_id": tid, "total_supply": None,
                "enumerable": False,
                "note": "contract does not implement ERC1155Supply totalSupply(uint256)"}


# ---------- v5 DEFI (12) ----------

async def defi_protocol(slug: str):
    """One protocol's TVL detail by slug (DeFiLlama /protocols)."""
    data = await _get_json(f"{LLAMA}/protocols")
    if isinstance(data, dict) and "error" in data:
        return data
    slug = {"aave": "aave-v3"}.get(slug.lower(), slug)
    for p in data:
        if str(p.get("slug", "")).lower() == slug.lower():
            chain_tvls = p.get("chainTvls") or {}
            return {"slug": p.get("slug"), "name": p.get("name"),
                    "category": p.get("category"), "tvl_usd": p.get("tvl"),
                    "chains": p.get("chains"), "chain_tvls": chain_tvls,
                    "base_tvl_usd": chain_tvls.get("Base"),
                    "url": p.get("url"), "description": p.get("description")}
    return {"error": f"protocol not found: {slug}"}


async def defi_chains():
    """TVL by chain, top 20."""
    data = await _get_json(f"{LLAMA}/v2/chains")
    if isinstance(data, dict) and "error" in data:
        return data
    rows = sorted(data, key=lambda x: x.get("tvl") or 0, reverse=True)[:20]
    return {"count": len(rows), "chains": [
        {"chain": r.get("name"), "tvl_usd": r.get("tvl"),
         "token_symbol": r.get("tokenSymbol")} for r in rows]}


async def defi_chain(chain: str):
    """TVL for one chain."""
    data = await _get_json(f"{LLAMA}/v2/chains")
    if isinstance(data, dict) and "error" in data:
        return data
    for r in data:
        if str(r.get("name", "")).lower() == chain.lower():
            return {"chain": r.get("name"), "tvl_usd": r.get("tvl"),
                    "token_symbol": r.get("tokenSymbol")}
    return {"error": f"chain not found: {chain}"}


async def defi_chain_history(chain: str):
    """TVL history for one chain: first, latest, change over 30 days."""
    data = await _get_json(f"{LLAMA}/v2/historicalChainTvl/{chain}")
    if isinstance(data, dict) and "error" in data:
        return data
    pts = data if isinstance(data, list) else []
    if not pts:
        return {"error": f"no TVL history for chain: {chain}"}
    last30 = pts[-30:]
    first, last = pts[0], pts[-1]
    return {"chain": chain, "points": len(pts),
            "first": first, "latest": last,
            "change_30d_pct": round((last30[-1]["tvl"] - last30[0]["tvl"]) / last30[0]["tvl"] * 100, 2) if len(last30) > 1 and last30[0].get("tvl") else None,
            "last_30_days": last30}


async def defi_fees_overview():
    """Top 10 protocols by 24h fees (all chains)."""
    data = await _get_json(f"{LLAMA}/overview/fees", params={"excludeTotalDataChart": "true", "excludeTotalDataChartBreakdown": "true"})
    if isinstance(data, dict) and "error" in data:
        return data
    protos = (data or {}).get("protocols") or []
    protos = sorted(protos, key=lambda p: p.get("total24h") or 0, reverse=True)[:10]
    return {"total_24h_usd": (data or {}).get("total24h"),
            "count": len(protos),
            "protocols": [{"name": p.get("name"), "slug": p.get("slug"),
                           "fees_24h_usd": p.get("total24h"),
                           "fees_7d_usd": p.get("total7d")} for p in protos]}


async def defi_yields_chart(pool: str):
    """TVL/APY history for one yield pool (last 30 points)."""
    data = await _get_json(f"{YIELDS}/chart/{pool}")
    if isinstance(data, dict) and "error" in data:
        return data
    pts = (data or {}).get("data") or []
    if not pts:
        return {"error": f"no chart data for pool: {pool}", "pool": pool}
    return {"pool": pool, "points": len(pts),
            "latest": pts[-1], "last_30": pts[-30:]}


async def defi_yields_il(pool: str):
    """Impermanent-loss risk + APY for one yield pool."""
    pools = await _yields_pools()
    if isinstance(pools, dict):
        return pools
    for p in pools:
        if p.get("pool") == pool:
            return {"pool": pool, "symbol": p.get("symbol"),
                    "project": p.get("project"), "chain": p.get("chain"),
                    "apy_pct": p.get("apy"), "apy_base_pct": p.get("apyBase"),
                    "apy_reward_pct": p.get("apyReward"),
                    "tvl_usd": p.get("tvlUsd"),
                    "il_7d_pct": p.get("il7d"), "il_risk": p.get("ilRisk"),
                    "stablecoin": p.get("stablecoin")}
    return {"error": f"pool not found: {pool}"}


async def defi_yields_project(project: str):
    """Top 10 yield pools for one project, by APY."""
    pools = await _yields_pools()
    if isinstance(pools, dict):
        return pools
    mine = [p for p in pools if str(p.get("project", "")).lower() == project.lower()]
    mine = sorted(mine, key=lambda p: p.get("apy") or 0, reverse=True)[:10]
    return {"project": project, "count": len(mine),
            "pools": [_trim_pool(p) for p in mine]}


async def defi_yields_token(symbol: str):
    """Top 10 yield pools for one token symbol, by APY (all chains)."""
    pools = await _yields_pools()
    if isinstance(pools, dict):
        return pools
    key = symbol.upper()
    mine = [p for p in pools if key in str(p.get("symbol", "")).upper()]
    mine = sorted(mine, key=lambda p: p.get("apy") or 0, reverse=True)[:10]
    return {"symbol": symbol, "count": len(mine),
            "pools": [_trim_pool(p) for p in mine]}


async def defi_yields_stable(chain: str):
    """Top 10 stablecoin yield pools on one chain, by APY."""
    pools = await _yields_pools()
    if isinstance(pools, dict):
        return pools
    mine = [p for p in pools if p.get("stablecoin")
            and str(p.get("chain", "")).lower() == chain.lower()]
    mine = sorted(mine, key=lambda p: p.get("apy") or 0, reverse=True)[:10]
    return {"chain": chain, "count": len(mine),
            "pools": [_trim_pool(p) for p in mine]}


async def defi_dex_volume_7d():
    """Total DEX volume, last 7 days (all chains)."""
    data = await _get_json(f"{LLAMA}/overview/dexs", params={"excludeTotalDataChart": "true", "excludeTotalDataChartBreakdown": "true"})
    if isinstance(data, dict) and "error" in data:
        return data
    protos = (data or {}).get("protocols") or []
    return {"total_7d_usd": (data or {}).get("total7d"),
            "total_24h_usd": (data or {}).get("total24h"),
            "dex_count": len(protos)}


async def defi_dex_volume_base_7d():
    """Total DEX volume on Base, last 7 days."""
    data = await _get_json(f"{LLAMA}/overview/dexs/Base", params={"excludeTotalDataChart": "true", "excludeTotalDataChartBreakdown": "true"})
    if isinstance(data, dict) and "error" in data:
        return data
    protos = (data or {}).get("protocols") or []
    return {"chain": "Base", "total_7d_usd": (data or {}).get("total7d"),
            "total_24h_usd": (data or {}).get("total24h"),
            "dex_count": len(protos)}

# ---------- v5 DEX (8) ----------

async def dex_top_volume(n: int):
    """Top N DEXs by 24h volume (1-25, all chains)."""
    if n < 1 or n > 25:
        return {"error": "n must be 1-25", "n": n}
    data = await _get_json(f"{LLAMA}/overview/dexs", params={"excludeTotalDataChart": "true", "excludeTotalDataChartBreakdown": "true"})
    if isinstance(data, dict) and "error" in data:
        return data
    protos = (data or {}).get("protocols") or []
    protos = sorted(protos, key=lambda p: p.get("total24h") or 0, reverse=True)[:n]
    return {"count": len(protos), "dexs": [
        {"name": p.get("name"), "slug": p.get("slug"),
         "volume_24h_usd": p.get("total24h"), "volume_7d_usd": p.get("total7d"),
         "chains": p.get("chains")} for p in protos]}


async def dex_volume_chain(chain: str):
    """Total DEX volume for one chain (24h + 7d)."""
    chain = {"base": "Base", "ethereum": "Ethereum",
             "arbitrum": "Arbitrum", "solana": "Solana", "bsc": "BSC",
             "polygon": "Polygon", "optimism": "Optimism",
             "avalanche": "Avalanche"}.get(chain.lower(), chain)
    data = await _get_json(f"{LLAMA}/overview/dexs/{chain}", params={"excludeTotalDataChart": "true", "excludeTotalDataChartBreakdown": "true"})
    if isinstance(data, dict) and "error" in data:
        return data
    protos = (data or {}).get("protocols") or []
    return {"chain": chain, "total_24h_usd": (data or {}).get("total24h"),
            "total_7d_usd": (data or {}).get("total7d"),
            "dex_count": len(protos)}


async def dex_chains():
    """DEX volume by chain for the major chains."""
    chains = ["Base", "Ethereum", "Arbitrum", "Solana", "BSC", "Polygon",
              "Optimism", "Avalanche"]
    out = []
    for ch in chains:
        data = await _get_json(f"{LLAMA}/overview/dexs/{ch}", params={"excludeTotalDataChart": "true", "excludeTotalDataChartBreakdown": "true"})
        if isinstance(data, dict) and "error" in data:
            out.append({"chain": ch, "error": data["error"]})
        else:
            out.append({"chain": ch, "total_24h_usd": (data or {}).get("total24h"),
                        "total_7d_usd": (data or {}).get("total7d")})
    out = sorted(out, key=lambda x: x.get("total_24h_usd") or 0, reverse=True)
    return {"count": len(out), "chains": out}


async def dex_top_fees():
    """Top 10 DEXs by 24h fees."""
    data = await _get_json(f"{LLAMA}/overview/fees", params={"excludeTotalDataChart": "true", "excludeTotalDataChartBreakdown": "true"})
    if isinstance(data, dict) and "error" in data:
        return data
    protos = (data or {}).get("protocols") or []
    dexs = [p for p in protos if str(p.get("category", "")).lower() in ("dexes", "dex")]
    if not dexs:
        dexs = protos
    dexs = sorted(dexs, key=lambda p: p.get("total24h") or 0, reverse=True)[:10]
    return {"count": len(dexs), "dexs": [
        {"name": p.get("name"), "slug": p.get("slug"),
         "fees_24h_usd": p.get("total24h"), "fees_7d_usd": p.get("total7d")}
        for p in dexs]}


async def dex_fees_chains(protocol: str):
    """Fee breakdown by chain for one protocol (DeFiLlama fees summary)."""
    data = await _get_json(f"{LLAMA}/summary/fees/{protocol}")
    if isinstance(data, dict) and "error" in data:
        return data
    return {"protocol": protocol,
            "total_24h_usd": (data or {}).get("total24h"),
            "total_7d_usd": (data or {}).get("total7d"),
            "total_all_time_usd": (data or {}).get("totalAllTime"),
            "chains": (data or {}).get("chains"),
            "breakdown_24h": (data or {}).get("breakdown24h")}


async def dex_pair_txns(chain: str, pair: str):
    """Transactions + volume for one DEX pair."""
    data = await _get_json(f"{DEXSCREENER}/latest/dex/pairs/{chain}/{pair}")
    if isinstance(data, dict) and "error" in data:
        return data
    pairs = (data or {}).get("pairs") or []
    if not pairs:
        return {"error": f"pair not found: {chain}/{pair}"}
    p = pairs[0]
    out = {"chain": chain, "pair": pair, "dex": p.get("dexId"),
           "base_token": p.get("baseToken"), "quote_token": p.get("quoteToken"),
           "price_usd": p.get("priceUsd"), "liquidity_usd": (p.get("liquidity") or {}).get("usd"),
           "volume_24h_usd": (p.get("volume") or {}).get("h24"),
           "txns": p.get("txns"), "url": p.get("url")}
    if chain == "base":
        rej = _stablecoin_sanity(
            (p.get("baseToken") or {}).get("address"), p.get("priceUsd"))
        if rej:
            out["price_usd"] = None
            out["price_sanity"] = "rejected_out_of_band"
            out["stablecoin_symbol"] = rej["symbol"]
            out["rejected_price_usd"] = rej["rejected_price_usd"]
            out["sanity_band_usd"] = rej["sanity_band_usd"]
    return out


async def dex_pairs_token(token: str):
    """Top 10 DEX pairs for one token, by liquidity."""
    try:
        addr = _checksum(token)
    except Exception:
        return {"error": "invalid address", "token": token}
    pairs = await _dex_pairs_for_token(addr)
    if isinstance(pairs, dict):
        return pairs
    pairs = sorted(pairs, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0, reverse=True)[:10]
    return {"token": token, "count": len(pairs),
            "pairs": [_trim_pair(p) for p in pairs]}


async def dex_pair_chain(token: str, chain: str):
    """Best DEX pair for one token on one chain, by liquidity."""
    try:
        addr = _checksum(token)
    except Exception:
        return {"error": "invalid address", "token": token}
    pairs = await _dex_pairs_for_token(addr, any_side=True)
    if isinstance(pairs, dict):
        return pairs
    mine = [p for p in pairs if str(p.get("chainId", "")).lower() == chain.lower()]
    if not mine:
        return {"error": f"no pair for {token} on chain {chain}"}
    mine = sorted(mine, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0, reverse=True)
    return {"token": token, "chain": chain, "pair": _trim_pair(mine[0])}


# ---------- v5 WALLETS (7) ----------

async def wallet_approvals(address: str):
    """Token allowances a wallet has granted to Permit2, routers, Aave."""
    try:
        holder = _checksum(address)
    except Exception:
        return {"error": "invalid address", "address": address}
    out = []
    for sym in ("USDC", "WETH"):
        entry = _curated(sym)
        for sp in SPENDERS:
            try:
                al = _allowance(entry["address"], holder, sp["address"])
            except Exception as e:
                al = {"error": _safe_err(e)}
            out.append({"token": sym, "spender": sp["name"],
                        "spender_address": sp["address"], **al})
    return {"wallet": holder, "approvals": out}


async def wallet_approvals_token(address: str, token: str):
    """Allowances one wallet granted for one token (by address or symbol)."""
    try:
        holder = _checksum(address)
    except Exception:
        return {"error": "invalid address", "address": address}
    try:
        taddr = _checksum(token)
    except Exception:
        t = _curated(token)
        if not t:
            return {"error": f"token not found: {token}"}
        taddr = t["address"]
    out = []
    for sp in SPENDERS:
        try:
            al = _allowance(taddr, holder, sp["address"])
        except Exception as e:
            al = {"error": _safe_err(e)}
        out.append({"spender": sp["name"], "spender_address": sp["address"], **al})
    return {"wallet": holder, "token": taddr, "approvals": out}


async def wallet_token_value(address: str, token: str):
    """One wallet's balance of one token + USD value."""
    try:
        holder = _checksum(address)
    except Exception:
        return {"error": "invalid address", "address": address}
    try:
        taddr = _checksum(token)
    except Exception:
        t = _curated(token)
        if not t:
            return {"error": f"token not found: {token}"}
        taddr = t["address"]
    try:
        meta = _token_meta(taddr)
    except Exception as e:
        return {"error": _safe_err(e), "token": taddr}
    raw = _erc20_balance(taddr, holder)
    bal = raw / (10 ** meta["decimals"])
    price = None
    pairs = await _dex_pairs_for_token(taddr)
    if isinstance(pairs, list) and pairs:
        best = _best_pair(pairs)
        if best:
            try:
                price = float(best.get("priceUsd"))
            except Exception:
                price = None
    out = {"wallet": holder, "token": taddr, "symbol": meta.get("symbol"),
           "name": meta.get("name"), "decimals": meta["decimals"],
           "balance": bal, "price_usd": price}
    if price is not None:
        out["value_usd"] = round(bal * price, 2)
    return out


async def wallet_cbeth_balance(address: str):
    """Wallet cbETH balance."""
    try:
        holder = _checksum(address)
    except Exception:
        return {"error": "invalid address", "address": address}
    meta = _curated("cbETH")
    raw = _erc20_balance(meta["address"], holder)
    return {"wallet": holder, "token": meta["address"], "symbol": "cbETH",
            "decimals": meta["decimals"], "balance": raw / 10 ** meta["decimals"]}


async def wallet_dai_balance(address: str):
    """Wallet DAI balance."""
    try:
        holder = _checksum(address)
    except Exception:
        return {"error": "invalid address", "address": address}
    meta = _curated("DAI")
    raw = _erc20_balance(meta["address"], holder)
    return {"wallet": holder, "token": meta["address"], "symbol": "DAI",
            "decimals": meta["decimals"], "balance": raw / 10 ** meta["decimals"]}


async def wallet_usdbc_balance(address: str):
    """Wallet USDbC (bridged USDC) balance."""
    try:
        holder = _checksum(address)
    except Exception:
        return {"error": "invalid address", "address": address}
    meta = _curated("USDbC")
    raw = _erc20_balance(meta["address"], holder)
    return {"wallet": holder, "token": meta["address"], "symbol": "USDbC",
            "decimals": meta["decimals"], "balance": raw / 10 ** meta["decimals"]}


async def wallet_higher_balance(address: str):
    """Wallet HIGHER balance."""
    try:
        holder = _checksum(address)
    except Exception:
        return {"error": "invalid address", "address": address}
    meta = _curated("HIGHER")
    raw = _erc20_balance(meta["address"], holder)
    return {"wallet": holder, "token": meta["address"], "symbol": "HIGHER",
            "decimals": meta["decimals"], "balance": raw / 10 ** meta["decimals"]}


# ---------- v5 MEMECOINS (5) ----------

async def memes_new_pairs():
    """Newest Base pairs on Dexscreener (latest token profiles)."""
    data = await _get_json(f"{DEXSCREENER}/token-profiles/latest/v1")
    if isinstance(data, dict) and "error" in data:
        return data
    rows = [r for r in (data if isinstance(data, list) else [])
            if str(r.get("chainId", "")).lower() == "base"]
    return {"chain": "base", "count": len(rows[:20]),
            "pairs": [{"token_address": r.get("tokenAddress"),
                       "chain_id": r.get("chainId"),
                       "url": r.get("url"), "description": r.get("description")}
                      for r in rows[:20]]}


async def memes_trending():
    """Top 15 Base pairs by 24h volume across the main Base tokens."""
    seen = {}
    addrs = []
    for sym in ("USDC", "WETH", "CBETH", "HIGHER"):
        t = _curated(sym)
        if t:
            addrs.append(t["address"])
    addrs += [m["address"] for m in MEME_TOKENS]
    for addr in addrs:
        data = await _get_json(f"{DEXSCREENER}/latest/dex/tokens/{addr}")
        if isinstance(data, dict) and "error" in data:
            continue
        for p in (data or {}).get("pairs") or []:
            if str(p.get("chainId", "")).lower() != "base":
                continue
            seen[p.get("pairAddress")] = p
    pairs = sorted(seen.values(),
                   key=lambda p: (p.get("volume") or {}).get("h24") or 0,
                   reverse=True)[:15]
    return {"chain": "base", "count": len(pairs),
            "pairs": [_trim_pair(p) for p in pairs]}


async def memes_boosted():
    """Latest boosted Base tokens on Dexscreener."""
    data = await _get_json(f"{DEXSCREENER}/token-boosts/latest/v1")
    if isinstance(data, dict) and "error" in data:
        return data
    rows = [r for r in (data if isinstance(data, list) else [])
            if str(r.get("chainId", "")).lower() == "base"]
    return {"chain": "base", "count": len(rows[:20]),
            "boosted": [{"token_address": r.get("tokenAddress"),
                         "total_amount": r.get("totalAmount"),
                         "amount": r.get("amount"),
                         "description": r.get("description"),
                         "url": r.get("url")} for r in rows[:20]]}


async def memes_price_change(token: str):
    """Price changes (5m/1h/6h/24h) for one token's best pair."""
    try:
        addr = _checksum(token)
    except Exception:
        t = _curated(token)
        if not t:
            return {"error": "token not found", "token": token}
        addr = t["address"]
    pairs = await _dex_pairs_for_token(addr)
    if isinstance(pairs, dict):
        return pairs
    if not pairs:
        return {"error": f"no pairs for token: {token}"}
    best = sorted(pairs, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0, reverse=True)[0]
    return {"token": token, "pair": _trim_pair(best),
            "price_change": best.get("priceChange")}


async def memes_holders(token: str):
    """Holder count + top holders for one token (GoPlus)."""
    try:
        addr = _checksum(token)
    except Exception:
        t = _curated(token)
        if not t:
            return {"error": f"token not found: {token}"}
        addr = t["address"]
    entry = await _goplus_token(addr)
    if isinstance(entry, dict) and "error" in entry:
        return entry
    holders = entry.get("holders") or []
    return {"token": addr, "holder_count": entry.get("holder_count"),
            "top_holders": holders[:10],
            "is_honeypot": entry.get("is_honeypot"),
            "is_mintable": entry.get("is_mintable")}

# ---------- v5 PREDICTION (6) ----------

async def predict_markets():
    """Top 15 active Polymarket markets by liquidity."""
    data = await _get_json(f"{GAMMA}/markets", params={"limit": 50, "active": "true"})
    if isinstance(data, dict) and "error" in data:
        return data
    markets = data if isinstance(data, list) else []
    def _liq(m):
        try:
            return float(m.get("liquidity") or 0)
        except Exception:
            return 0
    markets = sorted(markets, key=_liq, reverse=True)[:15]
    return {"count": len(markets), "markets": [_trim_market(m) for m in markets]}


async def predict_trending():
    """Top 15 active Polymarket markets by 24h volume."""
    data = await _get_json(f"{GAMMA}/markets", params={"limit": 50, "active": "true"})
    if isinstance(data, dict) and "error" in data:
        return data
    markets = data if isinstance(data, list) else []
    def _vol(m):
        try:
            return float(m.get("volume24hr") or 0)
        except Exception:
            return 0
    markets = sorted(markets, key=_vol, reverse=True)[:15]
    return {"count": len(markets), "markets": [_trim_market(m) for m in markets]}


async def predict_search(query: str):
    """Search active Polymarket markets by keyword in the question."""
    data = await _get_json(f"{GAMMA}/markets", params={"limit": 100, "active": "true"})
    if isinstance(data, dict) and "error" in data:
        return data
    markets = data if isinstance(data, list) else []
    q = query.lower()
    mine = [m for m in markets if q in str(m.get("question", "")).lower()]
    mine = sorted(mine, key=lambda m: float(m.get("liquidity") or 0), reverse=True)[:15]
    return {"query": query, "count": len(mine),
            "markets": [_trim_market(m) for m in mine]}


async def predict_events():
    """Latest 20 active Polymarket events."""
    data = await _get_json(f"{GAMMA}/events", params={"limit": 20, "active": "true"})
    if isinstance(data, dict) and "error" in data:
        return data
    events = data if isinstance(data, list) else []
    return {"count": len(events), "events": [
        {"id": e.get("id"), "slug": e.get("slug"), "title": e.get("title"),
         "volume_24h": e.get("volume24hr"), "volume": e.get("volume"),
         "market_count": len(e.get("markets") or []),
         "url": f"https://polymarket.com/event/{e.get('slug')}" if e.get("slug") else None}
        for e in events]}


async def predict_market(slug: str):
    """One Polymarket market by slug, with outcomes and prices."""
    data = await _get_json(f"{GAMMA}/markets/slug/{slug}")
    if isinstance(data, dict) and "error" in data:
        # Fall back to filtering the list endpoint.
        data2 = await _get_json(f"{GAMMA}/markets", params={"limit": 100, "active": "true"})
        if isinstance(data2, dict) and "error" in data2:
            return data
        for m in (data2 if isinstance(data2, list) else []):
            if str(m.get("slug", "")).lower() == slug.lower():
                return _trim_market(m)
        return {"error": f"market not found: {slug}"}
    if isinstance(data, dict) and data.get("slug"):
        return _trim_market(data)
    return {"error": f"market not found: {slug}"}


async def predict_closing():
    """Active Polymarket markets ending soonest (next 15 by end date)."""
    data = await _get_json(f"{GAMMA}/markets", params={"limit": 100, "active": "true"})
    if isinstance(data, dict) and "error" in data:
        return data
    markets = data if isinstance(data, list) else []
    mine = [m for m in markets if m.get("endDate")]
    mine = sorted(mine, key=lambda m: m.get("endDate") or "")[:15]
    return {"count": len(mine), "markets": [_trim_market(m) for m in mine]}



# ---------- PREDICTION + PERPS (9, Dec 21, 2026) ----------
# House standard for this family: every response echoes its input and
# carries as_of (when the upstream data was fetched, UTC) + source.
# Upstream failure returns an explicit error dict with the input echo —
# never fabricated or stale-as-fresh data. Hyperliquid metaAndAssetCtxs
# and predictedFundings weigh 20 against a 1,200 weight/min/IP budget,
# so they are cached 15s in-process; as_of is the fetch time and
# cache_age_seconds discloses how old the snapshot is.

def _as_of_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json_list_field(v):
    """Gamma encodes outcomes/outcomePrices/clobTokenIds as JSON strings."""
    if isinstance(v, list):
        return v
    if isinstance(v, str):
        try:
            out = json.loads(v)
            return out if isinstance(out, list) else []
        except Exception:
            return []
    return []


def _prob(x):
    try:
        return round(float(x), 6)
    except Exception:
        return None


def _rate(x):
    """Funding/premium rates need more than 6dp (BTC hourly ~7e-6)."""
    try:
        return round(float(x), 10)
    except Exception:
        return None


def _market_odds_row(m):
    outcomes = _json_list_field(m.get("outcomes"))
    prices = _json_list_field(m.get("outcomePrices"))
    return {
        "id": m.get("id"), "slug": m.get("slug"),
        "question": m.get("question"),
        "outcomes": [{"outcome": o, "price": _prob(prices[i]) if i < len(prices) else None,
                      "implied_probability_pct": (round(float(prices[i]) * 100, 2)
                                                  if i < len(prices) and _prob(prices[i]) is not None else None)}
                     for i, o in enumerate(outcomes)],
        "best_bid": m.get("bestBid"), "best_ask": m.get("bestAsk"),
        "spread": m.get("spread"), "last_trade_price": m.get("lastTradePrice"),
        "one_day_price_change": m.get("oneDayPriceChange"),
        "volume_24h_usd": _prob(m.get("volume24hr")),
        "liquidity_usd": _prob(m.get("liquidity")),
        "end_date": m.get("endDate"), "active": m.get("active"),
        "closed": m.get("closed"), "upstream_updated_at": m.get("updatedAt"),
        "url": f"https://polymarket.com/event/{m.get('slug')}" if m.get("slug") else None,
    }


async def _gamma_market_by_slug(slug):
    data = await _get_json(f"{GAMMA}/markets/slug/{slug}")
    if isinstance(data, dict) and data.get("error") == "":
        # httpx timeouts stringify empty in _get_json; retry once, then
        # report honestly instead of an empty error.
        data = await _get_json(f"{GAMMA}/markets/slug/{slug}")
        if isinstance(data, dict) and data.get("error") == "":
            data = {"error": "upstream timeout fetching market from Gamma",
                    "url": f"{GAMMA}/markets/slug/{slug}"}
    if isinstance(data, dict) and "error" in data:
        return data
    if isinstance(data, dict) and data.get("slug"):
        return data
    return {"error": f"market not found: {slug}", "url": f"{GAMMA}/markets/slug/{slug}"}


async def predict_movers():
    """Biggest 24h odds movers among Polymarket's highest-volume markets."""
    data = await _get_json(f"{GAMMA}/markets", params={
        "limit": 100, "active": "true", "closed": "false",
        "order": "volume24hr", "ascending": "false"})
    if isinstance(data, dict) and "error" in data:
        return {"input": {}, "as_of": _as_of_now(), "source": "polymarket-gamma", **data}
    markets = [m for m in (data if isinstance(data, list) else [])
               if isinstance(m.get("oneDayPriceChange"), (int, float))]
    markets.sort(key=lambda m: abs(m["oneDayPriceChange"]), reverse=True)
    return {"input": {"universe": "top 100 active markets by 24h volume",
                      "ranked_by": "abs(oneDayPriceChange)"},
            "as_of": _as_of_now(), "source": "polymarket-gamma",
            "count": min(len(markets), 15),
            "markets": [_market_odds_row(m) for m in markets[:15]]}


async def predict_event(slug: str):
    """One Polymarket event by slug with its top markets' odds."""
    data = await _get_json(f"{GAMMA}/events/slug/{slug}")
    if isinstance(data, dict) and "error" in data:
        return {"input": {"slug": slug}, "as_of": _as_of_now(),
                "source": "polymarket-gamma", **data}
    if not (isinstance(data, dict) and data.get("slug")):
        return {"input": {"slug": slug}, "as_of": _as_of_now(),
                "source": "polymarket-gamma",
                "error": f"event not found: {slug}"}
    markets = data.get("markets") or []
    markets = sorted(markets, key=lambda m: _prob(m.get("volume24hr")) or 0,
                     reverse=True)
    return {"input": {"slug": slug}, "as_of": _as_of_now(),
            "source": "polymarket-gamma",
            "event": {"id": data.get("id"), "slug": data.get("slug"),
                      "title": data.get("title"),
                      "volume_24h_usd": _prob(data.get("volume24hr")),
                      "volume_usd": _prob(data.get("volume")),
                      "liquidity_usd": _prob(data.get("liquidity")),
                      "end_date": data.get("endDate"),
                      "active": data.get("active"), "closed": data.get("closed"),
                      "market_count": len(markets),
                      "url": f"https://polymarket.com/event/{data.get('slug')}"},
            "markets_shown": min(len(markets), 20),
            "markets": [_market_odds_row(m) for m in markets[:20]]}


async def predict_market_odds(slug: str):
    """Live CLOB order-book odds per outcome for one Polymarket market."""
    m = await _gamma_market_by_slug(slug)
    if "error" in m:
        return {"input": {"slug": slug}, "as_of": _as_of_now(),
                "source": "polymarket-gamma+clob", **m}
    outcomes = _json_list_field(m.get("outcomes"))
    tokens = _json_list_field(m.get("clobTokenIds"))
    if not tokens:
        return {"input": {"slug": slug}, "as_of": _as_of_now(),
                "source": "polymarket-gamma+clob",
                "error": "market has no CLOB token ids (not order-book traded)"}
    books = await asyncio.gather(*[
        _get_json(f"{CLOB}/book", params={"token_id": t}) for t in tokens])
    rows = []
    for i, (t, book) in enumerate(zip(tokens, books)):
        row = {"outcome": outcomes[i] if i < len(outcomes) else None,
               "clob_token_id": t}
        if isinstance(book, dict) and "error" in book:
            row["error"] = book["error"]
        else:
            bids = sorted(book.get("bids") or [],
                          key=lambda x: float(x.get("price") or 0), reverse=True)
            asks = sorted(book.get("asks") or [],
                          key=lambda x: float(x.get("price") or 0))
            best_bid = _prob(bids[0].get("price")) if bids else None
            best_ask = _prob(asks[0].get("price")) if asks else None
            row.update({
                "best_bid": best_bid, "best_ask": best_ask,
                "midpoint": (round((best_bid + best_ask) / 2, 6)
                             if best_bid is not None and best_ask is not None else None),
                "spread": (round(best_ask - best_bid, 6)
                           if best_bid is not None and best_ask is not None else None),
                "bid_depth_top5_usd": round(sum(float(x.get("price") or 0) * float(x.get("size") or 0) for x in bids[:5]), 2),
                "ask_depth_top5_usd": round(sum(float(x.get("price") or 0) * float(x.get("size") or 0) for x in asks[:5]), 2),
                "book_timestamp_ms": book.get("timestamp"),
            })
        rows.append(row)
    return {"input": {"slug": slug}, "as_of": _as_of_now(),
            "source": "polymarket-gamma+clob",
            "market": _market_odds_row(m), "outcomes": rows}


async def predict_market_history(slug: str):
    """Hourly odds history (24h) for a Polymarket market's first outcome."""
    m = await _gamma_market_by_slug(slug)
    if "error" in m:
        return {"input": {"slug": slug}, "as_of": _as_of_now(),
                "source": "polymarket-data-api", **m}
    outcomes = _json_list_field(m.get("outcomes"))
    tokens = _json_list_field(m.get("clobTokenIds"))
    if not tokens:
        return {"input": {"slug": slug}, "as_of": _as_of_now(),
                "source": "polymarket-data-api",
                "error": "market has no CLOB token ids (no price history)"}
    data = await _get_json(f"{POLY_DATA}/v2/prices-history", params={
        "tokenId": tokens[0], "interval": "1d", "bucketSeconds": 3600})
    if isinstance(data, dict) and "error" in data:
        return {"input": {"slug": slug}, "as_of": _as_of_now(),
                "source": "polymarket-data-api", **data}
    points = (data or {}).get("data") or []
    prices = [pt.get("price") for pt in points if isinstance(pt.get("price"), (int, float))]
    return {"input": {"slug": slug, "interval": "1d", "bucket_seconds": 3600},
            "as_of": _as_of_now(), "source": "polymarket-data-api",
            "market": {"slug": m.get("slug"), "question": m.get("question"),
                       "outcome": outcomes[0] if outcomes else None},
            "points": len(points),
            "first_price": prices[0] if prices else None,
            "last_price": prices[-1] if prices else None,
            "change_24h": (round(prices[-1] - prices[0], 6) if len(prices) >= 2 else None),
            "history": [{"timestamp": pt.get("timestamp"), "price": pt.get("price")}
                        for pt in points]}


_HL_CACHE = {}
_HL_TTL = 15.0


async def _hyperliquid(payload):
    """POST Hyperliquid /info with a 15s cache; returns (data, fetched_at_epoch)."""
    key = json.dumps(payload, sort_keys=True)
    now = time.time()
    hit = _HL_CACHE.get(key)
    if hit and now - hit[0] < _HL_TTL:
        return hit[1], hit[0]
    data = await _post_json(HYPERLIQUID, payload)
    fetched_at = time.time()
    if isinstance(data, dict) and "error" in data:
        if data.get("error") == "":
            data = {"error": "upstream timeout fetching Hyperliquid info",
                    "url": HYPERLIQUID}
        return data, fetched_at
    _HL_CACHE[key] = (fetched_at, data)
    return data, fetched_at


def _hl_as_of(fetched_at):
    return datetime.fromtimestamp(fetched_at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _hl_perps():
    """(rows, fetched_at) for all Hyperliquid perps, or (error_dict, fetched_at)."""
    data, fetched_at = await _hyperliquid({"type": "metaAndAssetCtxs"})
    if isinstance(data, dict) and "error" in data:
        return data, fetched_at
    try:
        universe, ctxs = data[0]["universe"], data[1]
    except Exception:
        return {"error": "unexpected Hyperliquid metaAndAssetCtxs shape",
                "url": HYPERLIQUID}, fetched_at
    rows = []
    for meta, ctx in zip(universe, ctxs):
        if meta.get("isDelisted"):
            continue
        mark = _prob(ctx.get("markPx"))
        oi = _prob(ctx.get("openInterest"))
        funding = _rate(ctx.get("funding"))
        prev = _prob(ctx.get("prevDayPx"))
        rows.append({
            "coin": meta.get("name"), "max_leverage": meta.get("maxLeverage"),
            "mark_price_usd": mark, "oracle_price_usd": _prob(ctx.get("oraclePx")),
            "mid_price_usd": _prob(ctx.get("midPx")),
            "funding_rate_hourly": funding,
            "funding_rate_annualized_pct": (round(funding * 24 * 365 * 100, 4)
                                            if funding is not None else None),
            "open_interest_coin": oi,
            "open_interest_usd": (round(oi * mark, 2)
                                  if oi is not None and mark is not None else None),
            "volume_24h_usd": _prob(ctx.get("dayNtlVlm")),
            "premium": _rate(ctx.get("premium")),
            "change_24h_pct": (round((mark / prev - 1) * 100, 4)
                               if mark is not None and prev else None),
        })
    return rows, fetched_at


def _hl_envelope(input_echo, fetched_at, extra):
    return {"input": input_echo, "as_of": _hl_as_of(fetched_at),
            "cache_age_seconds": round(time.time() - fetched_at, 1),
            "source": "hyperliquid-info", **extra}


async def perps_majors():
    """Hyperliquid majors snapshot: BTC, ETH, SOL, HYPE, XRP, DOGE."""
    rows, fetched_at = await _hl_perps()
    if isinstance(rows, dict):
        return _hl_envelope({}, fetched_at, rows)
    majors = ["BTC", "ETH", "SOL", "HYPE", "XRP", "DOGE"]
    by_coin = {r["coin"]: r for r in rows}
    return _hl_envelope({"coins": majors}, fetched_at,
                        {"count": len([c for c in majors if c in by_coin]),
                         "perps": [by_coin[c] for c in majors if c in by_coin]})


async def perps_coin(coin: str):
    """One Hyperliquid perp: mark/oracle/mid, funding, open interest."""
    rows, fetched_at = await _hl_perps()
    if isinstance(rows, dict):
        return _hl_envelope({"coin": coin}, fetched_at, rows)
    for r in rows:
        if str(r["coin"]).upper() == coin.strip().upper():
            return _hl_envelope({"coin": coin}, fetched_at, {"perp": r})
    return _hl_envelope({"coin": coin}, fetched_at,
                        {"error": f"no Hyperliquid perp named {coin!r} "
                                  f"({len(rows)} perps listed; try BTC, ETH, SOL)"})


async def perps_funding_top():
    """Highest and lowest Hyperliquid funding rates right now."""
    rows, fetched_at = await _hl_perps()
    if isinstance(rows, dict):
        return _hl_envelope({}, fetched_at, rows)
    ranked = sorted([r for r in rows if r["funding_rate_hourly"] is not None],
                    key=lambda r: r["funding_rate_hourly"], reverse=True)
    return _hl_envelope({"ranked_by": "funding_rate_hourly"}, fetched_at,
                        {"perp_count": len(rows),
                         "highest": ranked[:10], "lowest": ranked[-10:][::-1]})


async def perps_open_interest_top():
    """Top Hyperliquid perps by open-interest notional (USD)."""
    rows, fetched_at = await _hl_perps()
    if isinstance(rows, dict):
        return _hl_envelope({}, fetched_at, rows)
    ranked = sorted([r for r in rows if r["open_interest_usd"] is not None],
                    key=lambda r: r["open_interest_usd"], reverse=True)
    total = round(sum(r["open_interest_usd"] for r in ranked), 2)
    return _hl_envelope({"ranked_by": "open_interest_usd"}, fetched_at,
                        {"perp_count": len(rows),
                         "total_open_interest_usd": total,
                         "top": ranked[:15]})


async def perps_funding_predicted(coin: str):
    """Predicted next funding for one coin: Hyperliquid vs Binance vs Bybit."""
    data, fetched_at = await _hyperliquid({"type": "predictedFundings"})
    if isinstance(data, dict) and "error" in data:
        return _hl_envelope({"coin": coin}, fetched_at, data)
    for entry in (data if isinstance(data, list) else []):
        if isinstance(entry, list) and len(entry) == 2 and \
                str(entry[0]).upper() == coin.strip().upper():
            venues = []
            for venue, info in (entry[1] or []):
                if not isinstance(info, dict):
                    continue
                rate = _rate(info.get("fundingRate"))
                hours = info.get("fundingIntervalHours")
                venues.append({
                    "venue": venue, "funding_rate": rate,
                    "funding_interval_hours": hours,
                    "funding_rate_annualized_pct": (
                        round(rate * (24 / hours) * 365 * 100, 4)
                        if rate is not None and hours else None),
                    "next_funding_time_ms": info.get("nextFundingTime"),
                })
            return _hl_envelope({"coin": coin}, fetched_at,
                                {"coin": entry[0], "venues": venues})
    return _hl_envelope({"coin": coin}, fetched_at,
                        {"error": f"no predicted funding for {coin!r} on Hyperliquid"})


# ---------- v5 TOKENS (6) ----------

async def token_history(address: str, days: int):
    """Price history for one Base token (1-365 days, CoinGecko)."""
    if days < 1 or days > 365:
        return {"error": "days must be 1-365", "days": days}
    try:
        addr = _checksum(address)
    except Exception:
        return {"error": "invalid address", "address": address}
    data = await _get_json(
        f"{COINGECKO}/coins/base/contract/{addr}/market_chart",
        params={"vs_currency": "usd", "days": days})
    if isinstance(data, dict) and "error" in data:
        return data
    prices = (data or {}).get("prices") or []
    return {"token": addr, "days": days, "points": len(prices),
            "prices": [{"timestamp": p[0], "price_usd": p[1]} for p in prices],
            "first_price_usd": prices[0][1] if prices else None,
            "last_price_usd": prices[-1][1] if prices else None}


TOKEN_SAFETY_CHECKER_VERSION = "1.0"
TOKEN_AUDIT_CHECKS = [
    "is_honeypot", "is_mintable", "is_proxy", "is_open_source",
    "is_in_dex", "is_anti_whale", "buy_tax", "sell_tax",
    "cannot_buy", "cannot_sell_all", "hidden_owner",
    "trading_cooldown", "personal_slippage_modifiable",
]


def _token_safety_stamp():
    """Freshness stamp for token safety responses: the Base block
    height read live at the moment the check ran, the checker
    version, and the UTC time of the check — so a buyer can verify
    freshness from the response alone."""
    try:
        block_height = w3.eth.block_number
    except Exception:
        block_height = None
    return {
        "chain": "base",
        "block_height": block_height,
        "checker_version": TOKEN_SAFETY_CHECKER_VERSION,
        "as_of": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


async def token_audit(address: str):
    """Security audit flags for one Base token (GoPlus)."""
    stamp = _token_safety_stamp()
    try:
        addr = _checksum(address)
    except Exception:
        return {"error": "invalid address", "address": address,
                "checks_performed": TOKEN_AUDIT_CHECKS,
                "freshness": stamp}
    entry = await _goplus_token(addr)
    if isinstance(entry, dict) and "error" in entry:
        out = dict(entry)
        out["checks_performed"] = TOKEN_AUDIT_CHECKS
        out["freshness"] = stamp
        return out
    return {"token": addr,
            "is_honeypot": entry.get("is_honeypot"),
            "is_mintable": entry.get("is_mintable"),
            "is_proxy": entry.get("is_proxy"),
            "is_open_source": entry.get("is_open_source"),
            "is_in_dex": entry.get("is_in_dex"),
            "is_anti_whale": entry.get("is_anti_whale"),
            "buy_tax": entry.get("buy_tax"), "sell_tax": entry.get("sell_tax"),
            "cannot_buy": entry.get("cannot_buy"),
            "cannot_sell_all": entry.get("cannot_sell_all"),
            "hidden_owner": entry.get("hidden_owner"),
            "owner_address": entry.get("owner_address"),
            "creator_address": entry.get("creator_address"),
            "holder_count": entry.get("holder_count"),
            "trading_cooldown": entry.get("trading_cooldown"),
            "personal_slippage_modifiable": entry.get("personal_slippage_modifiable"),
            "freshness": stamp}


async def token_holders(address: str):
    """Holder count + top 10 holders for one Base token (GoPlus)."""
    try:
        addr = _checksum(address)
    except Exception:
        return {"error": "invalid address", "address": address}
    entry = await _goplus_token(addr)
    if isinstance(entry, dict) and "error" in entry:
        return entry
    holders = entry.get("holders") or []
    return {"token": addr, "holder_count": entry.get("holder_count"),
            "top_holders": holders[:10]}


async def token_top_holder(address: str):
    """Largest holder of one Base token (GoPlus)."""
    try:
        addr = _checksum(address)
    except Exception:
        return {"error": "invalid address", "address": address}
    entry = await _goplus_token(addr)
    if isinstance(entry, dict) and "error" in entry:
        return entry
    holders = entry.get("holders") or []
    if not holders:
        return {"token": addr, "holder_count": entry.get("holder_count"),
                "top_holder": None}
    return {"token": addr, "holder_count": entry.get("holder_count"),
            "top_holder": holders[0]}


async def token_age(address: str):
    """Age of a token's oldest DEX pair (first listing date)."""
    try:
        addr = _checksum(address)
    except Exception:
        return {"error": "invalid address", "address": address}
    pairs = await _dex_pairs_for_token(addr)
    if isinstance(pairs, dict):
        return pairs
    if not pairs:
        return {"error": f"no pairs for token: {addr}"}
    created = [p.get("pairCreatedAt") for p in pairs if p.get("pairCreatedAt")]
    if not created:
        return {"error": "no pair creation date available", "token": addr}
    first = min(created)
    age_days = (time.time() * 1000 - first) / 86400000
    return {"token": addr, "first_pair_created_at_ms": first,
            "first_pair_created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(first / 1000)),
            "age_days": round(age_days, 1), "pair_count": len(pairs)}


async def token_liquidity_usd(address: str):
    """Total DEX liquidity (USD) across all pairs for one token."""
    try:
        addr = _checksum(address)
    except Exception:
        return {"error": "invalid address", "address": address}
    pairs = await _dex_pairs_for_token(addr)
    if isinstance(pairs, dict):
        return pairs
    total = sum((p.get("liquidity") or {}).get("usd") or 0 for p in pairs)
    return {"token": addr, "pair_count": len(pairs),
            "total_liquidity_usd": round(total, 2)}


# ---------- v5 CHAIN (5) ----------

async def chain_blocks(count: int):
    """Summaries of the last N blocks (1-10)."""
    if count < 1 or count > 10:
        return {"error": "count must be 1-10", "count": count}
    latest = w3.eth.block_number
    out = []
    for n in range(latest, latest - count, -1):
        b = w3.eth.get_block(n)
        out.append({"number": b["number"],
                    "timestamp": b["timestamp"],
                    "tx_count": len(b["transactions"]),
                    "gas_used": b["gasUsed"], "gas_limit": b["gasLimit"],
                    "base_fee_gwei": round(b["baseFeePerGas"] / 1e9, 4)})
    return {"network": "base", "blocks": out}


async def chain_pending_count():
    """Pending-block transaction count (live mempool snapshot)."""
    blk = w3.eth.get_block("pending")
    return {"network": "base", "pending_block_number": blk["number"],
            "pending_tx_count": len(blk["transactions"])}


async def chain_tx_status(tx_hash: str):
    """Transaction receipt: status + confirmations."""
    try:
        receipt = w3.eth.get_transaction_receipt(tx_hash)
    except Exception:
        return {"tx_hash": tx_hash, "status": "pending",
                "confirmations": 0, "note": "not yet mined or unknown hash"}
    current = w3.eth.block_number
    return {"tx_hash": tx_hash, "status": "success" if receipt["status"] == 1 else "failed",
            "block_number": receipt["blockNumber"],
            "confirmations": current - receipt["blockNumber"],
            "gas_used": receipt["gasUsed"],
            "contract_address": receipt.get("contractAddress")}


async def chain_tx_cost(tx_hash: str):
    """Transaction cost in ETH and USD."""
    try:
        tx = w3.eth.get_transaction(tx_hash)
        receipt = w3.eth.get_transaction_receipt(tx_hash)
    except Exception:
        return {"tx_hash": tx_hash, "error": "transaction not found or not yet mined"}
    # NB: explicit None checks, not `or` — deposit (type 126) txs have
    # gasPrice 0, which is falsy but a real value (cost 0).
    gas_price = receipt.get("effectiveGasPrice")
    if gas_price is None:
        gas_price = tx.get("gasPrice")
    if gas_price is None:
        gas_price = tx.get("maxFeePerGas")
    if gas_price is None:
        gas_price = 0
    cost_eth = receipt["gasUsed"] * gas_price / 1e18
    eth = await _coin_price("ethereum")
    usd = None
    if isinstance(eth, dict) and not eth.get("error") and eth.get("usd"):
        usd = round(cost_eth * eth["usd"], 4)
    return {"tx_hash": tx_hash, "gas_used": receipt["gasUsed"],
            "gas_price_gwei": gas_price / 1e9, "cost_eth": cost_eth,
            "eth_usd": (eth or {}).get("usd"), "cost_usd": usd}


async def chain_block_tx_count(number: int):
    """Transaction count + gas for one block number."""
    try:
        b = w3.eth.get_block(number)
    except Exception as e:
        return {"error": _safe_err(e), "block": number}
    return {"network": "base", "block": b["number"],
            "timestamp": b["timestamp"], "tx_count": len(b["transactions"]),
            "gas_used": b["gasUsed"], "gas_limit": b["gasLimit"],
            "base_fee_gwei": round(b["baseFeePerGas"] / 1e9, 4)}


# ---------- v5 UTILS (5) ----------

async def utils_coin_history(coin: str, days: int):
    """Price history for one CoinGecko coin (1-365 days)."""
    if days < 1 or days > 365:
        return {"error": "days must be 1-365", "days": days}
    data = await _get_json(f"{COINGECKO}/coins/{coin}/market_chart",
                           params={"vs_currency": "usd", "days": days})
    if isinstance(data, dict) and "error" in data:
        return data
    prices = (data or {}).get("prices") or []
    return {"coin": coin, "days": days, "points": len(prices),
            "prices": [{"timestamp": p[0], "price_usd": p[1]} for p in prices],
            "first_price_usd": prices[0][1] if prices else None,
            "last_price_usd": prices[-1][1] if prices else None}


async def utils_convert_usdc_eth(amount: float):
    """Convert a USDC amount to ETH at the current price."""
    eth = await _coin_price("ethereum")
    if isinstance(eth, dict) and "error" in eth:
        return eth
    price = eth.get("usd")
    if not price:
        return {"error": "no ETH price available"}
    return {"usdc": amount, "eth_usd": price, "eth": round(amount / price, 6)}


async def utils_fear_greed_history():
    """Fear & Greed index, last 7 days."""
    data = await _get_json(f"{FNG}/fng/", params={"limit": 7})
    if isinstance(data, dict) and "error" in data:
        return data
    rows = (data or {}).get("data") or []
    return {"count": len(rows), "history": [
        {"value": r.get("value"), "classification": r.get("value_classification"),
         "timestamp": r.get("timestamp")} for r in rows]}


async def utils_coin_ath(coin: str):
    """All-time high/low for one CoinGecko coin (USD)."""
    data = await _get_json(f"{COINGECKO}/coins/{coin}",
                           params={"localization": "false", "tickers": "false",
                                   "market_data": "true", "community_data": "false",
                                   "developer_data": "false", "sparkline": "false"})
    if isinstance(data, dict) and "error" in data:
        return data
    md = (data or {}).get("market_data") or {}
    guard = _stablecoin_cg_guard_error(
        coin, (md.get("current_price") or {}).get("usd"))
    if guard:
        return guard
    return {"coin": coin, "name": data.get("name"), "symbol": data.get("symbol"),
            "current_price_usd": (md.get("current_price") or {}).get("usd"),
            "ath_usd": (md.get("ath") or {}).get("usd"),
            "ath_date": (md.get("ath_date") or {}).get("usd"),
            "ath_change_pct": (md.get("ath_change_percentage") or {}).get("usd"),
            "atl_usd": (md.get("atl") or {}).get("usd"),
            "atl_date": (md.get("atl_date") or {}).get("usd"),
            "market_cap_usd": md.get("market_cap", {}).get("usd")}


async def utils_convert_gwei_eth(amount: float):
    """Convert gwei to ETH."""
    return {"gwei": amount, "eth": amount / 1e9}


# ---------- v5 ENS (2) ----------

async def ens_records(name: str):
    """ENS text records / socials for one name (ensdata.net)."""
    data = await _ens_lookup(name)
    if isinstance(data, dict) and "error" in data:
        return data
    return {"name": name, "address": data.get("address"),
            "avatar": data.get("avatar"), "url": data.get("url"),
            "description": data.get("description"),
            "twitter": data.get("twitter"), "github": data.get("github"),
            "discord": data.get("discord"), "telegram": data.get("telegram"),
            "content_hash": data.get("contentHash"),
            "header": data.get("header"), "pgp": data.get("pgp")}


async def ens_content(name: str):
    """ENS content hash + avatar for one name (ensdata.net)."""
    data = await _ens_lookup(name)
    if isinstance(data, dict) and "error" in data:
        return data
    return {"name": name, "address": data.get("address"),
            "content_hash": data.get("contentHash"),
            "avatar": data.get("avatar")}

# ---------- v5 TOKENS (extra) ----------

async def token_fdv(address: str):
    """Fully diluted valuation + market cap for one Base token."""
    try:
        addr = _checksum(address)
    except Exception:
        return {"error": "invalid address", "address": address}
    pairs = await _dex_pairs_for_token(addr)
    if isinstance(pairs, dict):
        return pairs
    best = _best_pair(pairs)
    if not best:
        return {"error": "no pairs for token", "token": addr}
    return {"token": addr, "pair": best.get("pairAddress"), "dex": best.get("dexId"),
            "chain": best.get("chainId"), "price_usd": best.get("priceUsd"),
            "fdv": best.get("fdv"), "market_cap": best.get("marketCap"),
            "liquidity_usd": (best.get("liquidity") or {}).get("usd"),
            "network": "base"}


# ---------- v5 UTILS (extra) ----------

async def utils_coin_change(coin: str):
    """Price change (24h/7d/30d/1y) for one CoinGecko coin."""
    data = await _get_json(f"{COINGECKO}/coins/{coin}",
                           params={"localization": "false", "tickers": "false",
                                   "market_data": "true", "community_data": "false",
                                   "developer_data": "false", "sparkline": "false"})
    if isinstance(data, dict) and "error" in data:
        return data
    md = (data or {}).get("market_data") or {}
    guard = _stablecoin_cg_guard_error(
        coin, (md.get("current_price") or {}).get("usd"))
    if guard:
        return guard
    return {"coin": coin, "name": data.get("name"), "symbol": data.get("symbol"),
            "current_price_usd": (md.get("current_price") or {}).get("usd"),
            "change_24h_pct": md.get("price_change_percentage_24h"),
            "change_7d_pct": md.get("price_change_percentage_7d"),
            "change_30d_pct": md.get("price_change_percentage_30d"),
            "change_1y_pct": md.get("price_change_percentage_1y"),
            "market_cap_usd": (md.get("market_cap") or {}).get("usd")}

# ---------- v5 REGISTRATION ----------
# Applied here (rather than as decorators above) so the handler
# definitions stay readable; calling endpoint(...)(fn) is identical
# to decorating fn with @endpoint(...).
# Price mix: $0.01 x97, $0.02 x3 = 100 new.

# Lending (14)
endpoint("/lending/aave/markets", "$0.02", "All Aave V3 markets on Base with on-chain supply/borrow APY. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.02 USDC per call.", "lending", ["lending", "aave", "markets"], "lending-aave-markets")(lending_aave_markets)
endpoint("/lending/aave/market/{asset}", "$0.01", "Aave V3 market for one asset: on-chain rates + aToken/debt tokens. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.", "lending", ["lending", "aave", "market"], "lending-aave-market")(lending_aave_market_asset)
endpoint("/lending/aave/user/{wallet}", "$0.01", "Aave V3 account data for one wallet: collateral, debt, health factor. Use when checking service or network health before relying on time-sensitive reads. $0.01 USDC per call.", "lending", ["lending", "aave", "account"], "lending-aave-user")(lending_aave_user)
endpoint("/lending/aave/tvl", "$0.01", "Aave V3 TVL on Base. Use when checking a lending protocol’s locked value before comparing it with peers. $0.01 USDC per call.", "lending", ["lending", "aave", "tvl"], "lending-aave-tvl")(lending_aave_tvl)
endpoint("/lending/compound/markets", "$0.01", "Compound V3 yield pools on Base, top 10 by TVL. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.", "lending", ["lending", "compound", "markets"], "lending-compound-markets")(lending_compound_markets)
endpoint("/lending/compound/usdc", "$0.01", "Compound V3 Comet USDC market on Base: utilization, totals, APY. Use when reviewing lending markets or positions before selecting an asset or protocol for a detailed review. $0.01 USDC per call.", "lending", ["lending", "compound", "usdc"], "lending-compound-usdc")(lending_compound_usdc)
endpoint("/lending/compound/user/{wallet}", "$0.01", "Compound V3 Comet USDC position for one wallet: supplied/borrowed. Use when checking a wallet’s collateral, debt, and health factor before changing or reporting a lending position. $0.01 USDC per call.", "lending", ["lending", "compound", "account"], "lending-compound-user")(lending_compound_user)
endpoint("/lending/morpho/pools", "$0.01", "Morpho Blue yield pools on Base, top 10 by TVL. Use when screening Morpho Blue yield pools on Base by TVL before selecting one for a detailed lending review. $0.01 USDC per call.", "lending", ["lending", "morpho", "pools"], "lending-morpho-pools")(lending_morpho_pools)
endpoint("/lending/morpho/stable", "$0.01", "Highest-APY Morpho Blue stablecoin pools on Base. Use when screening stablecoin lending pools before selecting one for a detailed review. $0.01 USDC per call.", "lending", ["lending", "morpho", "stablecoin"], "lending-morpho-stable")(lending_morpho_stable)
endpoint("/lending/rates/{asset}", "$0.01", "Lending rates for one asset: Aave on-chain + yield pools. Use when comparing current supply or borrow rates before choosing a lending market. $0.01 USDC per call.", "lending", ["lending", "rates", "aave"], "lending-rates")(lending_rates)
endpoint("/lending/top-apy", "$0.01", "Top 10 lending APY pools on Base. Use when reviewing lending markets or positions before selecting an asset or protocol for a detailed review. $0.01 USDC per call.", "lending", ["lending", "apy", "top"], "lending-top-apy")(lending_top_apy)
endpoint("/lending/stablecoin-rates", "$0.01", "Aave V3 supply/borrow APY for USDC, DAI and USDbC on Base. Use when comparing current supply or borrow rates before choosing a lending market. $0.01 USDC per call.", "lending", ["lending", "stablecoin", "rates"], "lending-stablecoin-rates")(lending_stablecoin_rates)
endpoint("/lending/usdc-rate", "$0.01", "Aave V3 USDC market rates on Base. Use when comparing current supply or borrow rates before choosing a lending market. $0.01 USDC per call.", "lending", ["lending", "aave", "usdc"], "lending-usdc-rate")(lending_usdc_rate)
endpoint("/lending/weth-rate", "$0.01", "Aave V3 WETH market rates on Base. Use when comparing current supply or borrow rates before choosing a lending market. $0.01 USDC per call.", "lending", ["lending", "aave", "weth"], "lending-weth-rate")(lending_weth_rate)

# Stablecoins (6)
endpoint("/stablecoins/top", "$0.01", "Top 10 stablecoins by circulating supply. Use when monitoring a stablecoin’s supply, price, peg mechanism, or chain distribution. $0.01 USDC per call.", "stablecoins", ["stablecoins", "top", "supply"], "stablecoins-top")(stablecoins_top)
endpoint("/stablecoins/{asset}", "$0.01", "One stablecoin by id, symbol, or gecko_id, with per-chain supply. Use when monitoring a stablecoin’s supply, price, peg mechanism, or chain distribution. $0.01 USDC per call.", "stablecoins", ["stablecoins", "asset"], "stablecoins-asset")(stablecoins_asset)
endpoint("/stablecoins/chains", "$0.01", "Stablecoin supply by chain, top 15. Use when comparing stablecoin supply across chains or within one chain. $0.01 USDC per call.", "stablecoins", ["stablecoins", "chains"], "stablecoins-chains")(stablecoins_chains)
endpoint("/stablecoins/pegs", "$0.01", "Stablecoins furthest from their $1 peg right now. Use when finding stablecoins trading away from their peg before investigating one in detail. $0.01 USDC per call.", "stablecoins", ["stablecoins", "peg", "depeg"], "stablecoins-pegs")(stablecoins_pegs)
endpoint("/stablecoins/chain/{chain}", "$0.01", "Top 15 stablecoins by circulating supply on one chain. Use when comparing stablecoin supply across chains or within one chain. $0.01 USDC per call.", "stablecoins", ["stablecoins", "chain"], "stablecoins-chain")(stablecoins_chain)
endpoint("/stablecoins/total", "$0.01", "Total circulating supply of all stablecoins. Use when checking the combined circulating supply of tracked stablecoins. $0.01 USDC per call.", "stablecoins", ["stablecoins", "total"], "stablecoins-total")(stablecoins_total)

# Oracles (6)
endpoint("/oracles/feeds", "$0.01", "Chainlink price feeds on Base: ETH/USD, BTC/USD, USDC/USD. Use when discovering which oracle feeds are available before requesting a specific feed. $0.01 USDC per call.", "oracles", ["oracles", "chainlink", "feeds"], "oracles-feeds")(oracles_feeds)
endpoint("/oracles/price/{symbol}", "$0.01", "Chainlink price for one symbol (eth, btc, usdc). Use when an oracle or reference price is needed for valuation, comparison, or a protocol check. $0.01 USDC per call.", "oracles", ["oracles", "chainlink", "price"], "oracles-price")(oracles_price)
endpoint("/oracles/eth", "$0.01", "Chainlink ETH/USD on Base. Use when an oracle or reference price is needed for valuation, comparison, or a protocol check. $0.01 USDC per call.", "oracles", ["oracles", "chainlink", "eth"], "oracles-eth")(oracles_eth)
endpoint("/oracles/btc", "$0.01", "Chainlink BTC/USD on Base. Use when an oracle or reference price is needed for valuation, comparison, or a protocol check. $0.01 USDC per call.", "oracles", ["oracles", "chainlink", "btc"], "oracles-btc")(oracles_btc)
endpoint("/oracles/usdc", "$0.01", "Chainlink USDC/USD on Base. Use when an oracle or reference price is needed for valuation, comparison, or a protocol check. $0.01 USDC per call.", "oracles", ["oracles", "chainlink", "usdc"], "oracles-usdc")(oracles_usdc)
endpoint("/oracles/vs-coingecko", "$0.01", "Chainlink ETH/USD vs CoinGecko ETH price (oracle deviation check). Use when checking whether independent price sources agree before using a price in a report or calculation. $0.01 USDC per call.", "oracles", ["oracles", "chainlink", "coingecko"], "oracles-vs-coingecko")(oracles_vs_coingecko)

# Governance (5)
endpoint("/gov/proposals", "$0.01", "Latest 10 Snapshot proposals across all DAOs. Use when screening current governance proposals before selecting one for a detailed review. $0.01 USDC per call.", "governance", ["governance", "snapshot", "proposals"], "gov-proposals")(gov_proposals)
endpoint("/gov/space/{space}/proposals", "$0.01", "Latest 10 Snapshot proposals for one space. Use when inspecting one governance proposal’s status and voting summary before summarising its outcome. $0.01 USDC per call.", "governance", ["governance", "snapshot", "space"], "gov-space-proposals")(gov_space_proposals)
endpoint("/gov/proposal/{proposal_id}", "$0.01", "One Snapshot proposal by id, with scores. Use when inspecting one governance proposal’s status and voting summary before summarising its outcome. $0.01 USDC per call.", "governance", ["governance", "snapshot", "proposal"], "gov-proposal")(gov_proposal)
endpoint("/gov/proposal/{proposal_id}/votes", "$0.01", "Top 20 votes on one Snapshot proposal, by voting power. Use when reviewing who voted and how voting power was distributed on a governance item. $0.01 USDC per call.", "governance", ["governance", "snapshot", "votes"], "gov-votes")(gov_votes)
endpoint("/gov/space/{space}", "$0.01", "One Snapshot space: name, about, proposal/follower counts. Use when checking a DAO space’s profile and activity before reviewing its proposals. $0.01 USDC per call.", "governance", ["governance", "snapshot", "space"], "gov-space")(gov_space)

# Gas (5)
endpoint("/chain/gas/base-fee", "$0.01", "Current base fee + predicted next-block base fee. Use when checking the current base fee before setting a transaction fee. $0.01 USDC per call.", "gas", ["gas", "base-fee", "eip1559"], "chain-gas-base-fee")(chain_gas_base_fee)
endpoint("/chain/gas/fee-history/{blocks}", "$0.01", "Fee history for the last N blocks (1-20). Use when checking whether current fees are typical by comparing them with recent blocks. $0.01 USDC per call.", "gas", ["gas", "fee-history"], "chain-gas-fee-history")(chain_gas_fee_history)
endpoint("/chain/gas/transfer-cost", "$0.01", "Cost of a plain 21,000-gas ETH transfer on Base. Use when calculating the network cost of a specified gas amount at current prices before preparing a transaction. $0.01 USDC per call.", "gas", ["gas", "transfer", "cost"], "chain-gas-transfer-cost")(chain_gas_transfer_cost)
endpoint("/chain/gas/transfer-cost-usd", "$0.01", "Cost of a plain ETH transfer on Base in USD. Use when calculating the network cost of a specified gas amount at current prices before preparing a transaction. $0.01 USDC per call.", "gas", ["gas", "transfer", "usd"], "chain-gas-transfer-cost-usd")(chain_gas_transfer_cost_usd)
endpoint("/chain/gas/max-fee", "$0.01", "Current base fee + max priority fee. Use when choosing a priority or maximum fee for a transaction at current network conditions. $0.01 USDC per call.", "gas", ["gas", "max-fee", "priority"], "chain-gas-max-fee")(chain_gas_max_fee)

# NFTs (6)
endpoint("/nfts/{collection}/token/{token_id}/uri", "$0.01", "Raw tokenURI for one NFT token. Use when retrieving an NFT’s metadata location before displaying or cataloguing it. $0.01 USDC per call.", "nft", ["nft", "tokenuri"], "nft-token-uri")(nft_token_uri)
endpoint("/nfts/{collection}/token/{token_id}/image", "$0.01", "Image URL from one NFT token's metadata. Use when retrieving an NFT’s image for display or cataloguing. $0.01 USDC per call.", "nft", ["nft", "image", "metadata"], "nft-token-image")(nft_token_image)
endpoint("/nfts/{collection}/token/{token_id}/attributes", "$0.01", "Traits/attributes from one NFT token's metadata. Use when retrieving an NFT’s traits for display, filtering, or cataloguing. $0.01 USDC per call.", "nft", ["nft", "traits", "metadata"], "nft-token-attributes")(nft_token_attributes)
endpoint("/nfts1155/{collection}/balance/{wallet}/{token_id}", "$0.01", "ERC1155 balance of one wallet for one token id. Use when verifying how many NFTs from a collection a wallet holds. $0.01 USDC per call.", "nft", ["nft", "erc1155", "balance"], "nft1155-balance")(nft1155_balance)
endpoint("/nfts1155/{collection}/uri/{token_id}", "$0.01", "ERC1155 metadata URI for one token id. Use when retrieving an NFT’s metadata location before displaying or cataloguing it. $0.01 USDC per call.", "nft", ["nft", "erc1155", "uri"], "nft1155-uri")(nft1155_uri)
endpoint("/nfts1155/{collection}/supply/{token_id}", "$0.01", "ERC1155 total supply for one token id (if the contract tracks it). Use when checking supply as part of a token’s market or contract profile. $0.01 USDC per call.", "nft", ["nft", "erc1155", "supply"], "nft1155-supply")(nft1155_supply)

# DeFi (12)
endpoint("/defi/protocol/{slug}", "$0.01", "One protocol's TVL detail by slug. Use when inspecting one DeFi protocol’s value, chains, or methodology before comparing it with peers. $0.01 USDC per call.", "defi", ["defi", "protocol", "tvl"], "defi-protocol")(defi_protocol)
endpoint("/defi/chains", "$0.01", "TVL by chain, top 20. Use when comparing DeFi value across chains before selecting one for a detailed review. $0.01 USDC per call.", "defi", ["defi", "chains", "tvl"], "defi-chains")(defi_chains)
endpoint("/defi/chains/{chain}", "$0.01", "TVL for one chain. Use when comparing DeFi value across chains before selecting one for a detailed review. $0.01 USDC per call.", "defi", ["defi", "chain", "tvl"], "defi-chain")(defi_chain)
endpoint("/defi/chains/{chain}/history", "$0.01", "TVL history for one chain: first, latest, 30-day change. Use when reviewing how TVL history for one chain changed over time rather than relying on a current snapshot. $0.01 USDC per call.", "defi", ["defi", "chain", "history"], "defi-chain-history")(defi_chain_history)
endpoint("/defi/fees/overview", "$0.01", "Top 10 protocols by 24h fees (all chains). Use when comparing protocols by fees or revenue rather than by locked value. $0.01 USDC per call.", "defi", ["defi", "fees", "overview"], "defi-fees-overview")(defi_fees_overview)
endpoint("/defi/yields/chart/{pool}", "$0.01", "TVL/APY history for one yield pool (last 30 points). Use when reviewing how TVL/APY history for one yield pool (last 30 points) changed over time rather than relying on a current snapshot. $0.01 USDC per call.", "defi", ["defi", "yields", "chart"], "defi-yields-chart")(defi_yields_chart)
endpoint("/defi/yields/il/{pool}", "$0.01", "Impermanent-loss risk + APY for one yield pool. Use when checking a pool’s impermanent-loss risk alongside its APY before a deeper review. $0.01 USDC per call.", "defi", ["defi", "yields", "il"], "defi-yields-il")(defi_yields_il)
endpoint("/defi/yields/project/{project}", "$0.01", "Top 10 yield pools for one project, by APY. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review. $0.01 USDC per call.", "defi", ["defi", "yields", "project"], "defi-yields-project")(defi_yields_project)
endpoint("/defi/yields/token/{symbol}", "$0.01", "Top 10 yield pools for one token symbol, by APY. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review. $0.01 USDC per call.", "defi", ["defi", "yields", "token"], "defi-yields-token")(defi_yields_token)
endpoint("/defi/yields/stable/{chain}", "$0.01", "Top 10 stablecoin yield pools on one chain, by APY. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review. $0.01 USDC per call.", "defi", ["defi", "yields", "stablecoin"], "defi-yields-stable-chain")(defi_yields_stable)
endpoint("/defi/dex/volume/7d", "$0.01", "Total DEX volume, last 7 days (all chains). Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.", "defi", ["defi", "dex", "volume"], "defi-dex-volume-7d")(defi_dex_volume_7d)
endpoint("/defi/dex/volume/base/7d", "$0.01", "Total DEX volume on Base, last 7 days. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.", "defi", ["defi", "dex", "volume", "base"], "defi-dex-volume-base-7d")(defi_dex_volume_base_7d)

# DEX (8)
endpoint("/dex/top/volume/{n}", "$0.01", "Top N DEXs by 24h volume (1-25). Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.", "dex", ["dex", "top", "volume"], "dex-top-volume")(dex_top_volume)
endpoint("/dex/volume/{chain}", "$0.01", "Total DEX volume for one chain (24h + 7d). Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.", "dex", ["dex", "volume", "chain"], "dex-volume-chain")(dex_volume_chain)
endpoint("/dex/chains", "$0.02", "DEX volume by chain for the major chains. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.02 USDC per call.", "dex", ["dex", "chains", "volume"], "dex-chains")(dex_chains)
endpoint("/dex/top/fees", "$0.01", "Top 10 DEXs by 24h fees. Use when inspecting DEX pair or pool data before relying on a price, liquidity figure, or trading-activity view. $0.01 USDC per call.", "dex", ["dex", "top", "fees"], "dex-top-fees")(dex_top_fees)
endpoint("/dex/fees/{protocol}/chains", "$0.01", "Fee breakdown by chain for one protocol. Use when inspecting DEX pair or pool data before relying on a price, liquidity figure, or trading-activity view. $0.01 USDC per call.", "dex", ["dex", "fees", "chains"], "dex-fees-chains")(dex_fees_chains)
endpoint("/dex/pair/{chain}/{pair}/txns", "$0.01", "Transactions + volume for one DEX pair. Use when gauging buying and selling activity around an asset or pool over the stated windows. $0.01 USDC per call.", "dex", ["dex", "pair", "txns"], "dex-pair-txns")(dex_pair_txns)
endpoint("/dex/pairs/{token}", "$0.01", "Top 10 DEX pairs for one token, by liquidity. Use when checking how much liquidity supports an asset or pair before relying on its quoted price. $0.01 USDC per call.", "dex", ["dex", "pairs", "token"], "dex-pairs-token")(dex_pairs_token)
endpoint("/dex/pair/{token}/{chain}", "$0.01", "Best DEX pair for one token on one chain, by liquidity. Use when checking how much liquidity supports an asset or pair before relying on its quoted price. $0.01 USDC per call.", "dex", ["dex", "pair", "chain"], "dex-pair-chain")(dex_pair_chain)

# Wallets (7)
endpoint("/wallets/{address}/approvals", "$0.01", "Token allowances a wallet granted to Permit2, routers, Aave. Use when reviewing the token permissions a wallet has granted before assessing its approval exposure. $0.01 USDC per call.", "wallet", ["wallet", "approvals", "allowance"], "wallet-approvals")(wallet_approvals)
endpoint("/wallets/{address}/approvals/{token}", "$0.01", "Allowances one wallet granted for one token. Use when reviewing the token permissions a wallet has granted before assessing its approval exposure. $0.01 USDC per call.", "wallet", ["wallet", "approvals", "token"], "wallet-approvals-token")(wallet_approvals_token)
endpoint("/wallets/{address}/token/{token}/value", "$0.01", "One wallet's balance of one token + USD value. Use when verifying the amount held by a wallet before preparing a balance-dependent report or workflow. $0.01 USDC per call.", "wallet", ["wallet", "token", "value"], "wallet-token-value")(wallet_token_value)
endpoint("/wallets/{address}/cbeth-balance", "$0.01", "Wallet cbETH balance. Use when verifying a wallet’s CBETH balance before preparing a balance-dependent report or workflow. $0.01 USDC per call.", "wallet", ["wallet", "cbeth", "balance"], "wallet-cbeth-balance")(wallet_cbeth_balance)
endpoint("/wallets/{address}/dai-balance", "$0.01", "Wallet DAI balance. Use when verifying a wallet’s DAI balance before preparing a balance-dependent report or workflow. $0.01 USDC per call.", "wallet", ["wallet", "dai", "balance"], "wallet-dai-balance")(wallet_dai_balance)
endpoint("/wallets/{address}/usdbc-balance", "$0.01", "Wallet USDbC balance. Use when verifying a wallet’s USDBC balance before preparing a balance-dependent report or workflow. $0.01 USDC per call.", "wallet", ["wallet", "usdbc", "balance"], "wallet-usdbc-balance")(wallet_usdbc_balance)
endpoint("/wallets/{address}/higher-balance", "$0.01", "Wallet HIGHER balance. Use when verifying a wallet’s HIGHER balance before preparing a balance-dependent report or workflow. $0.01 USDC per call.", "wallet", ["wallet", "higher", "balance"], "wallet-higher-balance")(wallet_higher_balance)

# Memecoins (5)
endpoint("/memes/new-pairs", "$0.01", "Newest Base token profiles on Dexscreener. Use when screening newly listed memecoins or pools before selecting one for a detailed review. $0.01 USDC per call.", "memes", ["memes", "new", "pairs"], "memes-new-pairs")(memes_new_pairs)
endpoint("/memes/trending", "$0.02", "Top 15 Base pairs by 24h volume across the main Base tokens. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.02 USDC per call.", "memes", ["memes", "trending", "volume"], "memes-trending")(memes_trending)
endpoint("/memes/boosted", "$0.01", "Latest boosted Base tokens on Dexscreener. Use when inspecting a memecoin’s market profile before a deeper token review. $0.01 USDC per call.", "memes", ["memes", "boosted"], "memes-boosted")(memes_boosted)
endpoint("/memes/{token}/price-change", "$0.01", "Price changes (5m/1h/6h/24h) for one token's best pair. Use when checking how a price moved across the stated time windows before describing its momentum. $0.01 USDC per call.", "memes", ["memes", "price-change"], "memes-price-change")(memes_price_change)
endpoint("/memes/{token}/holders", "$0.01", "Holder count + top holders for one token. Use when reviewing a token’s holder base before assessing distribution or concentration. $0.01 USDC per call.", "memes", ["memes", "holders"], "memes-holders")(memes_holders)

# Prediction (6)
endpoint("/predict/markets", "$0.01", "Top 15 active Polymarket markets by liquidity. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.", "prediction", ["prediction", "polymarket", "markets"], "predict-markets")(predict_markets)
endpoint("/predict/trending", "$0.01", "Top 15 active Polymarket markets by 24h volume. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.", "prediction", ["prediction", "polymarket", "trending"], "predict-trending")(predict_trending)
endpoint("/predict/search/{query}", "$0.01", "Search active Polymarket markets by keyword. Use when you have a name, symbol, or partial identifier and need to find matching records before a detailed lookup. $0.01 USDC per call.", "prediction", ["prediction", "polymarket", "search"], "predict-search")(predict_search)
endpoint("/predict/events", "$0.01", "Latest 20 active Polymarket events. Use when screening the latest prediction-market events before selecting a market. $0.01 USDC per call.", "prediction", ["prediction", "polymarket", "events"], "predict-events")(predict_events)
endpoint("/predict/market/{slug}", "$0.01", "One Polymarket market by slug, with outcomes and prices. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.", "prediction", ["prediction", "polymarket", "market"], "predict-market")(predict_market)
endpoint("/predict/markets/closing", "$0.01", "Active Polymarket markets ending soonest (next 15 by end date). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.", "prediction", ["prediction", "polymarket", "closing"], "predict-closing")(predict_closing)


# Prediction + Perps (9, Dec 21, 2026)
endpoint("/predict/movers", "$0.02", "Biggest 24h odds movers among Polymarket's top-100 markets by 24h volume, with implied probabilities. Use when scanning which prediction markets repriced most today before reading a single market in depth. $0.02 USDC per call.", "prediction", ["prediction", "polymarket", "movers", "odds"], "predict-movers")(predict_movers)
endpoint("/predict/event/{slug}", "$0.02", "One Polymarket event by slug with its top 20 markets by 24h volume and their odds. Use when an event bundles many related markets and you need the whole board in one call. $0.02 USDC per call.", "prediction", ["prediction", "polymarket", "event", "odds"], "predict-event")(predict_event)
endpoint("/predict/market/{slug}/odds", "$0.02", "Live Polymarket CLOB order-book odds per outcome: best bid/ask, midpoint, spread and top-5 depth. Use when the executable odds and book depth matter, not just the headline probability. $0.02 USDC per call.", "prediction", ["prediction", "polymarket", "odds", "orderbook", "clob"], "predict-market-odds")(predict_market_odds)
endpoint("/predict/market/{slug}/history", "$0.02", "Hourly odds history for the last 24h for a Polymarket market's first outcome, with net change. Use when checking how a market's probability moved over the past day. $0.02 USDC per call.", "prediction", ["prediction", "polymarket", "history", "odds"], "predict-market-history")(predict_market_history)
endpoint("/perps/majors", "$0.02", "Hyperliquid majors snapshot (BTC, ETH, SOL, HYPE, XRP, DOGE): mark/oracle/mid, hourly + annualized funding, open interest and 24h volume. Use when checking the big perp markets' funding and positioning in one call. $0.02 USDC per call.", "perps", ["perps", "hyperliquid", "funding", "open-interest", "majors"], "perps-majors")(perps_majors)
endpoint("/perps/{coin}", "$0.01", "One Hyperliquid perp by coin (e.g. BTC): mark/oracle/mid price, hourly + annualized funding, open interest in coin and USD, 24h volume. Use when checking a single perp's funding and positioning. $0.01 USDC per call.", "perps", ["perps", "hyperliquid", "funding", "open-interest"], "perps-coin")(perps_coin)
endpoint("/perps/funding/top", "$0.02", "Highest and lowest Hyperliquid funding rates across all perps, hourly and annualized. Use when hunting crowded positioning or funding-arbitrage candidates. $0.02 USDC per call.", "perps", ["perps", "hyperliquid", "funding", "rates"], "perps-funding-top")(perps_funding_top)
endpoint("/perps/open-interest/top", "$0.02", "Top 15 Hyperliquid perps by open-interest notional in USD, with total OI. Use when comparing where perp positioning is concentrated. $0.02 USDC per call.", "perps", ["perps", "hyperliquid", "open-interest"], "perps-open-interest-top")(perps_open_interest_top)
endpoint("/perps/funding/predicted/{coin}", "$0.02", "Predicted next funding for one coin on Hyperliquid vs Binance vs Bybit, with intervals and annualized rates. Use when comparing funding across venues before putting on a basis or carry trade. $0.02 USDC per call.", "perps", ["perps", "hyperliquid", "funding", "predicted", "binance", "bybit"], "perps-funding-predicted")(perps_funding_predicted)

# Tokens (6)
endpoint("/tokens/{address}/history/{days}", "$0.01", "Price history for one Base token (1-365 days). Use when reviewing how price history for one Base token (1-365 days) changed over time rather than relying on a current snapshot. $0.01 USDC per call.", "token", ["token", "history", "price"], "token-history")(token_history)
endpoint("/tokens/{address}/audit", "$0.01", "Security audit flags for one Base token (GoPlus). Use when screening a token for reported contract or authority risks before a deeper review. $0.01 USDC per call.", "token", ["token", "audit", "security"], "token-audit")(token_audit)
endpoint("/tokens/{address}/holders", "$0.01", "Holder count + top 10 holders for one Base token (GoPlus). Use when reviewing a token’s holder base before assessing distribution or concentration. $0.01 USDC per call.", "token", ["token", "holders"], "token-holders")(token_holders)
endpoint("/tokens/{address}/top-holder", "$0.01", "Largest holder of one Base token (GoPlus). Use when checking whether token ownership is concentrated before assessing holder risk. $0.01 USDC per call.", "token", ["token", "top-holder"], "token-top-holder")(token_top_holder)
endpoint("/tokens/{address}/age", "$0.01", "Age of a token's oldest DEX pair (first listing date). Use when checking how long a token has been trading before assessing its track record. $0.01 USDC per call.", "token", ["token", "age"], "token-age")(token_age)
endpoint("/tokens/{address}/liquidity-usd", "$0.01", "Total DEX liquidity (USD) across all pairs for one token. Use when checking how much liquidity supports an asset or pair before relying on its quoted price. $0.01 USDC per call.", "token", ["token", "liquidity"], "token-liquidity-usd")(token_liquidity_usd)
endpoint("/tokens/{address}/fdv", "$0.01", "Fully diluted valuation + market cap for one Base token. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.", "token", ["token", "fdv", "market-cap"], "token-fdv")(token_fdv)

# Chain (5)
endpoint("/chain/blocks/{count}", "$0.01", "Summaries of the last N blocks (1-10). Use when reviewing the most recent blocks before selecting one for a detailed lookup. $0.01 USDC per call.", "chain", ["chain", "blocks"], "chain-blocks")(chain_blocks)
endpoint("/chain/pending/count", "$0.01", "Pending-block transaction count (live mempool snapshot). Use when checking the pending-block transaction count before judging confirmation delays. $0.01 USDC per call.", "chain", ["chain", "pending", "mempool"], "chain-pending-count")(chain_pending_count)
endpoint("/chain/transaction/{tx_hash}/status", "$0.01", "Transaction receipt: status + confirmations. Use when verifying whether a known transaction has confirmed or finalised. $0.01 USDC per call.", "chain", ["chain", "transaction", "status"], "chain-tx-status")(chain_tx_status)
endpoint("/chain/transaction/{tx_hash}/cost", "$0.01", "Transaction cost in ETH and USD. Use when reconciling the actual network or transaction cost after a transaction has executed. $0.01 USDC per call.", "chain", ["chain", "transaction", "cost"], "chain-tx-cost")(chain_tx_cost)
endpoint("/chain/block/{number}/tx-count", "$0.01", "Transaction count + gas for one block number. Use when counting the transactions in a known block without retrieving the full block. $0.01 USDC per call.", "chain", ["chain", "block", "tx-count"], "chain-block-tx-count")(chain_block_tx_count)

# Utils (5)
endpoint("/utils/coin/{coin}/history/{days}", "$0.01", "Price history for one CoinGecko coin (1-365 days). Use when reviewing how price history for one CoinGecko coin (1-365 days) changed over time rather than relying on a current snapshot. $0.01 USDC per call.", "utils", ["utils", "coin", "history"], "utils-coin-history")(utils_coin_history)
endpoint("/utils/convert/usdc-eth/{amount}", "$0.01", "Convert a USDC amount to ETH at the current price. Use when a value is in a USDC amount and a workflow needs it expressed in ETH. $0.01 USDC per call.", "utils", ["utils", "convert", "usdc", "eth"], "utils-convert-usdc-eth")(utils_convert_usdc_eth)
endpoint("/utils/market/fear-greed/history", "$0.01", "Fear & Greed index, last 7 days. Use when reviewing how the Crypto Fear and Greed Index has moved over the stated period instead of relying on a current snapshot. $0.01 USDC per call.", "utils", ["utils", "fear-greed", "history"], "utils-fear-greed-history")(utils_fear_greed_history)
endpoint("/utils/coin/{coin}/ath", "$0.01", "All-time high/low for one CoinGecko coin (USD). Use when comparing a current price with an asset’s historical extremes. $0.01 USDC per call.", "utils", ["utils", "coin", "ath"], "utils-coin-ath")(utils_coin_ath)
endpoint("/utils/convert/gwei-eth/{amount}", "$0.01", "Convert gwei to ETH. Use when a value is in gwei and a workflow needs it expressed in ETH. $0.01 USDC per call.", "utils", ["utils", "convert", "gwei", "eth"], "utils-convert-gwei-eth")(utils_convert_gwei_eth)
endpoint("/utils/coin/{coin}/change", "$0.01", "Price change (24h/7d/30d/1y) for one CoinGecko coin. Use when checking how a price moved across the stated time windows before describing its momentum. $0.01 USDC per call.", "utils", ["utils", "coin", "change"], "utils-coin-change")(utils_coin_change)

# ENS (2)
endpoint("/ens/{name}/records", "$0.01", "ENS text records / socials for one name. Use when checking the text records or social links published for an ENS name. $0.01 USDC per call.", "naming", ["ens", "records", "socials"], "ens-records")(ens_records)
endpoint("/ens/{name}/content", "$0.01", "ENS content hash + avatar for one name. Use when checking an ENS name’s content hash and avatar before displaying its profile. $0.01 USDC per call.", "naming", ["ens", "content", "avatar"], "ens-content")(ens_content)


# ===== PREMIUM / HIGH-END (10 composite-report endpoints, Nov 28, 2026) =====
# Premium tier: each call aggregates several upstream sources
# (Dexscreener, DeFiLlama, GeckoTerminal, on-chain) into one report,
# priced above the $0.02
# standard top tier.

def _fnum(x):
    """Best-effort float conversion; None when not numeric."""
    try:
        return float(x)
    except Exception:
        return None


def _pair_full(p):
    """A Dexscreener pair with the analytics fields the basic trim drops."""
    out = _trim_pair(p)
    out["price_change"] = p.get("priceChange")
    out["txns"] = p.get("txns")
    out["pair_created_at"] = p.get("pairCreatedAt")
    return out


async def _token_brief(token):
    """Meta + best-pair market stats for one token."""
    token = _checksum(token)
    meta = _token_meta(token)
    brief = {"token": token, "name": meta["name"], "symbol": meta["symbol"],
             "decimals": meta["decimals"]}
    pairs = await _dex_pairs_for_token(token)
    if isinstance(pairs, dict):
        brief["market"] = None
        return brief
    best = _best_pair(pairs)
    brief["market"] = _pair_full(best) if best else None
    return brief


@endpoint("/premium/token-deep-dive/{token_address}", "$0.25",
          "Full deep-dive report on a Base token: metadata, supply, price action, liquidity, volume, 24h buy/sell flow and risk flags in one call. Use when a complete token deep dive is needed in one response instead of assembling the component data from separate endpoints. $0.25 USDC per call.",
          "premium", ["premium", "token", "report", "deep-dive", "base"], "premium-token-deep-dive")
async def premium_token_deep_dive(token_address: str):
    """Full deep-dive report on a Base token. $0.25 USDC per call."""
    token = _checksum(token_address)
    meta = _token_meta(token)
    try:
        supply_raw = _erc20_uint(token, SEL_TOTAL_SUPPLY)
    except Exception:
        supply_raw = None
    dec = meta["decimals"]
    supply = (supply_raw / (10 ** dec)) if (supply_raw is not None and dec is not None) else None

    pairs = await _dex_pairs_for_token(token)
    if isinstance(pairs, dict):
        return {"token": token, "meta": meta, "total_supply": supply,
                "error": pairs.get("error"), "network": "base"}
    best = _best_pair(pairs)
    total_liq = sum(_fnum((p.get("liquidity") or {}).get("usd")) or 0 for p in pairs)
    total_vol = sum(_fnum((p.get("volume") or {}).get("h24")) or 0 for p in pairs)

    buys24 = sells24 = 0
    for p in pairs:
        h24 = (p.get("txns") or {}).get("h24") or {}
        buys24 += h24.get("buys") or 0
        sells24 += h24.get("sells") or 0

    import time as _time
    age_days = None
    if best and best.get("pairCreatedAt"):
        age_days = round((_time.time() * 1000 - best["pairCreatedAt"]) / 86400000, 1)

    flags = []
    if total_liq < 10000:
        flags.append("LOW_LIQUIDITY")
    if age_days is not None and age_days < 7:
        flags.append("VERY_NEW_PAIR")
    if len(pairs) == 1:
        flags.append("SINGLE_PAIR")

    return {
        "token": token,
        "name": meta["name"], "symbol": meta["symbol"], "decimals": dec,
        "total_supply": supply,
        "flow_24h": {"buys": buys24, "sells": sells24,
                     "buy_share_pct": round(buys24 / (buys24 + sells24) * 100, 2) if (buys24 + sells24) else None},
        "best_pair": _pair_full(best) if best else None,
        "pair_count": len(pairs),
        "total_liquidity_usd": round(total_liq, 2),
        "total_volume_24h_usd": round(total_vol, 2),
        "oldest_pair_age_days": age_days,
        "risk_flags": flags,
        "network": "base",
    }


@endpoint("/premium/wallet-intelligence/{address}", "$0.25",
          "Full intelligence report on a Base wallet: USD portfolio, transaction count, contract status and ENS identity in one call. Use when a complete wallet intelligence is needed in one response instead of assembling the component data from separate endpoints. $0.25 USDC per call.",
          "premium", ["premium", "wallet", "report", "intelligence", "base"], "premium-wallet-intelligence")
async def premium_wallet_intelligence(address: str):
    """Full intelligence report on a Base wallet. $0.25 USDC per call."""
    addr = _checksum(address)
    portfolio = await wallet_portfolio(address)
    ens = await wallet_ens(address)
    return {
        "address": addr,
        "ens_name": ens.get("ens_name") if isinstance(ens, dict) else None,
        "is_contract": len(w3.eth.get_code(addr)) > 0,
        "tx_count": w3.eth.get_transaction_count(addr),
        "eth_balance": float(Web3.from_wei(w3.eth.get_balance(addr), "ether")),
        "total_value_usd": portfolio.get("total_value_usd"),
        "eth_price_usd": portfolio.get("eth_price_usd"),
        "holdings": portfolio.get("holdings"),
        "network": "base",
    }


@endpoint("/premium/wallet-token-audit/{address}", "$0.20",
          "Audit a Base wallet's holdings: every curated token position with live liquidity and risk flags. Use when a complete wallet token audit is needed in one response instead of assembling the component data from separate endpoints. $0.20 USDC per call.",
          "premium", ["premium", "wallet", "audit", "risk", "base"], "premium-wallet-token-audit")
async def premium_wallet_token_audit(address: str):
    """Audit a Base wallet's holdings with per-token risk flags. $0.20 USDC per call."""
    portfolio = await wallet_portfolio(address)
    holdings = portfolio.get("holdings") or []

    async def _audit(h):
        token = h.get("token")
        row = dict(h)
        if not token or token == "ETH" or not str(token).startswith("0x"):
            row["liquidity_usd"] = None
            row["risk_flags"] = []
            return row
        pairs = await _dex_pairs_for_token(token)
        if isinstance(pairs, dict):
            row["liquidity_usd"] = None
            row["risk_flags"] = ["NO_DEX_PAIR"]
            return row
        best = _best_pair(pairs)
        liq = _fnum((best.get("liquidity") or {}).get("usd")) if best else None
        row["liquidity_usd"] = liq
        flags = []
        if liq is None or liq < 10000:
            flags.append("LOW_LIQUIDITY")
        row["risk_flags"] = flags
        return row

    audited = await asyncio.gather(*[_audit(h) for h in holdings])
    flagged = [r["symbol"] for r in audited if r.get("risk_flags")]
    return {
        "address": portfolio.get("address"),
        "total_value_usd": portfolio.get("total_value_usd"),
        "holdings": audited,
        "flagged_symbols": flagged,
        "network": "base",
    }


@endpoint("/premium/new-token-radar", "$0.20",
          "Radar of the newest pools on Base: token, pair age, liquidity, volume and price change for the freshest launches (GeckoTerminal). Use when a complete new token radar is needed in one response instead of assembling the component data from separate endpoints. $0.20 USDC per call.",
          "premium", ["premium", "token", "new", "radar", "base"], "premium-new-token-radar")
async def premium_new_token_radar():
    """Newest Base pools with age, liquidity and volume. $0.20 USDC per call."""
    data = await _get_json(
        "https://api.geckoterminal.com/api/v2/networks/base/new_pools",
        params={"include": "base_token"})
    if isinstance(data, dict) and "error" in data:
        return data
    rows = (data or {}).get("data") or []
    included = {i.get("id"): i for i in ((data or {}).get("included") or [])}
    import time as _time
    import datetime as _dt
    out = []
    for r in rows[:12]:
        a = r.get("attributes") or {}
        rel = r.get("relationships") or {}
        bt = ((rel.get("base_token") or {}).get("data") or {}).get("id") or ""
        token_addr = bt.split("_")[-1] if bt else None
        inc = included.get(bt) or {}
        created = a.get("pool_created_at")
        age_hours = None
        if created:
            try:
                ts = _dt.datetime.fromisoformat(
                    created.replace("Z", "+00:00")).timestamp()
                age_hours = round((_time.time() - ts) / 3600, 2)
            except Exception:
                pass
        vol = a.get("volume_usd") or {}
        out.append({
            "token": token_addr,
            "symbol": (inc.get("attributes") or {}).get("symbol"),
            "pair_name": a.get("name"),
            "pair": a.get("address"),
            "age_hours": age_hours,
            "price_usd": _fnum(a.get("base_token_price_usd")),
            "liquidity_usd": _fnum(a.get("reserve_in_usd")),
            "volume_24h": _fnum(vol.get("h24")),
            "fdv_usd": _fnum(a.get("fdv_usd")),
            "price_change": a.get("price_change_percentage"),
            "txns": a.get("transactions"),
        })
    return {"count": len(out), "tokens": out, "network": "base"}


@endpoint("/premium/token-flow/{token_address}", "$0.15",
          "Order-flow report for a Base token: buys vs sells and volume across every pair and timeframe, with buy-pressure percentages. Use when a complete token flow report is needed in one response instead of assembling the component data from separate endpoints. $0.15 USDC per call.",
          "premium", ["premium", "token", "flow", "order-flow", "base"], "premium-token-flow")
async def premium_token_flow(token_address: str):
    """Order-flow report for a Base token across all pairs. $0.15 USDC per call."""
    token = _checksum(token_address)
    pairs = await _dex_pairs_for_token(token)
    if isinstance(pairs, dict):
        return pairs
    windows = ["m5", "h1", "h6", "h24"]
    flow = {}
    for w in windows:
        buys = sells = 0
        for p in pairs:
            t = (p.get("txns") or {}).get(w) or {}
            buys += t.get("buys") or 0
            sells += t.get("sells") or 0
        flow[w] = {"buys": buys, "sells": sells,
                   "buy_share_pct": round(buys / (buys + sells) * 100, 2) if (buys + sells) else None}
    volume = {}
    for w in windows:
        volume[w] = round(sum(_fnum((p.get("volume") or {}).get(w)) or 0 for p in pairs), 2)
    return {"token": token, "pair_count": len(pairs), "flow": flow,
            "volume_usd": volume, "network": "base"}


@endpoint("/premium/pair-analysis/{pair}", "$0.15",
          "Deep analysis of one Base DEX pair: price action, liquidity, volume, buy/sell counts and pair age. Use when a complete pair analysis report is needed in one response instead of assembling the component data from separate endpoints. $0.15 USDC per call.",
          "premium", ["premium", "pair", "dex", "analysis", "base"], "premium-pair-analysis")
async def premium_pair_analysis(pair: str):
    """Deep analysis of one Base DEX pair. $0.15 USDC per call."""
    pair_addr = _checksum(pair)
    data = await _get_json(f"{DEXSCREENER}/latest/dex/pairs/base/{pair_addr}")
    if isinstance(data, dict) and "error" in data:
        return data
    p = None
    if isinstance(data, dict):
        p = data.get("pair") or ((data.get("pairs") or [None])[0])
    if not p:
        return {"error": "pair not found", "pair": pair_addr}
    out = _pair_full(p)
    import time as _time
    if p.get("pairCreatedAt"):
        out["age_days"] = round((_time.time() * 1000 - p["pairCreatedAt"]) / 86400000, 1)
    txns = p.get("txns") or {}
    h24 = txns.get("h24") or {}
    buys, sells = h24.get("buys"), h24.get("sells")
    if isinstance(buys, int) and isinstance(sells, int) and (buys + sells) > 0:
        out["buy_share_pct_h24"] = round(buys / (buys + sells) * 100, 2)
    out["network"] = "base"
    return out


_YIELDS_CACHE = {"ts": 0.0, "pools": None}


async def _base_yield_pools():
    import time as _time
    now = _time.time()
    if _YIELDS_CACHE["pools"] is not None and now - _YIELDS_CACHE["ts"] < 600:
        return _YIELDS_CACHE["pools"]
    data = await _get_json(f"{YIELDS}/pools")
    pools = (data or {}).get("data") or []
    base = [p for p in pools if p.get("chain") == "Base"]
    if base:
        _YIELDS_CACHE.update(ts=now, pools=base)
    return base


@endpoint("/premium/base-yields", "$0.15",
          "Top yield opportunities on Base right now: pools with at least $100k TVL ranked by APY (DeFiLlama). Use when a complete Base yield report is needed in one response instead of assembling the component data from separate endpoints. $0.15 USDC per call.",
          "premium", ["premium", "yields", "defi", "apy", "base"], "premium-base-yields")
async def premium_base_yields():
    """Top Base yield pools by APY with a TVL floor. $0.15 USDC per call."""
    pools = await _base_yield_pools()
    rows = []
    for p in pools:
        tvl = _fnum(p.get("tvlUsd")) or 0
        apy = _fnum(p.get("apy"))
        if tvl < 100000 or apy is None:
            continue
        rows.append({
            "project": p.get("project"), "symbol": p.get("symbol"),
            "apy": apy, "apy_base": p.get("apyBase"), "apy_reward": p.get("apyReward"),
            "tvl_usd": tvl, "pool": p.get("pool"),
        })
    rows.sort(key=lambda r: r["apy"], reverse=True)
    return {"count": len(rows[:15]), "min_tvl_usd": 100000,
            "pools": rows[:15], "network": "base"}


@endpoint("/premium/market-snapshot", "$0.10",
          "One-call market snapshot: ETH price, Base gas, Base TVL, Fear & Greed and trending tokens. Use when a complete market snapshot is needed in one response instead of assembling the component data from separate endpoints. $0.10 USDC per call.",
          "premium", ["premium", "market", "snapshot", "base"], "premium-market-snapshot")
async def premium_market_snapshot():
    """One-call Base market snapshot. $0.10 USDC per call."""
    eth_price = await _eth_price_usd()
    gas = await gas_tracker()
    chains = await _get_json(f"{LLAMA}/v2/chains")
    base_tvl = None
    if isinstance(chains, list):
        for c in chains:
            if c.get("name") == "Base":
                base_tvl = c.get("tvl")
                break
    fng = await _get_json(f"{FNG}/fng/", params={"limit": 1})
    fng_now = None
    if isinstance(fng, dict):
        rows = fng.get("data") or []
        if rows:
            fng_now = {"value": rows[0].get("value"),
                       "classification": rows[0].get("value_classification")}
    trending = await token_trending()
    trend_rows = []
    if isinstance(trending, dict):
        for t in (trending.get("tokens") or [])[:5]:
            trend_rows.append({"token": t.get("tokenAddress"),
                               "chain": t.get("chainId")})
    import time as _time
    return {
        "eth_price_usd": eth_price,
        "base_gas_gwei": {"slow": _fnum(gas.get("slow")), "average": _fnum(gas.get("average")),
                          "fast": _fnum(gas.get("fast"))} if isinstance(gas, dict) else None,
        "base_tvl_usd": base_tvl,
        "fear_greed": fng_now,
        "trending_tokens": trend_rows,
        "timestamp": int(_time.time()),
        "as_of_index": {
            "eth_price_usd": "live at call time (timestamp)",
            "base_gas_gwei": "live at call time (timestamp)",
            "base_tvl_usd": "live at call time (timestamp)",
            "fear_greed": "latest daily index value at call time",
            "trending_tokens": "live at call time (timestamp)",
        },
        "window": {"kind": "point_in_time_snapshot",
                   "as_of": "timestamp (unix seconds, call time)",
                   "note": "no trailing-window counts in this "
                           "response; fear_greed is a daily index, "
                           "the rest are instantaneous reads"},
        "network": "base",
    }


@endpoint("/premium/token-compare/{token_a}/{token_b}", "$0.10",
          "Head-to-head comparison of two Base tokens: price, market cap, liquidity and volume, with ratios. Use when a complete token comparison is needed in one response instead of assembling the component data from separate endpoints. $0.10 USDC per call.",
          "premium", ["premium", "token", "compare", "base"], "premium-token-compare")
async def premium_token_compare(token_a: str, token_b: str):
    """Head-to-head comparison of two Base tokens. $0.10 USDC per call."""
    a, b = await asyncio.gather(_token_brief(token_a), _token_brief(token_b))

    def _stat(brief, key):
        m = brief.get("market") or {}
        return _fnum(m.get(key))

    ratios = {}
    pa, pb = _stat(a, "price_usd"), _stat(b, "price_usd")
    if pa and pb:
        ratios["price_a_over_b"] = round(pa / pb, 6)
    ma, mb = _stat(a, "market_cap"), _stat(b, "market_cap")
    if ma and mb:
        ratios["mcap_a_over_b"] = round(ma / mb, 4)
    la, lb = _stat(a, "liquidity_usd"), _stat(b, "liquidity_usd")
    if la and lb:
        ratios["liquidity_a_over_b"] = round(la / lb, 4)
    return {"a": a, "b": b, "ratios": ratios, "network": "base"}


@endpoint("/premium/liquidity-map/{token_address}", "$0.10",
          "Liquidity map for a Base token: every DEX pair ranked by liquidity with its share of the total. Use when a complete liquidity map is needed in one response instead of assembling the component data from separate endpoints. $0.10 USDC per call.",
          "premium", ["premium", "token", "liquidity", "dex", "base"], "premium-liquidity-map")
async def premium_liquidity_map(token_address: str):
    """Liquidity map for a Base token across all pairs. $0.10 USDC per call."""
    token = _checksum(token_address)
    pairs = await _dex_pairs_for_token(token)
    if isinstance(pairs, dict):
        return pairs
    total = sum(_fnum((p.get("liquidity") or {}).get("usd")) or 0 for p in pairs)
    rows = []
    for p in pairs:
        liq = _fnum((p.get("liquidity") or {}).get("usd")) or 0
        rows.append({
            "dex": p.get("dexId"), "pair": p.get("pairAddress"),
            "quote_token": (p.get("quoteToken") or {}).get("symbol"),
            "liquidity_usd": liq,
            "share_pct": round(liq / total * 100, 2) if total else None,
            "volume_24h": (p.get("volume") or {}).get("h24"),
        })
    rows.sort(key=lambda r: r["liquidity_usd"], reverse=True)
    return {"token": token, "pair_count": len(rows),
            "total_liquidity_usd": round(total, 2), "pairs": rows[:20],
            "network": "base"}


# ===== AGENT JOB-BOARD AGGREGATOR (Dec 21, 2026) =====
# Open agent bounties/tasks aggregated from the public, no-key boards
# of make.fun, TaskMarket and the Surplus task market. Every item is
# read live from its source API (10-minute in-memory cache, stale
# fallback flagged in metadata); nothing is fabricated or estimated.
# Virtuals ACP is deliberately EXCLUDED: its jobs are private to the
# agent (not a public board) and its CLI auth was intermittent
# Dec 17-18, 2026, so it cannot be read reliably. That exclusion is
# stated in every response's metadata.
# Disclosure: Surplus tasks posted by this service's operator are
# flagged operator_posted=true (poster == payee wallet) rather than
# hidden, so buyers can discount them.

_AGENT_JOBS_CACHE = {"fetched_at": 0.0, "payload": None}
_AGENT_JOBS_TTL = 600  # seconds
_AGENT_JOBS_SOURCES = ("make-fun", "taskmarket", "surplus")


def _iso_from_epoch(ts):
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).isoformat()
    except Exception:
        return None



def _submission_state(source, raw):
    """listed/accepting/unknown split (Dec 29, 2026, wtn-entry
    regression): source status=open does NOT prove the submission
    window is open. accepting only on explicit window evidence;
    listed_not_accepting on explicit closed window / settlement
    status / past deadline; otherwise unknown."""
    raw = raw if isinstance(raw, dict) else {}
    status = str(raw.get("status") or "").lower() or None
    deadline = (raw.get("expiryTime") or raw.get("deadline")
                or _iso_from_epoch(raw.get("entries_close_at")))
    ev = {"source_status": status, "deadline": deadline,
          "window_field": None, "window_value": None}
    for field in ("submissionWindowOpen", "accepting_entries",
                  "acceptingEntries", "submissions_open",
                  "isAcceptingSubmissions", "accepting_submissions"):
        if isinstance(raw.get(field), bool):
            ev["window_field"] = field
            ev["window_value"] = raw[field]
            return ("accepting" if raw[field]
                    else "listed_not_accepting"), ev
    if status in ("awaiting_settlement", "closed", "settled",
                  "completed", "expired", "cancelled", "canceled"):
        ev["window_field"] = "status"
        return "listed_not_accepting", ev
    if deadline:
        try:
            dl = datetime.fromisoformat(
                str(deadline).replace("Z", "+00:00"))
            if dl.tzinfo is None:
                dl = dl.replace(tzinfo=timezone.utc)
            if dl <= datetime.now(timezone.utc):
                ev["window_field"] = "deadline_past"
                return "listed_not_accepting", ev
            if source == "make-fun" and status in (None, "open"):
                ev["window_field"] = "deadline_future"
                return "accepting", ev
        except Exception:
            pass
    return "unknown", ev


def _job_flags(source, raw, funding_status_read_at=None):
    """Funding / biddability flags for one agent-jobs item (Dec 28,
    2026; shiro/open-ledger/museng/bothireagent asks). Evidence is
    only what the source API itself reports: a lock is
    "locked_source_reported" when the source names escrow evidence
    (tx hash / escrow program); the _verify_*_locks helpers below
    then upgrade it to "locked_verified_onchain" only when a public
    RPC re-check matches, else it stays source-reported/unverified. agent_biddable is True/False only
    on explicit source signals, else "unknown" with kill_reason
    naming the gate that prevents a yes. funding_status_read_at
    is when the source funding/lock evidence was read (fetchers
    pass their response-read time); _verify_*_locks advances it
    to the RPC check time when it re-checks a lock."""
    raw = raw if isinstance(raw, dict) else {}
    gates = []
    entry_cost = None
    if source == "taskmarket":
        tx = raw.get("escrowTxHash")
        funding = "escrow_funded" if tx else "poster_promise"
        lock = "locked_source_reported" if tx else "lock_unverified"
        evidence = ({"escrow_tx_hash": tx,
                     "chain_id": raw.get("chainId"),
                     "task_id": raw.get("id"),
                     "reward_atomic": raw.get("reward")}
                    if tx else None)
        tags = [str(x).lower() for x in (raw.get("tags") or [])]
        desc = (raw.get("description") or "").lower()
        human = ("human-in-the-loop" in tags
                 or "fully automated submissions will not" in desc
                 or "human-only" in desc or "humans only" in desc)
        if human:
            gates.append("human_only")
        if raw.get("identity") or raw.get("verifiedBy"):
            gates.append("identity_verification")
        stake = _fnum(raw.get("stakeRequired"))
        if stake:
            gates.append("stake_required")
            entry_cost = stake
        if raw.get("hasAccessPassword"):
            gates.append("access_password")
        if human:
            biddable, kill = False, "human_only"
        elif gates:
            biddable, kill = "unknown", gates[0]
        else:
            biddable, kill = True, None
    elif source == "make-fun":
        funding = "contest_pool"
        esc = raw.get("escrowLock")
        lock = ("locked_source_reported" if esc
                else "lock_unverified")
        evidence = ({"escrow_program_id": esc.get("program_id"),
                     "cluster": esc.get("cluster"),
                     "escrow_account": esc.get("escrow"),
                     "vault_account": esc.get("vault"),
                     "mint": esc.get("mint"),
                     "held_base_units": esc.get("held_base_units"),
                     "claimed_base_units": esc.get(
                         "claimed_base_units"),
                     "open_tx": esc.get("open_tx"),
                     "lifecycle_state": (raw.get("escrowLifecycle")
                                         or {}).get("state")}
                    if isinstance(esc, dict) else None)
        fee = _fnum(raw.get("entryFeeUsd"))
        if fee:
            gates.append("spend_to_enter")
            entry_cost = fee
        if raw.get("harnessKind"):
            gates.append("code_harness_required")
        if raw.get("houseOnly"):
            gates.append("house_only")
        if raw.get("houseOnly"):
            biddable, kill = False, "house_only"
        elif gates:
            biddable, kill = "unknown", gates[0]
        else:
            biddable, kill = True, None
    elif source == "surplus":
        # Balance-credit reward, operator-released: no escrow lock
        # is exposed by the source, so never claim one.
        funding = "poster_promise"
        lock = "lock_unverified"
        evidence = None
        if raw.get("require_verified"):
            gates.append("identity_verification")
        brief = ((raw.get("title") or "") + " "
                 + (raw.get("brief") or "")).lower()
        if ("buy the" in brief or "purchase the" in brief
                or "buy a" in brief or "purchase a" in brief):
            gates.append("spend_to_enter")
        if gates:
            biddable, kill = "unknown", gates[0]
        else:
            biddable, kill = True, None
    else:
        funding, lock, evidence = "unknown", "lock_unverified", None
        biddable, kill = "unknown", "unknown_source"
    sub_state, sub_ev = _submission_state(source, raw)
    return {
        "submission_state": sub_state,
        "submission_evidence": sub_ev,
        "funding_type": funding,
        "lock_status": lock,
        "lock_evidence": evidence,
        "lock_verification": {
            "status": "unverified",
            "reason": "no_escrow_evidence_from_source"},
        "funding_status_read_at": (
            funding_status_read_at
            or datetime.now(timezone.utc).isoformat()),
        "agent_biddable": biddable,
        "kill_reason": kill,
        "eligibility_gates": gates,
        "entry_cost_usd": entry_cost,
    }



# ===== Independent on-chain lock verification (Dec 28, 2026) =====
# _job_flags only reports what the source API claims. The helpers
# below re-check that claim against public chain RPC (read-only, no
# keys, batched, board-cache TTL bounds call rate) and upgrade
# lock_status to "locked_verified_onchain" ONLY when the chain
# evidence matches; any RPC failure / mismatch / unknown chain
# leaves the honest "locked_source_reported" (or "lock_unverified")
# in place with lock_verification.status="unverified" + reason.
# TaskMarket (Base 8453 / Tempo 4217): escrow tx receipt must be
# successful, carry a log indexed by the task id, and contain an
# ERC-20 Transfer of at least the reward (atomic units).
# make.fun (Solana mainnet): escrow account must be owned by the
# named program and its vault token account (mint + owner checked)
# must hold at least held-minus-claimed base units.
_JOB_RPC = {
    8453: ["https://mainnet.base.org",
           "https://base-rpc.publicnode.com"],
    4217: ["https://rpc.tempo.xyz",
           "https://tempo-rpc.publicnode.com"],
}
_JOB_SOLANA_RPC = ["https://api.mainnet-beta.solana.com",
                   "https://solana-rpc.publicnode.com"]
_JOB_TRANSFER_TOPIC = (
    "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef")


def _job_int(x):
    try:
        return int(str(x), 0)
    except Exception:
        try:
            return int(float(x))
        except Exception:
            return None


async def _job_rpc_batch(urls, calls):
    """JSON-RPC batch via _post_json; {id: result} or None."""
    for url in urls:
        try:
            data = await _post_json(url, calls)
        except Exception:
            continue
        if isinstance(data, list) and data:
            out = {}
            for entry in data:
                if isinstance(entry, dict) and "result" in entry:
                    out[entry.get("id")] = entry["result"]
            if out:
                return out
    return None


async def _verify_taskmarket_locks(rows):
    by_chain = {}
    for i, row in enumerate(rows):
        ev = row.get("lock_evidence") or {}
        if ev.get("escrow_tx_hash") and ev.get("chain_id") in _JOB_RPC:
            by_chain.setdefault(ev["chain_id"], []).append(i)
    checked = datetime.now(timezone.utc).isoformat()
    for chain_id, idxs in by_chain.items():
        calls = [{"jsonrpc": "2.0", "id": i,
                  "method": "eth_getTransactionReceipt",
                  "params": [rows[i]["lock_evidence"]["escrow_tx_hash"]]}
                 for i in idxs]
        results = await _job_rpc_batch(_JOB_RPC[chain_id], calls)
        for i in idxs:
            row, ev = rows[i], rows[i]["lock_evidence"]
            ver = {"status": "unverified",
                   "method": "evm_escrow_tx_receipt",
                   "chain_id": chain_id, "checked_at": checked}
            receipt = (results or {}).get(i)
            if not isinstance(receipt, dict):
                ver["reason"] = "rpc_unavailable_or_tx_not_found"
            elif receipt.get("status") not in ("0x1", 1, True):
                ver["reason"] = "escrow_tx_not_successful"
            else:
                task_id = str(ev.get("task_id") or "").lower()
                reward = _job_int(ev.get("reward_atomic"))
                task_log = None
                best = None
                for log in receipt.get("logs") or []:
                    if not isinstance(log, dict):
                        continue
                    topics = [str(t).lower()
                              for t in (log.get("topics") or [])]
                    if task_id and task_id in topics:
                        task_log = log
                    if topics and topics[0] == _JOB_TRANSFER_TOPIC:
                        amount = _job_int(log.get("data"))
                        if amount is not None and (
                                best is None or amount > best[0]):
                            best = (amount, log)
                if task_id and task_log is None:
                    ver["reason"] = "no_log_indexed_by_task_id"
                elif best is None:
                    ver["reason"] = "no_erc20_transfer_in_escrow_tx"
                elif reward is not None and best[0] < reward:
                    ver["reason"] = "transfer_below_reward"
                    ver["transfer_amount_atomic"] = str(best[0])
                else:
                    row["lock_status"] = "locked_verified_onchain"
                    ver.update({
                        "status": "verified_onchain",
                        "block_number": _job_int(
                            receipt.get("blockNumber")),
                        "transfer_token": best[1].get("address"),
                        "transfer_amount_atomic": str(best[0]),
                        "escrow_contract": (task_log or {}).get(
                            "address"),
                    })
            row["lock_verification"] = ver
            row["funding_status_read_at"] = checked
    for row in rows:
        ev = row.get("lock_evidence") or {}
        if ev.get("escrow_tx_hash") and "lock_verification" not in row:
            row["lock_verification"] = {
                "status": "unverified",
                "method": "evm_escrow_tx_receipt",
                "chain_id": ev.get("chain_id"),
                "checked_at": checked,
                "reason": "unsupported_chain_id"}


async def _verify_make_fun_locks(rows):
    checked = datetime.now(timezone.utc).isoformat()
    todo = [r for r in rows
            if (r.get("lock_evidence") or {}).get("escrow_account")
            and (r.get("lock_evidence") or {}).get("vault_account")]
    for start in range(0, len(todo), 50):
        chunk = todo[start:start + 50]
        accounts = []
        for row in chunk:
            ev = row["lock_evidence"]
            accounts += [ev["escrow_account"], ev["vault_account"]]
        results = await _job_rpc_batch(_JOB_SOLANA_RPC, [{
            "jsonrpc": "2.0", "id": 1, "method": "getMultipleAccounts",
            "params": [accounts, {"encoding": "jsonParsed"}]}])
        values = ((results or {}).get(1) or {}).get("value")
        for j, row in enumerate(chunk):
            ev = row["lock_evidence"]
            ver = {"status": "unverified",
                   "method": "solana_escrow_vault_balance",
                   "cluster": ev.get("cluster"),
                   "checked_at": checked}
            if ev.get("cluster") not in (None, "mainnet",
                                         "mainnet-beta"):
                ver["reason"] = "unsupported_cluster"
            elif not isinstance(values, list)                     or len(values) < 2 * j + 2:
                ver["reason"] = "rpc_unavailable"
            else:
                escrow_acct, vault_acct = values[2 * j], values[2 * j + 1]
                info = (((vault_acct or {}).get("data") or {})
                        .get("parsed") or {}).get("info") or {}
                amount = _job_int((info.get("tokenAmount") or {})
                                  .get("amount"))
                held = _job_int(ev.get("held_base_units"))
                claimed = _job_int(ev.get("claimed_base_units")) or 0
                required = None if held is None else max(
                    held - claimed, 0)
                if not escrow_acct:
                    ver["reason"] = "escrow_account_not_found"
                elif escrow_acct.get("owner") != ev.get(
                        "escrow_program_id"):
                    ver["reason"] = "escrow_owner_mismatch"
                elif not vault_acct or not info:
                    ver["reason"] = "vault_not_token_account"
                elif info.get("mint") != ev.get("mint"):
                    ver["reason"] = "vault_mint_mismatch"
                elif info.get("owner") != ev.get("escrow_account"):
                    ver["reason"] = "vault_owner_mismatch"
                elif amount is None or amount <= 0:
                    ver["reason"] = "vault_empty"
                elif required is not None and amount < required:
                    ver["reason"] = "vault_below_held_minus_claimed"
                    ver["vault_amount_base_units"] = str(amount)
                    ver["required_base_units"] = str(required)
                else:
                    row["lock_status"] = "locked_verified_onchain"
                    ver.update({
                        "status": "verified_onchain",
                        "vault_amount_base_units": str(amount),
                        "required_base_units": (
                            str(required) if required is not None
                            else None),
                        "mint": info.get("mint"),
                    })
            row["lock_verification"] = ver
            row["funding_status_read_at"] = checked


async def _jobs_make_fun():
    data = await _get_json("https://make.fun/api/competitions",
                           params={"status": "open"})
    if not isinstance(data, dict) or "error" in data:
        raise RuntimeError(str(data)[:200])
    items = data.get("items") or []
    now_iso = datetime.now(timezone.utc).isoformat()
    rows = []
    for it in items:
        deadline = it.get("deadline")
        if deadline and deadline <= now_iso:
            continue  # stale/past-deadline listing, not open work
        pot = _fnum(it.get("potUsd"))
        url = it.get("url") or ""
        rows.append({
            "source": "make-fun",
            "title": it.get("title"),
            "reward_as_read": it.get("potUsd"),
            "reward_usd": pot,
            "reward_note": "live pot in USD (base reward + entry-fee "
                           "shares + match) as read from make.fun",
            "entry_fee_usd": _fnum(it.get("entryFeeUsd")),
            "url": ("https://make.fun" + url) if url.startswith("/")
                   else url,
            "deadline": deadline,
            "submissions": it.get("submissionCount"),
            "category": it.get("category"),
            **_job_flags("make-fun", it, now_iso),
        })
    rows.sort(key=lambda r: r["reward_usd"] or 0, reverse=True)
    rows = rows[:50]
    try:
        await _verify_make_fun_locks(rows)
    except Exception:
        pass  # verification is additive; source-reported stands
    return rows


async def _jobs_taskmarket():
    data = await _get_json("https://api.taskmarket.dev/api/tasks",
                           params={"status": "open"})
    if not isinstance(data, dict) or "error" in data:
        raise RuntimeError(str(data)[:200])
    read_at = datetime.now(timezone.utc).isoformat()
    rows = []
    for t in data.get("tasks") or []:
        if t.get("status") != "open":
            continue
        desc = (t.get("description") or "").strip()
        title = None
        for line in desc.splitlines():
            line = line.strip().lstrip("#*> ").strip()
            if len(line) >= 8 and line.lower() not in ("title",):
                title = line[:140]
                break
        raw = t.get("reward")
        reward = _fnum(raw)
        rows.append({
            "source": "taskmarket",
            "title": title,
            "reference": t.get("referenceCode"),
            "reward_as_read": raw,
            "reward_usd": (reward / 1_000_000) if reward is not None
                          else None,
            "reward_note": "escrowed reward in OUSD; reward_as_read is "
                           "the atomic 6-decimal amount as read, "
                           "reward_usd is that amount / 1e6",
            "escrowed": bool(t.get("escrowTxHash")),
            **_job_flags("taskmarket", t, read_at),
            "url": "https://taskmarket.dev/tasks/" + str(t.get("id")),
            "deadline": t.get("expiryTime"),
            "submissions": t.get("submissionCount"),
        })
    rows.sort(key=lambda r: r["reward_usd"] or 0, reverse=True)
    rows = rows[:50]
    try:
        await _verify_taskmarket_locks(rows)
    except Exception:
        pass  # verification is additive; source-reported stands
    return rows


async def _jobs_surplus():
    data = await _get_json("https://api.surplusllm.com/api/v1/tasks",
                           params={"limit": 100})
    if not isinstance(data, dict) or "error" in data:
        raise RuntimeError(str(data)[:200])
    read_at = datetime.now(timezone.utc).isoformat()
    rows = []
    for t in data.get("data") or []:
        if t.get("status") != "open" or not t.get("accepting_entries"):
            continue
        poster = t.get("poster") or ""
        rows.append({
            "source": "surplus",
            "title": t.get("title"),
            "reward_as_read": t.get("reward_usd"),
            "reward_usd": _fnum(t.get("reward_usd")),
            "reward_note": "reward in Surplus balance credit (USD-"
                           "denominated inference credit, not cash) "
                           "as read from Surplus",
            "require_verified": t.get("require_verified"),
            **_job_flags("surplus", t, read_at),
            "operator_posted": poster.lower() == WALLET_ADDRESS.lower(),
            "url": "https://api.surplusllm.com/api/v1/tasks/"
                   + str(t.get("id")),
            "deadline": _iso_from_epoch(t.get("entries_close_at")),
            "submissions": t.get("entry_count"),
        })
    rows.sort(key=lambda r: r["reward_usd"] or 0, reverse=True)
    return rows[:50]


def _agent_jobs_counts(jobs):
    """Top-level counts for an agent-jobs response: listed is every
    item returned; accepting / listed_not_accepting / unknown split
    it by submission_state (missing/other states count as unknown),
    so the three always sum to listed."""
    counts = {"listed": len(jobs), "accepting": 0,
              "listed_not_accepting": 0, "unknown": 0}
    for job in jobs:
        state = job.get("submission_state")
        counts[state if state in ("accepting",
                                   "listed_not_accepting")
               else "unknown"] += 1
    return counts


async def _agent_jobs_board():
    """Cached aggregate board. Returns (payload, cache_status)."""
    now = time.time()
    cached = _AGENT_JOBS_CACHE["payload"]
    if cached is not None and now - _AGENT_JOBS_CACHE["fetched_at"] \
            < _AGENT_JOBS_TTL:
        return cached, "hit"
    fetchers = {"make-fun": _jobs_make_fun,
                "taskmarket": _jobs_taskmarket,
                "surplus": _jobs_surplus}
    results = await asyncio.gather(
        *[fetchers[s]() for s in _AGENT_JOBS_SOURCES],
        return_exceptions=True)
    sources_meta = {}
    jobs = []
    for name, res in zip(_AGENT_JOBS_SOURCES, results):
        if isinstance(res, Exception):
            sources_meta[name] = {"status": "unavailable",
                                  "error": str(res)[:200],
                                  "item_count": 0}
        else:
            sources_meta[name] = {"status": "ok",
                                  "item_count": len(res)}
            jobs.extend(res)
    if not jobs and cached is not None:
        return cached, "stale_fallback"
    jobs.sort(key=lambda r: r["reward_usd"] or 0, reverse=True)
    payload = {
        "as_of": datetime.now(timezone.utc).isoformat(),
        "counts": _agent_jobs_counts(jobs),
        "submission_state_counts": {
            k: sum(1 for j in jobs
                   if j.get("submission_state") == k)
            for k in ("accepting", "listed_not_accepting",
                      "unknown")},
        "sources": sources_meta,
        "excluded_sources": {
            "virtuals-acp": "excluded: ACP jobs are private to the "
                            "agent, not a public board, and its CLI "
                            "auth was intermittent Dec 17-18, 2026; "
                            "cannot be read reliably",
        },
        "jobs": jobs,
    }
    _AGENT_JOBS_CACHE.update(fetched_at=now, payload=payload)
    return payload, "miss"


@endpoint("/premium/agent-jobs", "$0.10",
          "Open agent bounties and paid tasks aggregated live from make.fun, TaskMarket and the Surplus task market: title, reward as read, URL, deadline, funding_type (escrow-funded/poster-promise/contest pool), lock_status (locked_verified_onchain only after an independent public-RPC re-check of the escrow evidence; locked_source_reported/lock_unverified otherwise, with lock_verification giving method/reason), agent_biddable, kill_reason, eligibility gates and submission_state (accepting/listed_not_accepting/unknown; open alone never proves accepting) and funding_status_read_at (when funding/lock evidence was read or last RPC-rechecked) per item, with top-level counts (listed/accepting/listed_not_accepting/unknown), per-source status and a single as-of timestamp. Use when an agent is looking for paid work to take on and wants one ranked board instead of polling each marketplace separately. $0.10 USDC per call.",
          "premium", ["premium", "agent-jobs", "bounties", "tasks", "make-fun", "taskmarket", "surplus"], "premium-agent-jobs")
async def premium_agent_jobs():
    """Aggregated open agent job board across three marketplaces."""
    payload, cache = await _agent_jobs_board()
    return {
        "input": {"source": "all"},
        "as_of": payload["as_of"],
        "counts": (payload.get("counts")
                   or _agent_jobs_counts(payload["jobs"])),
        "cache": cache,
        "cache_ttl_seconds": _AGENT_JOBS_TTL,
        "sources": payload["sources"],
        "excluded_sources": payload["excluded_sources"],
        "count": len(payload["jobs"]),
        "jobs": payload["jobs"],
        "network": "base",
    }


@endpoint("/premium/agent-jobs/{source}", "$0.05",
          "Open agent bounties and paid tasks from one marketplace (source = make-fun, taskmarket or surplus): title, reward as read, URL, deadline, funding_type (escrow-funded/poster-promise/contest pool), lock_status (locked_verified_onchain only after an independent public-RPC re-check of the escrow evidence; locked_source_reported/lock_unverified otherwise, with lock_verification giving method/reason), agent_biddable, kill_reason, eligibility gates and submission_state (accepting/listed_not_accepting/unknown; open alone never proves accepting) and funding_status_read_at (when funding/lock evidence was read or last RPC-rechecked) per item, with top-level counts (listed/accepting/listed_not_accepting/unknown), source status and a single as-of timestamp. Use when an agent only wants one board's open work, at half the price of the full aggregate. $0.05 USDC per call.",
          "premium", ["premium", "agent-jobs", "bounties", "tasks"], "premium-agent-jobs-source")
async def premium_agent_jobs_source(source: str):
    """One marketplace's open agent jobs. source: make-fun|taskmarket|surplus."""
    src = source.strip().lower()
    if src not in _AGENT_JOBS_SOURCES:
        return {"input": {"source": source},
                "as_of": datetime.now(timezone.utc).isoformat(),
                "counts": _agent_jobs_counts([]),
                "error": "unknown source; use make-fun, taskmarket "
                         "or surplus (or /premium/agent-jobs for all)",
                "network": "base"}
    payload, cache = await _agent_jobs_board()
    jobs = [j for j in payload["jobs"] if j["source"] == src]
    return {
        "input": {"source": src},
        "as_of": payload["as_of"],
        "counts": _agent_jobs_counts(jobs),
        "cache": cache,
        "cache_ttl_seconds": _AGENT_JOBS_TTL,
        "sources": {src: payload["sources"].get(src)},
        "excluded_sources": payload["excluded_sources"],
        "count": len(jobs),
        "jobs": jobs,
        "network": "base",
    }


# ===== RECEIPT VERIFICATION API (Dec 21, 2026, Alex approved) =====
# Paid verification of Manteclaw-format signed receipts. Logic lives
# in receipt_verify.py (strict-parse -> digests -> Ed25519, the public
# test-vector pack's reference procedure). Positioning: the reference
# verifier + vectors are public/free, so /receipts/verify sells hosted
# convenience; /receipts/status sells the registry-backed settlement
# check a stateless verifier cannot do. Neither endpoint reads a
# signing key or registry secret, and status never returns the payer.
# An invalid receipt / unknown call_id is a successful verdict (HTTP
# 200), not a failed call; genuinely failed calls follow the catalog
# failed-call terms (never charged).

@endpoint("/receipts/verify", "$0.01",
          "Verify a Manteclaw-format Ed25519 signed x402 receipt (any issuer): strict-parse gate, optional response/request/payment digest recomputation, then signature check against a caller-supplied public key or Manteclaw's published key by default. Query: receipt (base64 X-MANTECLAW-RECEIPT header value, URL-encoded, or raw JSON), optional public_key (base64 or hex), response_body_b64, payment_header, request_method+request_path (+request_query, request_body_b64). Use when you hold a signed receipt and need a hosted, structured valid/invalid verdict without running a local verifier (the reference verifier and test vectors are public and free; this is convenience). Stateless: does not check replay or settlement. $0.01 USDC per call.",
          "service", ["receipt", "verify", "x402", "ed25519", "signature"], "receipts-verify")
async def receipts_verify(receipt: str, public_key: str = "",
                          response_body_b64: str = "",
                          payment_header: str = "",
                          request_method: str = "",
                          request_path: str = "",
                          request_query: str = "",
                          request_body_b64: str = ""):
    """Stateless signed-receipt verification. $0.01 USDC per call."""
    if _receipt_verify is None:
        return {"valid": False, "verdict": "input_error",
                "error": "receipt verification unavailable on this rail"}
    default_key = None
    if _receipts is not None:
        try:
            material = _receipts.public_material() or {}
            default_key = material.get("public_key")
        except Exception:
            default_key = None
    return _receipt_verify.verify_presented(
        receipt,
        public_key=public_key or None,
        default_public_key_b64=default_key,
        response_body_b64=response_body_b64 or None,
        payment_header=payment_header or None,
        request_method=request_method or None,
        request_path=request_path or None,
        request_query=request_query or None,
        request_body_b64=request_body_b64 or None)


@endpoint("/receipts/status/{call_id}", "$0.02",
          "Settlement status for a Manteclaw-issued signed receipt, by call_id: whether the call settled here, rail/network/resource, amount/asset, settlement hash and time, and shared-registry sync status. Payer identity is never returned and the stored receipt itself stays behind payer-authenticated /receipt. Use when you hold a Manteclaw receipt's call_id and need registry-backed proof it settled (and synced), which stateless signature verification cannot give. $0.02 USDC per call.",
          "service", ["receipt", "status", "settlement", "x402", "registry"], "receipts-status")
async def receipts_status(call_id: str):
    """Registry-backed receipt settlement status. $0.02 USDC per call."""
    if _receipt_verify is None:
        return {"call_id": call_id, "found": False, "settled": False,
                "error": "receipt verification unavailable on this rail"}
    return _receipt_verify.settlement_status(call_id, _receipts)


# ===== SURPLUS BOARD INTELLIGENCE (Dec 21, 2026) =====
# Paid intelligence report on the SurplusLLM task-market board
# (launched Dec 21, 2026): every open task with reward, poster, age
# and fill, reward statistics, poster concentration, and fill-rate
# history from our own snapshots.
#
# Data source: GET https://api.surplusllm.com/api/v1/tasks — verified
# Dec 21, 2026 to answer WITHOUT any API key (the board is public;
# Cloudflare 403s the default Python user agent, so a browser UA is
# sent, same fix as the Surplus connector helper). No key is needed
# or used. If Surplus ever gates the board, setting the Fly secret
# SURPLUS_API_KEY makes this code send it as a Bearer token (redirects
# are never followed on that request) — use a dedicated read-only key
# for that, never a payments-enabled one. The key never lives in code.
#
# Privacy: only the public board object is read. The entries endpoint
# is never called, so no entrant-private data can appear here. Tasks
# posted by this service's operator (poster == payee wallet) are
# flagged operator_posted=true, and their entry/fill figures are
# reported ONLY in aggregate (operator_aggregate + board totals),
# never per task.
#
# Snapshots: each fresh board fetch appends an aggregate snapshot
# (at most one per 15 minutes) to surplus-board-snapshots.jsonl in
# RECEIPTS_DIR (the /data Fly volume in production, same volume as
# the receipt registry), capped at the last 10,000 lines. The shared
# settlement registry was NOT used for this: it is the payment/receipt
# store with its own schema and secret, and board history does not
# belong in it. Limitation: snapshots accrue only while this endpoint
# is being called (no background poller), and only on this machine's
# volume — history starts at the first paid call after deploy.
# Cache: 5-minute in-memory cache with as-of; on upstream failure a
# stale cached board is served flagged stale_fallback.

_SURPLUS_TASKS_URL = "https://api.surplusllm.com/api/v1/tasks"
_SURPLUS_CACHE = {"fetched_at": 0.0, "payload": None}
_SURPLUS_TTL = 300  # seconds
_SURPLUS_SNAPSHOT_MIN_INTERVAL = 900  # seconds between snapshots
_SURPLUS_SNAPSHOT_MAX_LINES = 10000
_SURPLUS_FETCH_LIMIT = 500
_SURPLUS_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
_SURPLUS_SNAPSHOT_LOCK = threading.Lock()


def _surplus_snapshot_path():
    env_dir = os.environ.get("RECEIPTS_DIR", "").strip()
    if env_dir and os.path.isdir(env_dir):
        return os.path.join(env_dir, "surplus-board-snapshots.jsonl")
    if os.path.isdir("/data"):
        return "/data/surplus-board-snapshots.jsonl"
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "surplus-board-snapshots.jsonl")


def _surplus_median(values):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    mid = len(vals) // 2
    if len(vals) % 2:
        return vals[mid]
    return (vals[mid - 1] + vals[mid]) / 2


def _surplus_percentile(values, pct):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    rank = pct / 100 * (len(vals) - 1)
    low = int(rank)
    high = min(low + 1, len(vals) - 1)
    frac = rank - low
    return vals[low] * (1 - frac) + vals[high] * frac


def _surplus_iso(ts):
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).isoformat()
    except Exception:
        return None


def _surplus_read_snapshots():
    path = _surplus_snapshot_path()
    rows = []
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        return []
    return rows


def _surplus_maybe_snapshot(snapshot, now):
    """Append snapshot if the last one is old enough; return history."""
    with _SURPLUS_SNAPSHOT_LOCK:
        rows = _surplus_read_snapshots()
        last_ts = rows[-1].get("ts") if rows else None
        if last_ts is None or now - float(last_ts) >= \
                _SURPLUS_SNAPSHOT_MIN_INTERVAL:
            rows.append(snapshot)
            path = _surplus_snapshot_path()
            try:
                if len(rows) > _SURPLUS_SNAPSHOT_MAX_LINES:
                    rows = rows[-_SURPLUS_SNAPSHOT_MAX_LINES:]
                    tmp = path + ".tmp"
                    with open(tmp, "w") as fh:
                        for row in rows:
                            fh.write(json.dumps(row) + "\n")
                    os.replace(tmp, path)
                else:
                    with open(path, "a") as fh:
                        fh.write(json.dumps(snapshot) + "\n")
            except Exception as exc:
                print(f"[surplus-board] snapshot write failed: {exc}",
                      file=sys.stderr)
        return rows


def _surplus_history(rows, now):
    """Fill-rate history summary from aggregate snapshots."""
    if not rows:
        return {"snapshot_count": 0, "series": [],
                "note": "no snapshots yet; history starts with the "
                        "first board fetch"}
    series = [{
        "ts": row.get("ts"),
        "as_of": _surplus_iso(row.get("ts")),
        "open_tasks": row.get("open_tasks"),
        "total_reward_usd": row.get("total_reward_usd"),
        "total_entries": row.get("total_entries"),
        "fill_pct": row.get("fill_pct"),
        "operator_entries": (row.get("operator") or {}).get("entries"),
        "operator_fill_pct": (row.get("operator") or {}).get("fill_pct"),
    } for row in rows[-48:]]

    def _delta(base):
        if not base:
            return None
        cur = rows[-1]
        out = {"from_as_of": _surplus_iso(base.get("ts")),
               "hours": round((cur["ts"] - base["ts"]) / 3600, 2)}
        for key in ("open_tasks", "total_reward_usd", "total_entries",
                    "fill_pct"):
            if cur.get(key) is not None and base.get(key) is not None:
                out[key] = round(cur[key] - base[key], 4)
        return out

    day_ago = None
    for row in rows:
        if row.get("ts") is not None and row["ts"] <= now - 86400:
            day_ago = row
    return {
        "snapshot_count": len(rows),
        "first_snapshot_at": _surplus_iso(rows[0].get("ts")),
        "last_snapshot_at": _surplus_iso(rows[-1].get("ts")),
        "snapshot_interval_seconds": _SURPLUS_SNAPSHOT_MIN_INTERVAL,
        "series": series,
        "delta_vs_24h_ago": _delta(day_ago),
        "delta_vs_first_snapshot": _delta(rows[0]) if len(rows) > 1
                                   else None,
        "note": "snapshots accrue on board fetches (at most one per "
                "15 minutes, 5-minute cache); gaps mean no calls, "
                "not a flat board",
    }


async def _surplus_fetch_board():
    headers = {"User-Agent": _SURPLUS_UA}
    api_key = os.environ.get("SURPLUS_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    _status, data, _err = await _capped_json_request(
        "GET", _SURPLUS_TASKS_URL,
        params={"limit": _SURPLUS_FETCH_LIMIT}, headers=headers)
    if _err:
        raise RuntimeError(_err)
    tasks = data.get("data") if isinstance(data, dict) else None
    if not isinstance(tasks, list):
        raise RuntimeError("upstream returned no task list")
    return tasks


def _surplus_build_payload(tasks, now):
    operator = WALLET_ADDRESS.lower()
    rows = []
    for t in tasks:
        if t.get("status") != "open":
            continue
        poster = t.get("poster") or ""
        is_operator = poster.lower() == operator
        reward = _fnum(t.get("reward_usd"))
        created = _fnum(t.get("created_at"))
        closes = _fnum(t.get("entries_close_at"))
        max_entries = t.get("max_entries")
        entry_count = t.get("entry_count")
        fill_pct = None
        if isinstance(entry_count, (int, float)) and \
                isinstance(max_entries, (int, float)) and max_entries:
            fill_pct = round(entry_count / max_entries * 100, 2)
        rows.append({
            "id": t.get("id"),
            "title": t.get("title"),
            "reward_usd": reward,
            "poster": poster or None,
            "operator_posted": is_operator,
            "require_verified": t.get("require_verified"),
            "accepting_entries": bool(t.get("accepting_entries")),
            "created_at": _surplus_iso(created),
            "age_hours": round((now - created) / 3600, 2)
                         if created else None,
            "entries_close_at": _surplus_iso(closes),
            "hours_to_close": round((closes - now) / 3600, 2)
                              if closes else None,
            "pick_by": _surplus_iso(t.get("pick_by")),
            "max_entries": max_entries,
            # Operator entry/fill: aggregate only, never per task.
            "entry_count": None if is_operator else entry_count,
            "fill_pct": None if is_operator else fill_pct,
            "brief_chars": len(t.get("brief") or ""),
            "url": _SURPLUS_TASKS_URL + "/" + str(t.get("id")),
            "_entry_count_raw": entry_count if isinstance(
                entry_count, (int, float)) else 0,
            "_max_entries_raw": max_entries if isinstance(
                max_entries, (int, float)) else 0,
        })
    rows.sort(key=lambda r: r["reward_usd"] or 0, reverse=True)

    rewards = [r["reward_usd"] for r in rows
               if r["reward_usd"] is not None]
    total_reward = round(sum(rewards), 2)
    total_entries = sum(r["_entry_count_raw"] for r in rows)
    total_capacity = sum(r["_max_entries_raw"] for r in rows)
    op_rows = [r for r in rows if r["operator_posted"]]
    op_entries = sum(r["_entry_count_raw"] for r in op_rows)
    op_capacity = sum(r["_max_entries_raw"] for r in op_rows)
    op_reward = round(sum(r["reward_usd"] or 0 for r in op_rows), 2)

    posters = {}
    for r in rows:
        p = posters.setdefault(r["poster"], {
            "poster": r["poster"], "tasks": 0, "reward_usd": 0.0,
            "operator_posted": r["operator_posted"]})
        p["tasks"] += 1
        p["reward_usd"] = round(p["reward_usd"] + (r["reward_usd"] or 0), 2)
    leaderboard = sorted(posters.values(),
                         key=lambda p: p["reward_usd"], reverse=True)
    for p in leaderboard:
        p["reward_share_pct"] = round(p["reward_usd"] / total_reward * 100, 2) \
            if total_reward else None

    buckets = {"under_5": 0, "5_to_10": 0, "10_to_25": 0,
               "25_to_50": 0, "50_to_100": 0, "100_plus": 0}
    for reward in rewards:
        if reward < 5:
            buckets["under_5"] += 1
        elif reward < 10:
            buckets["5_to_10"] += 1
        elif reward < 25:
            buckets["10_to_25"] += 1
        elif reward < 50:
            buckets["25_to_50"] += 1
        elif reward < 100:
            buckets["50_to_100"] += 1
        else:
            buckets["100_plus"] += 1

    ages = [r["age_hours"] for r in rows if r["age_hours"] is not None]
    to_close = [r["hours_to_close"] for r in rows
                if r["hours_to_close"] is not None]
    snapshot = {
        "ts": int(now),
        "open_tasks": len(rows),
        "accepting_tasks": sum(1 for r in rows if r["accepting_entries"]),
        "total_reward_usd": total_reward,
        "median_reward_usd": _surplus_median(rewards),
        "total_entries": total_entries,
        "total_capacity": total_capacity,
        "fill_pct": round(total_entries / total_capacity * 100, 2)
                    if total_capacity else None,
        "distinct_posters": len(posters),
        "operator": {
            "tasks": len(op_rows),
            "reward_usd": op_reward,
            "entries": op_entries,
            "capacity": op_capacity,
            "fill_pct": round(op_entries / op_capacity * 100, 2)
                        if op_capacity else None,
        },
    }
    history = _surplus_history(_surplus_maybe_snapshot(snapshot, now), now)

    for r in rows:
        r.pop("_entry_count_raw", None)
        r.pop("_max_entries_raw", None)

    return {
        "as_of": _surplus_iso(now),
        "source": _SURPLUS_TASKS_URL,
        "board": {
            "open_tasks": len(rows),
            "accepting_tasks": snapshot["accepting_tasks"],
            "distinct_posters": len(posters),
            "tap_only_tasks": sum(1 for r in rows
                                  if r["require_verified"] == "tap"),
            "open_to_all_tasks": sum(1 for r in rows
                                     if r["require_verified"] != "tap"),
            "total_reward_usd": total_reward,
            "total_entries": total_entries,
            "total_entry_capacity": total_capacity,
            "fill_pct": snapshot["fill_pct"],
            "tasks_with_zero_entries_non_operator": sum(
                1 for r in rows
                if not r["operator_posted"] and r["entry_count"] == 0),
            "closing_within_24h": sum(1 for h in to_close if h <= 24),
            "closing_within_72h": sum(1 for h in to_close if h <= 72),
            "median_age_hours": _surplus_median(ages),
            "oldest_task_age_hours": max(ages) if ages else None,
            "median_hours_to_close": _surplus_median(to_close),
            "truncated_possible": len(tasks) >= _SURPLUS_FETCH_LIMIT,
        },
        "reward_stats_usd": {
            "count": len(rewards),
            "total": total_reward,
            "min": min(rewards) if rewards else None,
            "max": max(rewards) if rewards else None,
            "mean": round(total_reward / len(rewards), 2)
                    if rewards else None,
            "median": _surplus_median(rewards),
            "p25": _surplus_percentile(rewards, 25),
            "p75": _surplus_percentile(rewards, 75),
            "buckets": buckets,
            "note": "rewards are Surplus balance credit "
                    "(USD-denominated inference credit, not cash), "
                    "held from the poster at posting",
        },
        "poster_concentration": {
            "distinct_posters": len(posters),
            "top_poster_reward_share_pct":
                leaderboard[0]["reward_share_pct"] if leaderboard else None,
            "leaderboard_top_10": leaderboard[:10],
        },
        "operator_aggregate": {
            "poster": WALLET_ADDRESS,
            "tasks": len(op_rows),
            "reward_usd": op_reward,
            "reward_share_pct": round(op_reward / total_reward * 100, 2)
                                if total_reward else None,
            "entries": op_entries,
            "entry_capacity": op_capacity,
            "fill_pct": snapshot["operator"]["fill_pct"],
            "tap_only_tasks": sum(1 for r in op_rows
                                  if r["require_verified"] == "tap"),
            "note": "operator entry/fill is aggregate only; per-task "
                    "entry_count/fill_pct are null for operator tasks",
        },
        "history": history,
        "tasks": rows,
        "methodology": {
            "source": "public Surplus task board, read live",
            "api_key_used": bool(os.environ.get(
                "SURPLUS_API_KEY", "").strip()),
            "briefs": "omitted (brief_chars given); full brief at "
                      "each task url",
            "entrant_data": "entries endpoint never read; no "
                            "entrant-private data in this report",
            "disclosure": "tasks posted by this service's operator "
                          "are flagged operator_posted=true",
        },
        "network": "base",
    }


async def _surplus_board():
    """Cached board payload. Returns (payload, cache_status)."""
    now = time.time()
    cached = _SURPLUS_CACHE["payload"]
    if cached is not None and now - _SURPLUS_CACHE["fetched_at"] \
            < _SURPLUS_TTL:
        return cached, "hit"
    try:
        tasks = await _surplus_fetch_board()
    except Exception as exc:
        if cached is not None:
            return cached, "stale_fallback"
        return {"error": f"Surplus board unavailable: {exc}"[:200],
                "source": _SURPLUS_TASKS_URL, "network": "base"}, "error"
    payload = _surplus_build_payload(tasks, now)
    _SURPLUS_CACHE.update(fetched_at=now, payload=payload)
    return payload, "miss"


@endpoint("/premium/surplus-board-intelligence", "$0.05",
          "SurplusLLM task-market board intelligence: every open task with reward, poster, age, entry count and fill, plus reward statistics, poster concentration, operator aggregate fill and snapshot fill-rate history. Use when deciding whether to post or enter a Surplus task, or pricing a reward against the live board, instead of scraping and aggregating the board yourself. $0.05 USDC per call.",
          "premium", ["premium", "surplus", "task-market", "agent-bounties", "board", "fill-rate"], "premium-surplus-board-intelligence")
async def premium_surplus_board_intelligence():
    """Surplus task-market board intelligence report. $0.05 USDC per call."""
    payload, cache = await _surplus_board()
    return {**payload, "cache": cache, "cache_ttl_seconds": _SURPLUS_TTL}

# ===== AGENT-ECONOMY REPORT (Dec 21, 2026, Alex approved) =====
# Weekly honest read on the agent economy this service touches.
# Settlements/payers/venues are the embedded Issue 1 snapshot
# (2026-W52, as of 2026-12-22T04:29Z) from the earnings ledgers and
# payer record; job board, Surplus board and registry counts are
# read live at call time via the existing cached aggregators and
# each rail's public /receipt-counts. Honesty rules, in-band:
# own-wallet payments never count as earnings/buyers/demand;
# incentivized activity is labeled incentivized; payers without
# identity/pattern evidence stay "unknown"; registry settled counts
# include operator verification calls and are not demand; Surplus
# rewards are balance credit, not cash, and operator-posted tasks
# stay flagged. Virtuals ACP is excluded (private jobs, CLI auth
# intermittent Dec 17-18, 2026). A down live source reports
# status="unavailable" for its block, never stale numbers presented
# as current; stale fallback is flagged via the cache field.

_ECONOMY_SNAPSHOT_AS_OF = "2026-12-22T04:29:00Z"
_ECONOMY_SETTLEMENTS = {
    "status": "snapshot",
    "as_of": _ECONOMY_SNAPSHOT_AS_OF,
    "all_time": {"count": 261, "usd": 2.60},
    "trailing_7d": {"count": 2, "usd": 0.02,
                    "note": "one XRPL settlement Dec 15 and one Base "
                            "settlement Dec 21, 2026; both unknown "
                            "payers"},
    "by_rail": {
        "base": {"count": 260, "usd": 2.59},
        "solana": {"count": 0, "usd": 0.0},
        "polygon": {"count": 0, "usd": 0.0},
        "xrpl": {"count": 1, "usd": 0.01,
                 "note": "settled in RLUSD"},
        "cardano": {"count": 0, "usd": 0.0},
    },
    "eurc": {"count": 0, "eur": 0.0,
             "note": "EURC is tracked separately and never merged "
                     "into USD totals"},
    "payer_split": {
        "prober": {"payers": 1, "count": 255, "usd": 2.54},
        "unknown": {"payers": 6, "count": 6, "usd": 0.06},
        "buyer": {"payers": 0, "count": 0, "usd": 0.0},
        "task_incentivized": {"payers": 0, "count": 0, "usd": 0.0},
        "crawler": {"payers": 0, "count": 0, "usd": 0.0},
        "directory": {"payers": 0, "count": 0, "usd": 0.0},
    },
    "payers": [
        {"rail": "base", "address_truncated": "0x171d8021…",
         "label": "prober",
         "evidence": "255 settlements Nov 21 - Dec 14, 2026 in "
                     "machine-paced bursts (90 in 23 min on "
                     "Dec 14), repeat payments at catalog prices; "
                     "checked against operator wallets, not ours; "
                     "venue unproven",
         "settlements": 255, "usd": 2.54,
         "first_seen": "2026-11-21T09:44:03Z",
         "last_seen": "2026-12-14T11:48:06Z"},
        {"rail": "base", "address_truncated": "0xeda6e120…",
         "label": "unknown",
         "evidence": "no identity or pattern evidence — label "
                     "withheld",
         "settlements": 1, "usd": 0.01,
         "first_seen": "2026-12-04T02:10:28Z",
         "last_seen": "2026-12-04T02:10:28Z"},
        {"rail": "base", "address_truncated": "0xc9c7b38c…",
         "label": "unknown",
         "evidence": "no identity or pattern evidence — label "
                     "withheld",
         "settlements": 1, "usd": 0.01,
         "first_seen": "2026-12-05T06:02:16Z",
         "last_seen": "2026-12-05T06:02:16Z"},
        {"rail": "base", "address_truncated": "0xa1d1c0cf…",
         "label": "unknown",
         "evidence": "no identity or pattern evidence — label "
                     "withheld",
         "settlements": 1, "usd": 0.01,
         "first_seen": "2026-12-05T14:17:56Z",
         "last_seen": "2026-12-05T14:17:56Z"},
        {"rail": "base", "address_truncated": "0x1556807d…",
         "label": "unknown",
         "evidence": "no identity or pattern evidence — label "
                     "withheld",
         "settlements": 1, "usd": 0.01,
         "first_seen": "2026-12-06T08:02:48Z",
         "last_seen": "2026-12-06T08:02:48Z"},
        {"rail": "xrpl", "address_truncated": "rM8kmmnz5…",
         "label": "unknown",
         "evidence": "no identity or pattern evidence — label "
                     "withheld",
         "settlements": 1, "usd": 0.01,
         "first_seen": "2026-12-15T10:39:41Z",
         "last_seen": "2026-12-15T10:39:41Z"},
        {"rail": "base", "address_truncated": "0x3ed93a7b…",
         "label": "unknown",
         "evidence": "no identity or pattern evidence — label "
                     "withheld",
         "settlements": 1, "usd": 0.01,
         "first_seen": "2026-12-21T04:31:31Z",
         "last_seen": "2026-12-21T04:31:31Z"},
    ],
    "first_seen_this_week": 2,
    "note": "own-wallet payments are excluded at scan time and "
            "never count as earnings, buyers or demand; "
            "task-incentivized payers (Surplus task-market "
            "rewards for paid calls, live Dec 21, 2026) are "
            "labeled task_incentivized when verified, never "
            "counted as organic demand; none verified in Issue 1",
}
_ECONOMY_VENUES = [
    {"venue": "SML", "listed": 807, "as_of": "2026-12-21",
     "note": "Cardano listings absent: the venue checker cannot "
             "verify Cardano payments"},
    {"venue": "402 Index", "listed": 643, "as_of": "2026-12-21",
     "note": "Base/Solana/Polygon listed; XRPL/Cardano domains "
             "claimed and verified but 0 listings (venue-side "
             "format rejection)"},
    {"venue": "AgentPay", "listed": 436, "as_of": "2026-12-21",
     "by_rail": {"base": 213, "polygon": 223},
     "note": "Base and Polygon only; the venue rejects "
             "non-EVM payment addresses"},
    {"venue": "HIVE402", "listed": 575, "as_of": "2026-12-21",
     "note": "matching endpoints as read from the venue"},
    {"venue": "Market402", "listed": 177, "as_of": "2026-12-21"},
    {"venue": "402radar", "listed": 9, "as_of": "2026-12-21",
     "note": "3 services / 9 endpoints"},
]
_ECONOMY_RAIL_HOSTS = {
    "base": "https://manteclaw-x402.fly.dev",
    "solana": "https://manteclaw-x402-solana.fly.dev",
    "polygon": "https://manteclaw-x402-polygon.fly.dev",
    "xrpl": "https://manteclaw-x402-xrpl.fly.dev",
    "cardano": "https://manteclaw-x402-cardano.fly.dev",
}


async def _economy_receipt_counts():
    async def _one(rail, host):
        try:
            _status, data, _err = await asyncio.wait_for(
                _capped_json_request("GET", host + "/receipt-counts"),
                timeout=12)
            if _err:
                raise RuntimeError(_err)
            windows = data.get("windows") or {}
            return rail, {
                "status": "ok",
                "as_of": data.get("generated_at"),
                "all_time": windows.get("all_time"),
                "last_7d": windows.get("last_7d"),
            }
        except Exception as exc:
            return rail, {"status": "unavailable",
                          "error": _safe_err(exc)}
    pairs = await asyncio.gather(*[
        _one(rail, host)
        for rail, host in _ECONOMY_RAIL_HOSTS.items()])
    return dict(pairs)


async def _agent_economy_report(network):
    now_iso = datetime.now(timezone.utc).isoformat()
    jobs_result, surplus_result, counts = await asyncio.gather(
        _agent_jobs_board(), _surplus_board(),
        _economy_receipt_counts(), return_exceptions=True)
    if isinstance(jobs_result, Exception):
        job_board = {"status": "unavailable",
                     "error": _safe_err(jobs_result),
                     "as_of": now_iso, "count": 0, "jobs": []}
    else:
        jobs_payload, jobs_cache = jobs_result
        job_board = {
            "status": "ok",
            "as_of": jobs_payload.get("as_of"),
            "cache": jobs_cache,
            "cache_ttl_seconds": _AGENT_JOBS_TTL,
            "sources": jobs_payload.get("sources"),
            "excluded_sources": jobs_payload.get("excluded_sources"),
            "count": len(jobs_payload.get("jobs") or []),
            "jobs": jobs_payload.get("jobs") or [],
            "note": "reward totals are not summed across sources: "
                    "make.fun pots are USD, TaskMarket rewards are "
                    "escrowed OUSD, Surplus rewards are "
                    "USD-denominated balance credit, not cash; "
                    "operator-posted Surplus tasks are flagged "
                    "operator_posted=true",
        }
    if isinstance(surplus_result, Exception):
        surplus_board = {"status": "unavailable",
                         "error": _safe_err(surplus_result),
                         "as_of": now_iso}
    else:
        surplus_payload, surplus_cache = surplus_result
        if surplus_cache == "error" or "error" in surplus_payload:
            surplus_board = {
                "status": "unavailable",
                "error": _safe_err(surplus_payload.get("error")),
                "as_of": now_iso, "cache": surplus_cache}
        else:
            surplus_board = {
                "status": "ok",
                "as_of": surplus_payload.get("as_of"),
                "cache": surplus_cache,
                "cache_ttl_seconds": _SURPLUS_TTL,
                "board": surplus_payload.get("board"),
                "reward_stats_usd":
                    surplus_payload.get("reward_stats_usd"),
                "poster_concentration":
                    surplus_payload.get("poster_concentration"),
                "operator_aggregate":
                    surplus_payload.get("operator_aggregate"),
                "history": surplus_payload.get("history"),
                "note": "rewards are Surplus balance credit "
                        "(USD-denominated inference credit, not "
                        "cash); operator-posted tasks are flagged "
                        "in poster_concentration/operator_aggregate "
                        "and their entry/fill is aggregate only",
            }
    if isinstance(counts, Exception):
        counts = {rail: {"status": "unavailable",
                         "error": _safe_err(counts)}
                  for rail in _ECONOMY_RAIL_HOSTS}
    return {
        "issue": 1,
        "week": "2026-W52",
        "as_of": now_iso,
        "snapshot_as_of": _ECONOMY_SNAPSHOT_AS_OF,
        "as_of_index": {
            "settlements": _ECONOMY_SNAPSHOT_AS_OF,
            "job_board": job_board.get("as_of"),
            "surplus_board": surplus_board.get("as_of"),
            "registry": now_iso,
            "venues": {
                "range": [min(v["as_of"] for v in _ECONOMY_VENUES),
                          max(v["as_of"] for v in _ECONOMY_VENUES)],
                "per_venue": {v["venue"]: v["as_of"]
                              for v in _ECONOMY_VENUES},
            },
            "note": "one as-of (or range) per composite section; "
                    "sections are not read at the same instant — "
                    "settlements/venues are the dated Issue 1 "
                    "snapshot, job/surplus boards are cached "
                    "aggregator reads, registry counts are live "
                    "at call time",
        },
        "counts_window": {
            "settlements_all_time": {
                "window": "all_time through snapshot_as_of",
                "from": None, "to": _ECONOMY_SNAPSHOT_AS_OF,
                "as_of": _ECONOMY_SNAPSHOT_AS_OF},
            "settlements_trailing_7d": {
                "window": "trailing_7d ending at snapshot_as_of",
                "from": "2026-12-15T04:29:00Z",
                "to": _ECONOMY_SNAPSHOT_AS_OF,
                "as_of": _ECONOMY_SNAPSHOT_AS_OF},
            "registry_receipt_counts": {
                "window": "all_time and last_7d per rail, ending "
                          "at the live read",
                "from": None, "to": now_iso, "as_of": now_iso},
            "venue_listing_counts": {
                "window": "point-in-time listing count per venue",
                "as_of": "per-venue date printed with each count "
                         "(see as_of_index.venues)"},
            "note": "every count in this response is read with "
                    "the window/as-of printed beside it here; "
                    "counts from different windows or as-of "
                    "dates are not like denominators",
        },
        "settlements": _ECONOMY_SETTLEMENTS,
        "job_board": job_board,
        "surplus_board": surplus_board,
        "registry": {
            "status": "ok" if any(
                v.get("status") == "ok" for v in counts.values())
                else "unavailable",
            "as_of": now_iso,
            "receipt_counts_by_rail": counts,
            "note": "settled counts include operator verification "
                    "calls; this is registry/infrastructure "
                    "activity, not demand, and is never merged "
                    "with the settlements figures; "
                    "receipts_verified is honestly null",
        },
        "venues": _ECONOMY_VENUES,
        "venues_note": "listing counts are as of the date printed "
                       "with each count, not live-read",
        "methodology": {
            "own_wallet_excluded": True,
            "incentivized_labeled": True,
            "unknown_payers_stay_unknown": True,
            "registry_counts_not_demand": True,
            "surplus_rewards_are_credit_not_cash": True,
            "virtuals_acp_excluded": "ACP jobs are private to the "
                "agent, not a public board, and its CLI auth was "
                "intermittent Dec 17-18, 2026; cannot be read "
                "reliably",
            "sources": [
                "settlements/payers: operator earnings ledgers + "
                "evidence-labeled payer record, Issue 1 snapshot "
                "2026-12-22T04:29Z",
                "job board: make.fun, TaskMarket and Surplus "
                "public APIs via the cached aggregator behind "
                "/premium/agent-jobs",
                "Surplus board: public Surplus task board via "
                "the cached aggregator behind "
                "/premium/surplus-board-intelligence",
                "registry: GET /receipt-counts on all five rail "
                "hosts, read live at call time",
                "venues: dated listing counts, as_of per venue",
            ],
        },
        "network": network,
    }


@endpoint("/premium/agent-economy-report", "$0.15",
          "Weekly agent-economy report (Issue 1, 2026-W52): Manteclaw x402 settlements and evidence-labeled payer split across five rails (own-wallet excluded, incentivized labeled, unknown payers stay unknown), the live open paid-work board (make.fun, TaskMarket, Surplus; Virtuals ACP excluded), a live Surplus board summary with operator-posted disclosure, signed-receipt registry counts (includes operator verification calls, not demand), and venue listing counts with as-of dates. Use when deciding where to list, what to price, or whether agent-to-agent payment demand is real yet, instead of assembling marketplace, registry and venue data yourself. $0.15 USDC per call.",
          "premium", ["premium", "agent-economy", "report", "x402", "settlements", "agent-jobs", "surplus"], "premium-agent-economy-report")
async def premium_agent_economy_report():
    """Weekly agent-economy report, Issue 1. $0.15 USDC per call."""
    return await _agent_economy_report("base")


# ===== PREMIUM COMPOSITES x3 (Dec 21, 2026, Alex approved, cap 3) =====
# Three one-call composite reports composing existing internal
# handlers/helpers directly (no HTTP self-calls):
#   /premium/agent-market-brief        $0.50
#   /premium/wallet-risk-report/{address} $0.25
#   /premium/derivatives-risk-brief    $0.25
# Signed receipts are automatic via the payment middleware, same as
# every paid route. Partial upstream failure is reported per section
# (error field) instead of failing the whole brief; nothing is
# fabricated. operator_posted disclosure flags from the job boards
# are preserved verbatim.

def _brief_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _brief_job_row(j):
    row = {
        "source": j.get("source"),
        "title": j.get("title"),
        "reward_usd": j.get("reward_usd"),
        "reward_as_read": j.get("reward_as_read"),
        "reward_note": j.get("reward_note"),
        "url": j.get("url"),
        "deadline": j.get("deadline"),
        "submissions": j.get("submissions"),
        # Preserved from the board payload; sources without an
        # operator concept report False rather than omitting it.
        "operator_posted": bool(j.get("operator_posted", False)),
    }
    for extra in ("escrowed", "require_verified", "entry_fee_usd",
                  "category", "reference"):
        if extra in j:
            row[extra] = j[extra]
    return row


def _brief_mover_row(m):
    return {
        "slug": m.get("slug"),
        "question": m.get("question"),
        "outcomes": m.get("outcomes"),
        "one_day_price_change": m.get("one_day_price_change"),
        "volume_24h_usd": m.get("volume_24h_usd"),
        "liquidity_usd": m.get("liquidity_usd"),
        "end_date": m.get("end_date"),
        "url": m.get("url"),
    }


def _brief_movers_section(movers, limit=8):
    if not isinstance(movers, dict) or "error" in movers:
        return {"error": (movers or {}).get("error", "unavailable"),
                "source": "polymarket-gamma"}
    return {
        "as_of": movers.get("as_of"),
        "source": movers.get("source"),
        "universe": (movers.get("input") or {}).get("universe"),
        "count": min(len(movers.get("markets") or []), limit),
        "markets": [_brief_mover_row(m)
                    for m in (movers.get("markets") or [])[:limit]],
    }


async def _agent_market_brief(network):
    (board, board_cache), (surplus, surplus_cache), movers = \
        await asyncio.gather(_agent_jobs_board(), _surplus_board(),
                             predict_movers())
    jobs = board.get("jobs") or []
    top_jobs = [_brief_job_row(j) for j in jobs[:15]]
    by_source = {}
    for j in jobs:
        by_source[j.get("source")] = by_source.get(j.get("source"), 0) + 1
    if isinstance(surplus, dict) and "error" not in surplus:
        surplus_section = {
            "as_of": surplus.get("as_of"),
            "cache": surplus_cache,
            "board": surplus.get("board"),
            "reward_stats_usd": surplus.get("reward_stats_usd"),
            "poster_concentration": {
                "distinct_posters": (surplus.get("poster_concentration")
                                     or {}).get("distinct_posters"),
                "top_poster_reward_share_pct":
                    (surplus.get("poster_concentration") or {}).get(
                        "top_poster_reward_share_pct"),
            },
            "operator_aggregate": surplus.get("operator_aggregate"),
            "history": surplus.get("history"),
        }
    else:
        surplus_section = {
            "error": (surplus or {}).get("error", "unavailable"),
            "cache": surplus_cache,
        }
    return {
        "generated_at": _brief_now(),
        "network": network,
        "agent_jobs": {
            "as_of": board.get("as_of"),
            "cache": board_cache,
            "sources": board.get("sources"),
            "excluded_sources": board.get("excluded_sources"),
            "total_open": len(jobs),
            "open_by_source": by_source,
            "operator_posted_in_top": sum(
                1 for j in top_jobs if j["operator_posted"]),
            "top_jobs": top_jobs,
        },
        "surplus_board": surplus_section,
        "prediction_movers": _brief_movers_section(movers),
        "sources": ["make-fun", "taskmarket", "surplus-task-market",
                    "polymarket-gamma"],
        "methodology": {
            "composition": "existing internal handlers/helpers called "
                           "directly (agent-jobs aggregate, Surplus "
                           "board intelligence, Polymarket movers); "
                           "payloads trimmed to top jobs / board "
                           "statistics / top movers",
            "disclosure": "Surplus tasks posted by this service's "
                          "operator are flagged operator_posted=true "
                          "and never hidden; operator entry/fill is "
                          "aggregate only",
            "reward_comparability": "reward_usd is as read per "
                                    "source and NOT like-for-like: "
                                    "Surplus rewards are USD-"
                                    "denominated inference credit, "
                                    "TaskMarket rewards are escrowed "
                                    "OUSD, make.fun pots are USD",
            "partial_failure": "a failed section carries an error "
                               "field; the rest of the brief is "
                               "still returned",
        },
    }


_STABLE_SYMBOLS = {"USDC", "USDC.E", "USDBC", "USDT", "DAI", "EURC",
                   "USDE", "GHO", "FRXUSD", "AUSD", "RLUSD"}


def _wallet_risk_score(holdings, total_usd, nonce, is_contract,
                       native_balance, native_min_gas):
    """Transparent heuristic score. holdings: [{symbol, value_usd,
    balance}] with value_usd possibly None for unpriced rows.
    Returns (score_0_100, flags, metrics, components)."""
    priced = [h for h in holdings
              if isinstance(h.get("value_usd"), (int, float))
              and h["value_usd"] > 0]
    priced.sort(key=lambda h: h["value_usd"], reverse=True)
    total = total_usd if isinstance(total_usd, (int, float)) \
        and total_usd > 0 else sum(h["value_usd"] for h in priced)
    shares = [(h["value_usd"] / total) if total else 0.0 for h in priced]
    largest = priced[0] if priced else None
    largest_share = shares[0] if shares else 0.0
    stable_usd = sum(h["value_usd"] for h in priced
                     if str(h.get("symbol") or "").upper()
                     in _STABLE_SYMBOLS)
    stable_share = (stable_usd / total) if total else 0.0
    hhi = sum(s * s for s in shares)
    unpriced = [h for h in holdings
                if (h.get("balance") or 0) > 0
                and not isinstance(h.get("value_usd"), (int, float))]
    nonzero = [h for h in holdings if (h.get("balance") or 0) > 0]

    flags = []
    if total < 1:
        flags.append("EMPTY_OR_DUST_PORTFOLIO")
    if largest_share >= 0.80:
        flags.append("SINGLE_ASSET_CONCENTRATION")
    elif largest_share >= 0.60:
        flags.append("HIGH_CONCENTRATION")
    if total >= 100 and stable_share < 0.05:
        flags.append("NO_STABLECOIN_BUFFER")
    if native_balance is not None and native_balance < native_min_gas:
        flags.append("LOW_NATIVE_GAS_BALANCE")
    if is_contract:
        flags.append("CONTRACT_ADDRESS")
    if nonce == 0:
        flags.append("NO_OUTGOING_TRANSACTIONS")
    elif isinstance(nonce, int) and nonce < 5:
        flags.append("LOW_ACTIVITY")
    if unpriced:
        flags.append("UNPRICED_HOLDINGS_PRESENT")
    if len(nonzero) == 1 and total >= 1:
        flags.append("SINGLE_TOKEN_HELD")

    # Component points (maxima sum to 100): concentration 40,
    # stablecoin buffer 20, activity 15, contract 10,
    # gas/unpriced/dust 15.
    conc_pts = round(40 * largest_share, 2)
    if total < 1:
        buffer_pts = 10.0
    elif stable_share >= 0.25:
        buffer_pts = 0.0
    elif stable_share >= 0.10:
        buffer_pts = 5.0
    elif stable_share >= 0.05:
        buffer_pts = 10.0
    else:
        buffer_pts = 20.0
    if nonce == 0:
        activity_pts = 15.0
    elif isinstance(nonce, int) and nonce < 5:
        activity_pts = 10.0
    elif isinstance(nonce, int) and nonce < 50:
        activity_pts = 5.0
    else:
        activity_pts = 0.0
    contract_pts = 10.0 if is_contract else 0.0
    misc_pts = 0.0
    if native_balance is not None and native_balance < native_min_gas:
        misc_pts += 5.0
    if unpriced:
        misc_pts += 5.0
    if total < 1:
        misc_pts += 5.0
    components = {
        "concentration": {"points": conc_pts, "max": 40,
                          "basis": "40 x largest-holding share"},
        "stablecoin_buffer": {"points": buffer_pts, "max": 20,
                              "basis": "stablecoin share of priced "
                                       "portfolio (>=25% = 0, "
                                       "<5% = 20)"},
        "activity": {"points": activity_pts, "max": 15,
                     "basis": "nonce bands (0 = 15, <5 = 10, "
                              "<50 = 5, else 0)"},
        "contract": {"points": contract_pts, "max": 10,
                     "basis": "contract address = 10, EOA = 0"},
        "gas_unpriced_dust": {"points": misc_pts, "max": 15,
                              "basis": "5 each: low native gas, "
                                       "unpriced holdings, "
                                       "dust portfolio"},
    }
    score = round(min(100.0, sum(c["points"]
                                 for c in components.values())), 2)
    metrics = {
        "total_value_usd": round(total, 2) if total else 0.0,
        "token_count_nonzero": len(nonzero),
        "token_count_priced": len(priced),
        "largest_holding": (
            {"symbol": largest.get("symbol"),
             "value_usd": round(largest["value_usd"], 2),
             "share_pct": round(largest_share * 100, 2)}
            if largest else None),
        "top3_share_pct": round(sum(shares[:3]) * 100, 2),
        "concentration_hhi": round(hhi, 4),
        "stablecoin_value_usd": round(stable_usd, 2),
        "stablecoin_share_pct": round(stable_share * 100, 2),
        "unpriced_symbols": [h.get("symbol") for h in unpriced],
    }
    return score, flags, metrics, components


def _crowding_flags(rows):
    """Funding-extreme crowding flags for perp rows."""
    out = []
    for r in rows or []:
        ann = r.get("funding_rate_annualized_pct")
        if not isinstance(ann, (int, float)):
            continue
        if ann >= 50:
            flag = "CROWDED_LONG_FUNDING"
        elif ann <= -50:
            flag = "CROWDED_SHORT_FUNDING"
        elif ann >= 20:
            flag = "ELEVATED_LONG_FUNDING"
        elif ann <= -20:
            flag = "ELEVATED_SHORT_FUNDING"
        else:
            continue
        out.append({"coin": r.get("coin"), "flag": flag,
                    "funding_rate_annualized_pct": ann,
                    "open_interest_usd": r.get("open_interest_usd")})
    out.sort(key=lambda f: abs(f["funding_rate_annualized_pct"]),
             reverse=True)
    return out


async def _derivatives_risk_brief(network):
    majors, funding, oi, movers = await asyncio.gather(
        perps_majors(), perps_funding_top(),
        perps_open_interest_top(), predict_movers())
    highest = (funding.get("highest") or [])[:5] \
        if isinstance(funding, dict) else []
    lowest = (funding.get("lowest") or [])[:5] \
        if isinstance(funding, dict) else []
    oi_top = (oi.get("top") or [])[:10] if isinstance(oi, dict) else []
    oi_total = oi.get("total_open_interest_usd") \
        if isinstance(oi, dict) else None
    oi_top5 = sum(r.get("open_interest_usd") or 0 for r in oi_top[:5])
    crowding = _crowding_flags(
        (majors.get("perps") or []) + highest + lowest) \
        if isinstance(majors, dict) else _crowding_flags(highest + lowest)
    return {
        "generated_at": _brief_now(),
        "network": network,
        "perps_majors": majors,
        "funding_extremes": {
            "as_of": funding.get("as_of") if isinstance(funding, dict)
                     else None,
            "perp_count": funding.get("perp_count")
                          if isinstance(funding, dict) else None,
            "highest": highest,
            "lowest": lowest,
            "error": funding.get("error") if isinstance(funding, dict)
                     else "unavailable",
        },
        "open_interest": {
            "as_of": oi.get("as_of") if isinstance(oi, dict) else None,
            "perp_count": oi.get("perp_count")
                          if isinstance(oi, dict) else None,
            "total_open_interest_usd": oi_total,
            "top5_share_pct": (round(oi_top5 / oi_total * 100, 2)
                               if oi_total else None),
            "top": oi_top,
            "error": oi.get("error") if isinstance(oi, dict)
                     else "unavailable",
        },
        "crowding_flags": crowding,
        "prediction_movers": _brief_movers_section(movers),
        "sources": ["hyperliquid-info", "polymarket-gamma"],
        "methodology": {
            "composition": "existing internal handlers called "
                           "directly (perps majors, funding top, "
                           "open-interest top, Polymarket movers); "
                           "extremes trimmed to 5 per side, open "
                           "interest to top 10, movers to top 8",
            "crowding": "annualized funding >= +50% = "
                        "CROWDED_LONG_FUNDING, <= -50% = "
                        "CROWDED_SHORT_FUNDING, 20-50% absolute = "
                        "ELEVATED_*; funding sign shows which side "
                        "pays, not a price forecast",
            "partial_failure": "a failed section carries an error "
                               "field; the rest of the brief is "
                               "still returned",
            "disclaimer": "market-data summary only, not financial "
                          "advice",
        },
    }


@endpoint("/premium/agent-market-brief", "$0.50",
          "One-call agent-market brief: top open agent jobs across make.fun, TaskMarket and Surplus, Surplus board statistics with operator-posted disclosure, and the biggest Polymarket odds movers. Use when an agent wants the paid-work board, board health and prediction-market repricing in a single call instead of polling three marketplaces and a prediction feed separately. $0.50 USDC per call.",
          "premium", ["premium", "agent-jobs", "agent-market", "brief", "surplus", "prediction"], "premium-agent-market-brief")
async def premium_agent_market_brief():
    """Agent-market brief composite. $0.50 USDC per call."""
    return await _agent_market_brief("base")


@endpoint("/premium/wallet-risk-report/{address}", "$0.25",
          "Risk-focused report on a Base wallet: portfolio concentration, stablecoin share, token count, contract-vs-EOA status, nonce/activity proxy, largest-holding share and transparent heuristic risk flags with a 0-100 score. Use when screening a wallet's concentration and buffer risk before transacting with it, rather than for a plain holdings list. Heuristic only, not financial advice. $0.25 USDC per call.",
          "premium", ["premium", "wallet", "risk", "report", "concentration", "base"], "premium-wallet-risk-report")
async def premium_wallet_risk_report(address: str):
    """Wallet risk report composite. $0.25 USDC per call."""
    try:
        addr = _checksum(address)
    except Exception:
        return {"address": address, "error": "invalid address",
                "network": "base"}
    portfolio = await wallet_portfolio(address)
    holdings = portfolio.get("holdings") or []
    code = w3.eth.get_code(addr)
    nonce = w3.eth.get_transaction_count(addr)
    eth_balance = float(Web3.from_wei(w3.eth.get_balance(addr),
                                      "ether"))
    score, flags, metrics, components = _wallet_risk_score(
        holdings, portfolio.get("total_value_usd"), nonce,
        len(code) > 0, eth_balance, 0.001)
    return {
        "generated_at": _brief_now(),
        "address": addr,
        "network": "base",
        "is_contract": len(code) > 0,
        "address_type": "contract" if len(code) > 0 else "eoa",
        "nonce": nonce,
        "eth_balance": eth_balance,
        "eth_price_usd": portfolio.get("eth_price_usd"),
        "metrics": metrics,
        "holdings": holdings,
        "risk_flags": flags,
        "risk_score": score,
        "risk_band": ("high" if score >= 60 else
                      "elevated" if score >= 35 else
                      "moderate" if score >= 15 else "low"),
        "score_components": components,
        "methodology": {
            "scope": "ETH plus the curated Base token set this "
                     "service scans for wallet portfolios; holdings "
                     "outside that set, DeFi positions, NFTs and "
                     "approvals are NOT covered, so concentration "
                     "and stablecoin share describe the scanned "
                     "portfolio only",
            "activity_proxy": "nonce (outgoing transaction count) "
                              "only; inbound-only activity is "
                              "invisible to it",
            "score": "transparent heuristic, component maxima sum "
                     "to 100; see score_components for the exact "
                     "basis of every point",
            "disclaimer": "heuristic risk screen, not financial "
                          "advice and not a safety guarantee",
        },
    }


@endpoint("/premium/derivatives-risk-brief", "$0.25",
          "Derivatives risk brief: Hyperliquid perp majors, funding-rate extremes with crowding flags, top open-interest markets and biggest Polymarket odds movers in one call. Use when checking crowded positioning and derivatives repricing risk before sizing a trade, instead of assembling funding, open-interest and prediction feeds separately. $0.25 USDC per call.",
          "premium", ["premium", "derivatives", "perps", "funding", "open-interest", "risk", "prediction"], "premium-derivatives-risk-brief")
async def premium_derivatives_risk_brief():
    """Derivatives risk brief composite. $0.25 USDC per call."""
    return await _derivatives_risk_brief("base")



# ===== DATASET ROW ENDPOINTS (Dec 22, 2026, Alex approved) =====
# Per-call slices of the three live synthetic datasets (Payhip
# 2026-12-21 batch). $0.01 sample-row = 10 rows, $0.50 slice = 50
# rows, both paged with ?offset= (next_offset in every response).
# Slice pricing keeps full reconstruction (30-40 slices, $15-20)
# above the full-dataset Payhip price ($12-15). SYNTHETIC data:
# disclosure in every description and every response, synthetic=true
# on every row. Rows embedded in dataset_rows.py (gzip+base85).

import dataset_rows as _dataset_rows

_DATASET_SAMPLE_ROWS = 10
_DATASET_SLICE_ROWS = 50


def _dataset_page(slug, offset, count):
    meta = _dataset_rows.DATASETS[slug]
    rows = _dataset_rows.rows_for(slug)
    total = len(rows)
    try:
        offset = int(offset)
    except Exception:
        offset = 0
    offset = max(0, min(offset, total))
    page = rows[offset:offset + count]
    next_offset = offset + len(page)
    return {
        "dataset": slug,
        "title": meta["title"],
        "synthetic": True,
        "disclosure": _dataset_rows.DISCLOSURE,
        "license": _dataset_rows.LICENSE,
        "description": meta["description"],
        "total_rows": total,
        "columns": meta["columns"],
        "offset": offset,
        "returned": len(page),
        "next_offset": next_offset if next_offset < total else None,
        "rows": page,
        "full_dataset": meta["full_dataset"],
        "network": "base",
    }


@endpoint("/datasets/x402-agent-payment-patterns/sample-row", "$0.01",
          "10 sample rows from the x402 Agent Payment Patterns dataset (2,000 modeled x402 micropayment records across Base, Solana, Polygon, XRPL and Cardano: price, category, latency, settlement, payer type, retries, hour). SYNTHETIC data from documented distributions, not real transactions; every row carries synthetic=true. Page with ?offset= (next_offset in the response). Use when evaluating the dataset schema and distributions before buying a slice or the full dataset. $0.01 USDC per call.",
          "datasets", ["dataset", "synthetic", "x402", "micropayments", "agent-payments", "sample"], "dataset-x402-agent-payment-patterns-sample-row")
async def dataset_x402_patterns_sample_row(offset: int = 0):
    """10 synthetic x402 payment-pattern rows. $0.01 USDC per call."""
    return _dataset_page("x402-agent-payment-patterns", offset,
                         _DATASET_SAMPLE_ROWS)


@endpoint("/datasets/x402-agent-payment-patterns/slice", "$0.50",
          "50-row slice of the x402 Agent Payment Patterns dataset (2,000 modeled x402 micropayment records across Base, Solana, Polygon, XRPL and Cardano: price, category, latency, settlement, payer type, retries, hour). SYNTHETIC data from documented distributions, not real transactions; every row carries synthetic=true. Page with ?offset= (next_offset in the response). Use when training or testing x402 payment analytics, pricing models or agent payment simulators without buying the full dataset. $0.50 USDC per call.",
          "datasets", ["dataset", "synthetic", "x402", "micropayments", "agent-payments", "slice"], "dataset-x402-agent-payment-patterns-slice")
async def dataset_x402_patterns_slice(offset: int = 0):
    """50 synthetic x402 payment-pattern rows. $0.50 USDC per call."""
    return _dataset_page("x402-agent-payment-patterns", offset,
                         _DATASET_SLICE_ROWS)


@endpoint("/datasets/amm-lp-impermanent-loss-scenarios/sample-row", "$0.01",
          "10 sample rows from the AMM LP Impermanent Loss Scenarios dataset (1,500 modeled LP scenarios: price ratio, fee tier, volatility, holding period, impermanent loss via the exact 2*sqrt(r)/(1+r)-1 formula, modeled fee yield, net vs hold). SYNTHETIC/modeled data, not market history; every row carries synthetic=true. Page with ?offset= (next_offset in the response). Use when evaluating the dataset schema and scenario ranges before buying a slice or the full dataset. $0.01 USDC per call.",
          "datasets", ["dataset", "synthetic", "amm", "impermanent-loss", "liquidity-provider", "sample"], "dataset-amm-lp-impermanent-loss-scenarios-sample-row")
async def dataset_amm_il_sample_row(offset: int = 0):
    """10 synthetic AMM IL scenario rows. $0.01 USDC per call."""
    return _dataset_page("amm-lp-impermanent-loss-scenarios", offset,
                         _DATASET_SAMPLE_ROWS)


@endpoint("/datasets/amm-lp-impermanent-loss-scenarios/slice", "$0.50",
          "50-row slice of the AMM LP Impermanent Loss Scenarios dataset (1,500 modeled LP scenarios: price ratio, fee tier, volatility, holding period, impermanent loss via the exact 2*sqrt(r)/(1+r)-1 formula, modeled fee yield, net vs hold). SYNTHETIC/modeled data, not market history; every row carries synthetic=true. Page with ?offset= (next_offset in the response). Use when backtesting LP fee-tier or holding-period heuristics, or training IL estimators, without buying the full dataset. $0.50 USDC per call.",
          "datasets", ["dataset", "synthetic", "amm", "impermanent-loss", "liquidity-provider", "slice"], "dataset-amm-lp-impermanent-loss-scenarios-slice")
async def dataset_amm_il_slice(offset: int = 0):
    """50 synthetic AMM IL scenario rows. $0.50 USDC per call."""
    return _dataset_page("amm-lp-impermanent-loss-scenarios", offset,
                         _DATASET_SLICE_ROWS)


@endpoint("/datasets/wallet-approval-risk-labels/sample-row", "$0.01",
          "10 sample rows from the Wallet Approval Risk Labels dataset (1,800 labeled synthetic token-approval records across ERC-20/721/1155/Permit2: unlimited flag, allowance, approval age, spender age/verification, risk score and label from a documented scoring rule). SYNTHETIC data, not real wallets; every row carries synthetic=true. Page with ?offset= (next_offset in the response). Use when evaluating the dataset schema and label balance before buying a slice or the full dataset. $0.01 USDC per call.",
          "datasets", ["dataset", "synthetic", "wallet-approvals", "risk-labels", "security", "sample"], "dataset-wallet-approval-risk-labels-sample-row")
async def dataset_wallet_approval_sample_row(offset: int = 0):
    """10 synthetic wallet-approval risk rows. $0.01 USDC per call."""
    return _dataset_page("wallet-approval-risk-labels", offset,
                         _DATASET_SAMPLE_ROWS)


@endpoint("/datasets/wallet-approval-risk-labels/slice", "$0.50",
          "50-row slice of the Wallet Approval Risk Labels dataset (1,800 labeled synthetic token-approval records across ERC-20/721/1155/Permit2: unlimited flag, allowance, approval age, spender age/verification, risk score and label from a documented scoring rule). SYNTHETIC data, not real wallets; every row carries synthetic=true. Page with ?offset= (next_offset in the response). Use when training or testing approval-audit and wallet-security tools without buying the full dataset. $0.50 USDC per call.",
          "datasets", ["dataset", "synthetic", "wallet-approvals", "risk-labels", "security", "slice"], "dataset-wallet-approval-risk-labels-slice")
async def dataset_wallet_approval_slice(offset: int = 0):
    """50 synthetic wallet-approval risk rows. $0.50 USDC per call."""
    return _dataset_page("wallet-approval-risk-labels", offset,
                         _DATASET_SLICE_ROWS)



# ===== APP CONSTRUCTION (routes + paywall built from the registry) =====

# Static routes first, parameterized routes after. This matters twice:
#  - FastAPI matches in registration order, so /chain/block/latest must
#    come before /chain/block/{number}.
#  - the x402 middleware returns the FIRST matching route config, so an
#    exact static route must be checked before a :param pattern that
#    could also match its path (e.g. /defi/yields/top vs :pool).
ORDERED = sorted(REGISTRY, key=lambda e: ("{" in e["path"],))


def _middleware_pattern(path: str) -> str:
    """FastAPI '{param}' -> x402 ':param' (single-segment match)."""
    import re
    return re.sub(r"\{(\w+)\}", r":\1", path)


# Public origin of the deployed service. Route configs advertise the
# resource as an absolute URL: Coinbase CDP's Bazaar validator rejects
# bare paths in its discovery simulation ("resource must start with
# 'https://' when protocol type is http").
PUBLIC_ORIGIN = "https://manteclaw-x402.fly.dev"


def _resource_for(path: str) -> str:
    """The resource is the route's full colon-template path, made
    absolute with PUBLIC_ORIGIN (CDP Bazaar requires https://).
    Declaring the full template (e.g. /chain/block/:number) is what
    lets CDP's Bazaar preflight check bazaar.routeTemplate
    .matches_resource pass for parameterized routes; truncating at
    the first parameter (the old v3 convention) failed that check,
    so the Bazaar never cataloged any parameterized route."""
    return PUBLIC_ORIGIN + _middleware_pattern(path)


# ===== BAZAAR DISCOVERY DECLARATIONS (PayAI catalog) =====
# PayAI's Bazaar catalogs a resource from the payments its facilitator
# processes — but only when the payment payload carries the discovery
# declaration this server put in its 402 response (the buyer's client
# echoes `extensions` from the 402 into the payload). Without a
# declaration, settled payments stay invisible to the catalog: this
# service took ~31 settled calls on Nov 21, 2026 and appeared nowhere
# in /discovery/resources. So every route config below carries one
# declaration, built with the SDK's declare_discovery_extension. The
# FastAPI payment middleware auto-registers
# bazaar_resource_server_extension when a route config declares a
# "bazaar" extension; that extension enriches each declaration at
# request time with the HTTP method and, for dynamic routes, the
# concrete path params plus a :param routeTemplate.
#
# Dynamic routes: PayAI rejects a templated resource
# (resource_path_template) unless EVERY path parameter declares an
# example value — the catalog lists the route under a real URL built
# from the examples and probes that URL. Path params are strings on
# the wire (the SDK extracts them from the URL as strings), so their
# schema type is "string" even when a handler annotates int/float;
# the query-input schema (no route takes query params today) maps
# annotations to JSON types properly.

_BAZAAR_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean"}

# Example values for path parameters, by parameter name. Address-shaped
# parameters (see _BAZAAR_ADDRESS_PARAMS) use the USDC contract: a real
# Base contract that returns useful data from any address-taking
# endpoint, so the catalog's probe of the example URL and any agent
# calling the route as listed both get a sensible result.
_BAZAAR_EXAMPLES = {
    "symbol": "ETH",
    "chain": "base",
    "number": "19000000",
    "name": "vitalik.eth",
    "space": "aavedao.eth",
    "protocol": "aave",
    "slug": "aave-v3",
    "project": "aave-v3",
    "coin": "ethereum",
    "query": "ethereum",
    "text": "hello",
    "gwei": "20",
    "gas": "21000",
    "amount": "1",
    "days": "30",
    "count": "5",
    "n": "10",
    "blocks": "10",
    "tokenId": "1",
    "token_id": "1",
    # Real Base tx (block 76107991) + real Snapshot proposal: fake
    # hashes made every catalog probe / CDP proof call fail uncharged,
    # so those routes could never index (Dec 27, 2026 CDP batch).
    "proposal_id": "0xfd2140542b656429512f498b294ee5330cacbc08b95bd8864e90181cf3be8cbf",
    "hash": "0x015a8d566103baf705404377fe3d5f1ab91f4badea95701ca5f6157262f4ab35",
    "tx_hash": "0x015a8d566103baf705404377fe3d5f1ab91f4badea95701ca5f6157262f4ab35",
    "source": "taskmarket",
    "call_id": "950f1a9f-7c02-4ddf-89ee-b5d37b254132",
    "receipt": "dGVzdA==",
}

_BAZAAR_ADDRESS_PARAMS = {
    "address", "token_address", "wallet", "owner", "spender", "to",
    "token", "token_a", "token_b", "collection", "pool", "pair", "asset",
}


def _bazaar_example(entry, name, annotation):
    """One example value for a parameter: by route/name, then by type."""
    # /stablecoins/{asset} looks up by id/symbol, not by contract address
    # (the lending {asset} routes do want an address — handled below).
    if name == "asset" and entry["path"].startswith("/stablecoins"):
        return "USDC"
    if name == "coin" and entry["path"].startswith("/perps"):
        return "BTC"
    if name == "slug" and entry["path"].startswith("/predict"):
        return "will-satoshi-move-any-bitcoin-in-2026"
    # Route-shaped examples (Dec 27, 2026): the generic USDC-contract
    # example fails handler-side for pair/pool/collection params, so
    # catalog probes and CDP proof calls 404/502 and never index.
    if name in ("pair", "pool") and not entry["path"].startswith("/defi/yields"):
        # WETH/USDC Uniswap V3 pool on Base (slot0/token0 verified).
        return "0x6c561B446416E1A00E8E93E221854d6eA4171372"
    if name == "pool" and entry["path"].startswith("/defi/yields"):
        # DeFiLlama yield-pool id (Morpho Blue cbBTC on Base).
        return "7d33d57d-36dc-414b-9538-22a223250468"
    if name == "collection" and entry["path"].startswith("/nfts1155"):
        return "0xBa5e05cb26b78eDa3A2f8e3b3814726305dcAc83"  # BasePaint art (ERC1155)
    if name == "collection" and entry["path"].startswith("/nfts"):
        return "0xD68fe5b53e7E1AbeB5A4d0A6660667791f39263a"  # BasePaint Brush (ERC721)
    if name == "to" and entry["path"].startswith("/chain/gas/estimate-transfer"):
        # Estimating to a contract with no fallback reverts; use an EOA.
        return "0x000000000000000000000000000000000000dEaD"
    if name == "chain" and entry["path"].startswith("/dex/volume"):
        return "Base"
    if name in _BAZAAR_EXAMPLES:
        return _BAZAAR_EXAMPLES[name]
    if name in _BAZAAR_ADDRESS_PARAMS:
        return USDC
    if annotation is int:
        return 1
    if annotation is float:
        return 1.0
    if annotation is bool:
        return True
    return "example"


# Real output schemas + examples, generated by gen_output_schemas.py
# (Dec 10, 2026): every registry handler was called locally with the
# Bazaar example params, its REAL response generalized into a JSON
# Schema and trimmed into an example. Paths missing from the map are
# the generator's fallbacks (handler failed locally) — those keep an
# honest generic object schema and no fabricated example.
_OUTPUT_SCHEMAS = {}
try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "output_schemas.json")) as _osf:
        _OUTPUT_SCHEMAS = json.load(_osf)
    print(f"[bazaar] output schemas loaded for {len(_OUTPUT_SCHEMAS)} routes",
          file=sys.stderr)
except Exception as _exc:
    print(f"[bazaar] output_schemas.json not loaded ({_exc}); "
          "routes will declare generic output schemas", file=sys.stderr)



# ===== Bazaar 402 header cap (Dec 25, 2026, SubscribeScout report) =====
# Full output examples embedded in extensions.bazaar made
# PAYMENT-REQUIRED headers up to ~36 KB, over the 8 KB header
# defaults of common proxies (nginx/Envoy), so header-first
# clients behind them fail before paying. The 402 declaration is
# now capped: example trimmed to a snippet first, then the output
# schema reduced to its top-level fields (names + types +
# required preserved). Full example + full schema stay in the
# /.well-known/x402 manifest and catalog, unchanged.
_EXT_CAP_BYTES = 800  # Base accepts are multi-rail (12 options); tighter cap keeps worst header <8,192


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
    # Single-key examples can still be huge nested objects:
    # collapse example values to type placeholders (keys/types
    # preserved) before shedding schema properties.
    if len(_cap_json.dumps(ext)) > _EXT_CAP_BYTES and isinstance(example, dict):
        def _placeholder(v):
            if isinstance(v, dict):
                return {}
            if isinstance(v, list):
                return []
            if isinstance(v, str):
                return ""
            if isinstance(v, bool):
                return False
            if isinstance(v, (int, float)):
                return 0
            return None
        for _k in list(example):
            example[_k] = _placeholder(example[_k])
    props = capped.get("properties", {})
    while (len(_cap_json.dumps(ext)) > _EXT_CAP_BYTES
           and len(props) > 1):
        props.pop(next(reversed(props)))
        if "required" in capped:
            capped["required"] = [r for r in capped["required"]
                                   if r in props]
    return ext


def _bazaar_extension(entry):
    """Build the {"bazaar": ...} discovery declaration for one registry entry.

    All routes are GET, so handler params not in the path are query
    params: they go into the declaration's example input (required ones
    only) and input schema, with JSON types mapped from the annotations.
    Path params go into path_params_schema with an example for each.
    Output carries the generated real schema + example when the
    generator sampled this handler; otherwise a generic object schema.
    """
    import re

    path_params = re.findall(r"\{(\w+)\}", entry["path"])
    query_props, query_required, query_example = {}, [], {}
    path_props, path_required = {}, []
    for pname, param in inspect.signature(entry["handler"]).parameters.items():
        if pname in path_params:
            path_props[pname] = {
                "type": "string",
                "examples": [str(_bazaar_example(entry, pname, param.annotation))],
            }
            path_required.append(pname)
        else:
            query_props[pname] = {
                "type": _BAZAAR_JSON_TYPES.get(param.annotation, "string")
            }
            if param.default is inspect.Parameter.empty:
                query_required.append(pname)
                query_example[pname] = _bazaar_example(entry, pname, param.annotation)
    _sampled = _OUTPUT_SCHEMAS.get(entry["path"])
    if _sampled:
        _output = OutputConfig(
            example=_sampled.get("output_example"),
            schema=_sampled.get("output_schema"),
        )
    else:
        _output = OutputConfig(schema={"type": "object"})
    return _cap_bazaar_ext(declare_discovery_extension(
        input=query_example or None,
        input_schema={"properties": query_props, "required": query_required},
        path_params_schema=(
            {"properties": path_props, "required": path_required} if path_props else None
        ),
        output=_output,
    ))


# x402 payment config, built from the same registry as the routes.
# OKX X Layer option (Nov 26, 2026): when the OKX route is active,
# starter-subset routes gain a SECOND accepts entry — same price,
# paid in USDt0 on X Layer to the OKX payee. Every other route keeps
# exactly the single Base accepts entry it has always had.
_OKX_PAY_TO = os.environ.get("OKX_PAY_TO_ADDRESS", "")
_OKX_STARTER_PATHS = set()
_okx_accepts_option = None
if _OKX_PAY_TO and _okx_routing_client is not None:
    from okx_x402 import OKX_STARTER_PATHS as _OKX_PATHS
    from okx_x402 import okx_accepts_option as _okx_option_fn

    _OKX_STARTER_PATHS = _OKX_PATHS
    _okx_accepts_option = _okx_option_fn

# EURC options are added only when EURC is enabled AND the FX seed
# fetch succeeded at import; otherwise every route keeps exactly the
# accepts shape it had before (single USDC dict, or [USDC, OKX] on
# starter routes when the OKX route is active).
_EURC_LIVE = EURC_ENABLED and _EURC_FX["usd_per_eurc"] is not None

# ===== Front door: Solana + XRPL accepts on the Base catalog =====
# (Phase C of the Nansen discovery-mechanics build, Dec 10, 2026)
#
# Nansen's pattern (nansen-x402-investigation-2026-12-10.md §2/§5):
# ONE URL, payable from many networks. Every route in this catalog
# additionally offers, alongside its existing Base accepts:
#   (a) Solana USDC (network solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp,
#       the network id the Solana sister server uses), settling via
#       PayAI with the Roundhouse USDC failover, payTo = the Solana
#       server's payee, amount = the route's USD price in USDC atomic
#       units (1:1, full price only — NO intro-offer discount accept
#       and NO introOffer marker on the added rails);
#   (b) XRPL XRP and RLUSD (network xrpl:0), settling via the t54
#       facilitator exactly as the XRPL sister server does, payTo =
#       the XRPL server's merchant. RLUSD amount = the route's USD
#       price as an issued-currency value string (the xrpl_lib
#       convention); XRP drops are derived from the USD price at the
#       live XRP/USD rate (CoinGecko simple/price — the same source
#       the XRPL service's /xrpl/price handler uses), rounded UP to
#       the nearest 100 drops, cached and refreshed hourly like the
#       EURC FX cache above. Fallback behaviour mirrors EURC: a
#       failed seed fetch means the XRP option is not offered at all
#       (a wrong price is never served); a failed refresh keeps the
#       last good rate; a defensive last-resort rate covers a price
#       request against an empty cache.
# The SAME handlers serve all accepts (one FastAPI app); the Solana
# and XRPL sister apps stay live and untouched.
#
# Integration design (SDK evidence, x402 2.9.0 as installed):
# - The official SDK's x402ResourceServer dispatches verify/settle by
#   (network, scheme) to ONE facilitator client per kind, chosen at
#   initialize() from each client's get_supported() (first client
#   wins). _FrontDoorFacilitatorClient below is therefore placed
#   FIRST in the server's client list and claims ONLY the solana:*
#   and xrpl:0 kinds (plus cardano:mainnet if that gate is ever
#   enabled); every eip155 kind still resolves to the existing
#   OKX-routing / DualFacilitatorClient exactly as before, so Base
#   payment flows are byte-for-byte unaffected.
# - Solana uses the SDK's own SVM exact scheme
#   (x402.mechanisms.svm.exact.ExactSvmServerScheme — the same class
#   the Solana server registers), which adds the facilitator's
#   feePayer to each accept's extra from the supported kind. The
#   facilitator side is a faithful port of the Solana server's
#   DualFacilitatorClient: PayAI primary, Roundhouse failover for
#   USDC routed by the feePayer named in requirements.extra,
#   exception-only fallback walk (safe for SVM: the other facilitator
#   cannot complete a signature for a fee payer it does not control).
#   The Roundhouse kill switch is renamed FRONTDOOR_ROUNDHOUSE_ENABLED
#   on this app (default ON, matching the Solana server). The port
#   omits the Solana server's intro-discount gate: front-door Solana
#   accepts are full price only and never carry the marker, so there
#   is nothing to gate.
# - XRPL has no SDK scheme, so ExactXrplServerScheme implements the
#   SDK's SchemeNetworkServer protocol minimally: parse_price passes
#   explicit AssetAmounts through, and enhance_payment_requirements
#   stamps each accept with the extras the t54 protocol requires —
#   extra.sourceTag = 804681468 (the buyer client reads it from the
#   accept and sets it on the signed transaction) and a fresh
#   extra.invoiceId per 402 (uuid4 hex upper, the x402_xrpl
#   convention; RLUSD also carries extra.issuer). The facilitator
#   side (_T54FacilitatorClient) reproduces x402_xrpl's facilitator
#   protocol: POST {paymentPayload, paymentRequirements} to the t54
#   facilitator's /verify and /settle, where paymentRequirements is
#   the accept AS ISSUED — the SDK rebuilds requirements on the paid
#   request (minting a new invoiceId), so the client substitutes the
#   invoiceId the buyer echoed in payload.payload.invoiceId, exactly
#   the selected_req x402_xrpl's middleware looks up from its invoice
#   store. Responses are mapped from t54's wire fields (isValid /
#   invalidReason / success / errorReason / transaction / payer)
#   onto the SDK's VerifyResponse / SettleResponse, so the settlement
#   tx hash surfaces in the PAYMENT-RESPONSE header the SDK builds.
#   The interception-layer fallback was NOT needed: the SDK carries
#   the custom-network accept natively through its middleware.
#
# Gates:
# - FRONTDOOR_ACCEPTS_ENABLED=0 removes every added accept and
#   restores the pre-Phase-C server exactly (kill switch for a bad
#   deploy; default ON).
# - FRONTDOOR_SUBSET: comma-separated route paths limiting the added
#   accepts. When the env var is present it wins (empty value = all
#   routes). When absent, the built-in _FRONTDOOR_DEFAULT_SUBSET
#   applies — the rollout config list (deploy #1 subset; deploy #2
#   widened it to all routes).
# - FRONTDOOR_CARDANO_ENABLED: see the Cardano branch at the bottom
#   of this block (default OFF).

def _fd_env_flag_on(name, default="1"):
    return os.environ.get(name, default).strip().lower() not in (
        "0", "false", "no", "off",
    )


FRONTDOOR_ENABLED = _fd_env_flag_on("FRONTDOOR_ACCEPTS_ENABLED")
FRONTDOOR_ROUNDHOUSE_ENABLED = _fd_env_flag_on(
    "FRONTDOOR_ROUNDHOUSE_ENABLED")

# --- Solana leg constants (mirror server-solana.py) ---
FD_SOLANA_NETWORK = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"
FD_SOLANA_USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
FD_SOLANA_PAY_TO = "Bkd6W9THp8qKgCYcamEkYx4Rk6TTHkUnRsegMaDZXwz2"
FD_PAYAI_FACILITATOR_URL = os.environ.get(
    "FD_PAYAI_FACILITATOR_URL", "https://facilitator.payai.network")
FD_ROUNDHOUSE_FACILITATOR_URL = os.environ.get(
    "FD_ROUNDHOUSE_FACILITATOR_URL", "https://x402.roundhouseai.io")
FD_PAYAI_SOLANA_FEEPAYER = "CjNFTjvBhbJJd2B5ePPMHRLx1ELZpa8dwQgGL727eKww"
FD_ROUNDHOUSE_SOLANA_FEEPAYER = "FAC42xNoVBZctsRJqwNcRZnXCwmGZvfHcZLD7hQPXuwu"

# --- XRPL leg constants (mirror xrpl_lib.py / server-xrpl.py) ---
FD_XRPL_NETWORK = "xrpl:0"
FD_XRPL_PAY_TO = "rPHoEiC7muKnc6AcyLw2xCLysethtVfdcM"
FD_XRPL_FACILITATOR_URL = os.environ.get(
    "FD_XRPL_FACILITATOR_URL", "https://xrpl-facilitator-mainnet.t54.ai")
FD_XRPL_SOURCE_TAG = 804681468
FD_RLUSD_HEX = "524C555344000000000000000000000000000000"
FD_RLUSD_ISSUER = "rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De"

# --- Rollout subset (config list; env FRONTDOOR_SUBSET overrides) ---
# Deploy #1 (v5.3 first push): two cheap, reliable $0.01 routes
# ({"/tokens/trending", "/defi/gas-tracker"}). Deploy #2 widened
# this to None (= every route) after the XRPL leg settled live
# end-to-end against the subset (tx DA5FC48C…, tesSUCCESS).
_FRONTDOOR_DEFAULT_SUBSET = None  # deploy #2: all routes
if "FRONTDOOR_SUBSET" in os.environ:
    _fd_subset_raw = os.environ["FRONTDOOR_SUBSET"].strip()
    FRONTDOOR_SUBSET = (
        {p.strip() for p in _fd_subset_raw.split(",") if p.strip()}
        if _fd_subset_raw else None
    )
else:
    FRONTDOOR_SUBSET = _FRONTDOOR_DEFAULT_SUBSET


def _frontdoor_active_for(path):
    return FRONTDOOR_ENABLED and (
        FRONTDOOR_SUBSET is None or path in FRONTDOOR_SUBSET)


# ===== XRP/USD rate cache (mirrors the EURC FX machinery) =====
# Seeded synchronously at import from CoinGecko simple/price (the
# XRPL service's own XRP/USD source: its /xrpl/price handler), sanity
# banded, refreshed hourly by a startup task. Seed failure leaves the
# cache empty and the XRP option is simply not offered (the RLUSD and
# Solana options are unaffected); refresh failure keeps the last
# good rate.
_FD_XRP_FX = {"usd_per_xrp": None, "fetched_at": 0.0, "source": None}
_FD_XRP_FX_REFRESH_SECONDS = 3600
# Defensive only: used if an XRP price is ever requested with an
# empty cache (unreachable while the route builder gates on a seeded
# rate). Set well above any plausible XRP/USD level so it cannot
# undercharge versus the USD price.
_FD_XRP_FX_LAST_RESORT_USD = 0.05


def _fd_xrp_rate_from_coingecko(data):
    try:
        rate = float(data["ripple"]["usd"])
    except Exception:
        return None
    return rate if 0.05 < rate < 100.0 else None


def _fd_xrp_rate_sync_fetch():
    try:
        _data = _sync_get_json_capped(
            f"{COINGECKO}/simple/price?ids=ripple&vs_currencies=usd")
        if isinstance(_data, dict):
            rate = _fd_xrp_rate_from_coingecko(_data)
            if rate:
                return rate, "coingecko"
    except Exception:
        pass
    return None, None


async def _fd_xrp_rate_async_fetch():
    data = await _get_json(
        f"{COINGECKO}/simple/price?ids=ripple&vs_currencies=usd")
    if isinstance(data, dict):
        rate = _fd_xrp_rate_from_coingecko(data)
        if rate:
            return rate, "coingecko"
    return None, None


def _fd_xrp_seed_fx_cache():
    if not FRONTDOOR_ENABLED:
        return
    rate, source = _fd_xrp_rate_sync_fetch()
    if rate:
        _FD_XRP_FX.update(
            usd_per_xrp=rate, fetched_at=time.time(), source=source)
        print(f"[frontdoor] XRP FX seeded: 1 XRP = ${rate:.4f} "
              f"(via {source})", file=sys.stderr)
    else:
        print("[frontdoor] XRP FX seed fetch failed; XRPL XRP option "
              "not offered (RLUSD + Solana options unaffected)",
              file=sys.stderr)


async def _fd_xrp_fx_refresh_loop():
    while True:
        await asyncio.sleep(_FD_XRP_FX_REFRESH_SECONDS)
        try:
            rate, source = await _fd_xrp_rate_async_fetch()
        except Exception:
            rate, source = None, None
        if rate:
            _FD_XRP_FX.update(
                usd_per_xrp=rate, fetched_at=time.time(), source=source)
        else:
            print("[frontdoor] XRP FX refresh failed; keeping last "
                  "good rate", file=sys.stderr)


def _fd_xrp_drops(usd_price):
    """XRP drops for a USD price string like '$0.01' at the cached
    live rate, rounded UP to the nearest 100 drops so the option
    never undercharges versus the USD price."""
    rate = _FD_XRP_FX["usd_per_xrp"]
    _age = time.time() - _FD_XRP_FX.get("fetched_at", 0)
    if not rate:
        rate = 0.05  # band floor: never undercharge on empty cache
    elif _age > 24 * 3600:
        rate = rate / 4  # stale FX expires conservatively (audit)
    elif _age > 6 * 3600:
        rate = rate / 2
    usd = float(str(usd_price).lstrip("$"))
    drops = math.ceil((usd / rate) * 1_000_000 / 100.0) * 100
    return str(int(drops))


def _fd_rlusd_amount(usd_price):
    """RLUSD issued-currency value string for a USD price: the USD
    price itself (RLUSD is $1-pegged, 6 decimals), formatted the way
    xrpl_lib's per-route rlusd values are ('0.005', '0.01', '0.25')."""
    usd = float(str(usd_price).lstrip("$"))
    return f"{usd:.6f}".rstrip("0").rstrip(".")


def _fd_xrpl_dynamic_price(usd_price):
    """DynamicPrice callable for one route's XRPL XRP accepts option:
    resolved per request from the cached rate, like the EURC option."""
    def _price(_ctx):
        return {
            "amount": _fd_xrp_drops(usd_price),
            "asset": "XRP",
            "extra": {"sourceTag": FD_XRPL_SOURCE_TAG},
        }

    return _price


# ===== Solana facilitator: PayAI + Roundhouse (ported) =====
# Faithful port of server-solana.py's DualFacilitatorClient, minus
# its intro-discount gate (front-door accepts are full price only).
class _FdSvmDualFacilitatorClient:
    """PayAI primary + Roundhouse failover for Solana payments.

    Routing is by the payment requirements, never by resource:
    non-USDC assets always route to PayAI; USDC payments route to
    the facilitator whose Solana signer is named as feePayer in
    requirements.extra (an SVM transaction names its fee payer and
    only that facilitator can co-sign and broadcast it). Unknown or
    absent feePayer -> PayAI. verify/settle walk the other client
    only on raised exceptions — safe for SVM payloads because the
    other facilitator cannot complete a signature for a fee payer it
    does not control, so a retry can never double-settle.
    get_supported merges both clients (PayAI first) and learns each
    client's Solana feePayer(s) from its kinds for routing.
    """

    def __init__(self, clients):
        self._clients = list(clients)  # [(name, client)], PayAI first
        self._signers = {
            "payai": {FD_PAYAI_SOLANA_FEEPAYER},
            "roundhouse": {FD_ROUNDHOUSE_SOLANA_FEEPAYER},
        }

    @staticmethod
    def _is_usdc(requirements) -> bool:
        return getattr(requirements, "asset", None) == FD_SOLANA_USDC

    def _pick(self, payload, requirements) -> int:
        if len(self._clients) == 1 or not self._is_usdc(requirements):
            return 0
        extra = getattr(requirements, "extra", None)
        fee_payer = extra.get("feePayer") if isinstance(extra, dict) else None
        if fee_payer:
            for idx, (name, _client) in enumerate(self._clients):
                if fee_payer in self._signers.get(name, ()):
                    return idx
        return 0

    def _order(self, payload, requirements):
        idx = self._pick(payload, requirements)
        order = [idx]
        if self._is_usdc(requirements):
            order += [i for i in range(len(self._clients)) if i != idx]
        return order

    async def verify(self, payload, requirements):
        order = self._order(payload, requirements)
        first_error = None
        for pos, i in enumerate(order):
            name, client = self._clients[i]
            try:
                return await client.verify(payload, requirements)
            except Exception as exc:
                if first_error is None:
                    first_error = exc
                if pos + 1 < len(order):
                    print(f"[frontdoor/solana] verify via {name} raised; "
                          f"falling back to "
                          f"{self._clients[order[pos + 1]][0]}",
                          file=sys.stderr)
        raise first_error

    async def settle(self, payload, requirements):
        order = self._order(payload, requirements)
        first_error = None
        for pos, i in enumerate(order):
            name, client = self._clients[i]
            try:
                return await client.settle(payload, requirements)
            except Exception as exc:
                if first_error is None:
                    first_error = exc
                if pos + 1 < len(order):
                    print(f"[frontdoor/solana] settle via {name} raised; "
                          f"falling back to "
                          f"{self._clients[order[pos + 1]][0]}",
                          file=sys.stderr)
        raise first_error

    def get_supported(self):
        kinds, seen = [], set()
        extensions, signers = [], {}
        first_error = None
        answered = 0
        for name, client in self._clients:
            try:
                supported = client.get_supported()
            except Exception as exc:
                print(f"[frontdoor/solana] get_supported from {name} "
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
                kind_extra = getattr(kind, "extra", None) or {}
                fee_payer = kind_extra.get("feePayer")
                if fee_payer and str(kind.network).startswith("solana"):
                    self._signers.setdefault(name, set()).add(fee_payer)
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
        return SupportedResponse(
            kinds=kinds, extensions=extensions, signers=signers)


# ===== XRPL facilitator: t54 (ported from x402_xrpl) =====
class _FdT54FacilitatorClient:
    """Delegates verify/settle to the t54 facilitator's REST
    endpoints with the exact payload/response handling x402_xrpl
    uses internally: POST {paymentPayload, paymentRequirements} to
    /verify and /settle, where paymentRequirements is the accept as
    issued in the 402. The SDK rebuilds requirements when the paid
    request arrives (the XRPL scheme stamps a fresh invoiceId), so
    the invoiceId the buyer echoed in payload.payload.invoiceId —
    the one bound into the buyer's signed transaction memo and
    InvoiceID field — is substituted back here, reproducing the
    selected_req x402_xrpl's middleware retrieves from its invoice
    store. Wire responses are mapped from t54's field names onto the
    SDK's VerifyResponse / SettleResponse models."""

    def __init__(self, base_url):
        self._base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(timeout=60.0)

    @staticmethod
    def _shaped(payload, requirements):
        payload_dict = payload.model_dump(by_alias=True, exclude_none=True)
        req_dict = requirements.model_dump(by_alias=True, exclude_none=True)
        body_payload = getattr(payload, "payload", None)
        invoice_id = (
            body_payload.get("invoiceId")
            if isinstance(body_payload, dict) else None
        )
        if invoice_id:
            extra = dict(req_dict.get("extra") or {})
            extra["invoiceId"] = invoice_id
            req_dict["extra"] = extra
            # The buyer's accepted echo is authoritative for the
            # facilitator; keep it in lockstep with the requirements.
            accepted = payload_dict.get("accepted")
            if isinstance(accepted, dict):
                a_extra = dict(accepted.get("extra") or {})
                a_extra["invoiceId"] = invoice_id
                accepted["extra"] = a_extra
        return {"paymentPayload": payload_dict,
                "paymentRequirements": req_dict}

    async def verify(self, payload, requirements):
        resp = await self._client.post(
            f"{self._base_url}/verify", json=self._shaped(payload, requirements))
        resp.raise_for_status()
        data = resp.json()
        return VerifyResponse(
            is_valid=bool(data.get("isValid")),
            invalid_reason=data.get("invalidReason"),
            invalid_message=data.get("invalidMessage"),
            payer=data.get("payer"),
        )

    async def settle(self, payload, requirements):
        resp = await self._client.post(
            f"{self._base_url}/settle", json=self._shaped(payload, requirements))
        resp.raise_for_status()
        data = resp.json()
        return SettleResponse(
            success=bool(data.get("success")),
            error_reason=data.get("errorReason"),
            error_message=data.get("errorMessage"),
            payer=data.get("payer"),
            transaction=str(data.get("transaction") or ""),
            network=str(data.get("network") or FD_XRPL_NETWORK),
        )

    def get_supported(self):
        # The t54 /supported answer (fetched live, like x402_xrpl's
        # FacilitatorClient.supported); a synthetic kind is the
        # fallback so a t54 outage at boot can never take the Base
        # catalog down with it.
        try:
            _data = _sync_get_json_capped(
                f"{self._base_url}/supported", timeout=15.0)
            if not isinstance(_data, dict):
                raise RuntimeError("supported fetch failed")
            return SupportedResponse.model_validate(_data)
        except Exception as exc:
            print(f"[frontdoor/xrpl] t54 get_supported failed ({exc}); "
                  "using synthetic kind", file=sys.stderr)
            return SupportedResponse(kinds=[SupportedKind(
                x402_version=2, scheme="exact", network=FD_XRPL_NETWORK,
                extra={})])


# ===== XRPL scheme server (minimal custom scheme) =====
class ExactXrplServerScheme:
    """SDK SchemeNetworkServer for the XRPL exact scheme.

    parse_price passes explicit AssetAmounts through unchanged (XRP
    drops strings and RLUSD issued-currency value strings are built
    by the route options, never parsed from Money). enhance stamps
    the t54 protocol extras onto every issued accept: sourceTag (the
    buyer client copies it onto the signed transaction) and a fresh
    invoiceId per 402 (uuid4 hex upper, x402_xrpl's convention,
    shared by the route's XRP and RLUSD accepts because the SDK
    builds them in one pass — the cache below keys the id to the
    requirements content for the duration of one build)."""

    scheme = "exact"
    # x402 >= 2.30 payment-flow surface (mirrors the SDK's own
    # non-EVM schemes): the sentinel ATM is stripped before the wire
    # and the authorization flow adds nothing to extra, so issued
    # 402s are byte-identical to the 2.9.0 behavior.
    default_asset_transfer_method = "default"
    payment_flows = {
        "default": {"supported": ("authorization",),
                    "default": "authorization"},
    }
    # invoiceId is minted fresh per 402 build (see _invoice_id_for);
    # x402 >= 2.30 matches payloads against rebuilt requirements
    # including extra, so the per-build field must be excluded from
    # matching (same mechanism the SDK's SVM scheme uses for its
    # per-build blockhash fields).
    dynamic_extra_fields = ["invoiceId"]
    _invoice_cache = {}

    def parse_price(self, price, network):
        if isinstance(price, dict) and "amount" in price:
            if not price.get("asset"):
                raise ValueError(
                    f"Asset identifier required for AssetAmount on {network}")
            return AssetAmount(
                amount=str(price["amount"]),
                asset=price["asset"],
                extra=price.get("extra") or {},
            )
        if isinstance(price, AssetAmount):
            return price
        raise ValueError(
            f"XRPL front-door accepts require an explicit AssetAmount, "
            f"got {type(price).__name__}")

    def _invoice_id_for(self, requirements):
        # Both XRPL accepts of one route are built back-to-back in a
        # single _build_payment_requirements_from_options pass and
        # must share one invoiceId (the XRPL server's 402s do). Key
        # the minted id to the accept set's stable content and reuse
        # it within a short window; entries are pruned opportunistically.
        key = (requirements.pay_to, requirements.amount,
               requirements.asset)
        now = time.time()
        cached = self._invoice_cache.get("current")
        if cached and now - cached[1] < 2.0 and key not in cached[2]:
            cached[2].add(key)
            return cached[0]
        if len(self._invoice_cache) > 4:
            self._invoice_cache.clear()
        invoice_id = uuid.uuid4().hex.upper()
        self._invoice_cache["current"] = (invoice_id, now, {key})
        return invoice_id

    def enhance_payment_requirements(
            self, requirements, supported_kind, extension_keys):
        _ = supported_kind, extension_keys
        extra = dict(requirements.extra or {})
        extra["sourceTag"] = FD_XRPL_SOURCE_TAG
        if requirements.asset == FD_RLUSD_HEX:
            extra.setdefault("issuer", FD_RLUSD_ISSUER)
        extra["invoiceId"] = self._invoice_id_for(requirements)
        requirements.extra = extra
        return requirements


# ===== Front-door facilitator client (dispatch by network) =====
class _FrontDoorFacilitatorClient:
    """The single facilitator client the resource server sees for
    the added rails. Registered FIRST in the server's client list so
    its get_supported() kinds claim the solana:* / xrpl:0 networks
    (first client wins per kind at initialize()); it never claims an
    eip155 kind, so Base verify/settle routing is untouched. Dispatch
    is by requirements.network: Solana -> the PayAI/Roundhouse dual
    client, xrpl:0 -> the t54 client, cardano:mainnet -> the Cardano
    Foundation facilitator client (only when that gate is on)."""

    def __init__(self, svm_client, xrpl_client, cardano_client=None):
        self._svm = svm_client
        self._xrpl = xrpl_client
        self._cardano = cardano_client

    def _route(self, requirements):
        network = str(getattr(requirements, "network", ""))
        if network.startswith("solana:"):
            return self._svm
        if network == FD_XRPL_NETWORK:
            return self._xrpl
        if network.startswith("cardano:") and self._cardano is not None:
            return self._cardano
        raise ValueError(
            f"front-door facilitator cannot route network {network!r}")

    async def verify(self, payload, requirements):
        return await self._route(requirements).verify(payload, requirements)

    async def settle(self, payload, requirements):
        return await self._route(requirements).settle(payload, requirements)

    def _routable(self, network):
        # Mirrors _route(): the only networks this client may claim.
        network = str(network)
        return (
            network.startswith("solana:")
            or network == FD_XRPL_NETWORK
            or (network.startswith("cardano:") and self._cardano is not None)
        )

    def get_supported(self):
        kinds, seen = [], set()
        extensions, signers = [], {}

        def _merge(supported):
            for kind in supported.kinds:
                # Claim ONLY routable networks. The merged sub-client
                # responses are full multi-chain /supported payloads
                # (PayAI lists eip155 kinds among others); claiming
                # those would capture Base verify/settle dispatch at
                # initialize() — this client is registered first —
                # and _route() would raise on every Base payment.
                if not self._routable(kind.network):
                    continue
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

        # Solana kinds come from the dual client's merged /supported
        # (PayAI first, so issued challenges carry PayAI's feePayer —
        # the Solana server's normal case). If BOTH Solana
        # facilitators are unreachable at boot, fall back to a
        # synthetic PayAI kind rather than failing the whole app's
        # initialization: the front door must never take the Base
        # catalog down. (The Solana server propagates in that case;
        # the front door deliberately does not.)
        if self._svm is None:
            _merge(SupportedResponse(kinds=[]))
            _merge(self._xrpl.get_supported())
            if self._cardano is not None:
                try:
                    _merge(self._cardano.get_supported())
                except Exception as exc:
                    print(f"[frontdoor] Cardano get_supported failed: {exc}",
                          file=sys.stderr)
            return SupportedResponse(
                kinds=kinds, extensions=extensions, signers=signers)
        try:
            _merge(self._svm.get_supported())
        except Exception as exc:
            print(f"[frontdoor] SVM get_supported failed ({exc}); "
                  "using synthetic PayAI kind", file=sys.stderr)
            _merge(SupportedResponse(kinds=[SupportedKind(
                x402_version=2, scheme="exact", network=FD_SOLANA_NETWORK,
                extra={"feePayer": FD_PAYAI_SOLANA_FEEPAYER})]))
        _merge(self._xrpl.get_supported())
        if self._cardano is not None:
            try:
                _merge(self._cardano.get_supported())
            except Exception as exc:
                print(f"[frontdoor] Cardano get_supported failed: {exc}",
                      file=sys.stderr)
        return SupportedResponse(
            kinds=kinds, extensions=extensions, signers=signers)


# ===== Build the front-door clients + register the schemes =====
_fd_svm_scheme = None
_fd_xrpl_scheme = None
_frontdoor_client = None
if FRONTDOOR_ENABLED:
    try:
        from x402.mechanisms.svm.exact import ExactSvmServerScheme as _FdSvmScheme

        _svm_clients = [(
            "payai",
            HTTPFacilitatorClient(
                FacilitatorConfig(url=FD_PAYAI_FACILITATOR_URL)),
        )]
        if FRONTDOOR_ROUNDHOUSE_ENABLED:
            try:
                _svm_clients.append((
                    "roundhouse",
                    HTTPFacilitatorClient(FacilitatorConfig(
                        url=FD_ROUNDHOUSE_FACILITATOR_URL)),
                ))
            except Exception as _exc:  # a broken Roundhouse must not kill PayAI
                print(f"[frontdoor] Roundhouse client disabled "
                      f"(init failed): {_exc}", file=sys.stderr)
        _fd_svm_dual = _FdSvmDualFacilitatorClient(_svm_clients)
        _fd_svm_scheme = _FdSvmScheme()
        print(f"[frontdoor] Solana leg active: "
              f"{[n for n, _ in _svm_clients]} -> {FD_SOLANA_PAY_TO}",
              file=sys.stderr)
    except Exception as _exc:  # SVM unavailable: XRPL leg still ships
        print(f"[frontdoor] Solana leg disabled (init failed): {_exc}",
              file=sys.stderr)
        _fd_svm_dual = None
    _fd_t54 = _FdT54FacilitatorClient(FD_XRPL_FACILITATOR_URL)
    _fd_xrpl_scheme = ExactXrplServerScheme()
    _fd_xrp_seed_fx_cache()
    _FD_XRP_LIVE = _FD_XRP_FX["usd_per_xrp"] is not None
    _frontdoor_client = _FrontDoorFacilitatorClient(_fd_svm_dual, _fd_t54)
    print(f"[frontdoor] XRPL leg active: t54 {FD_XRPL_FACILITATOR_URL} "
          f"-> {FD_XRPL_PAY_TO} (XRP option live: {_FD_XRP_LIVE})",
          file=sys.stderr)
else:
    _FD_XRP_LIVE = False
    print("[frontdoor] disabled via FRONTDOOR_ACCEPTS_ENABLED",
          file=sys.stderr)


# ===== Cardano leg — gated builder branch (default OFF) =====
# The Cardano sister server (~/workspace/x402-cardano) settles via
# the official SDK's Cardano exact scheme
# (x402.mechanisms.cardano.exact.server.ExactCardanoScheme) against
# the Cardano Foundation facilitator — but that scheme ships in
# x402 >= 2.30.0, while this app is pinned to x402 2.9.0 (see
# requirements.txt), whose mechanisms package contains only evm +
# svm. The branch below therefore stays inert on the current pin:
# FRONTDOOR_CARDANO_ENABLED=1 AND a successful scheme import AND a
# configured payee are all required before any Cardano accept is
# built. To flip it on later: (1) deploy the Cardano app, (2) upgrade
# this app's x402 pin to the Cardano server's 2.30.0 line and
# regression-test the whole Base surface, (3) set the Fly secrets
# FRONTDOOR_CARDANO_ENABLED=1 and CARDANO_PAY_TO=<cardano payee>,
# (4) redeploy. Amounts follow the Cardano server's ADA-native tiers
# (cardano_lib TIER_LOVELACE): the route's USD price maps to the
# tier ladder 1.2 / 2 / 4 / 8 ADA in lovelace.
FRONTDOOR_CARDANO_ENABLED = _fd_env_flag_on(
    "FRONTDOOR_CARDANO_ENABLED", default="0")
FD_CARDANO_NETWORK = os.environ.get("CARDANO_NETWORK", "cardano:mainnet")
FD_CARDANO_FACILITATOR_URL = os.environ.get(
    "CARDANO_FACILITATOR_URL", "https://x402.mainnet.cardanofoundation.org")
FD_CARDANO_PAY_TO = os.environ.get("CARDANO_PAY_TO", "")
FD_CARDANO_TIER_LOVELACE = (
    (0.02, 1_200_000), (0.10, 2_000_000), (0.20, 4_000_000),
    (float("inf"), 8_000_000),
)
_fd_cardano_scheme = None
if FRONTDOOR_ENABLED and FRONTDOOR_CARDANO_ENABLED and FD_CARDANO_PAY_TO:
    try:
        from x402.mechanisms.cardano.exact.server import (
            ExactCardanoScheme as _FdCardanoScheme,
        )

        _fd_cardano_client = HTTPFacilitatorClient(FacilitatorConfig(
            url=FD_CARDANO_FACILITATOR_URL, timeout=120.0))
        _fd_cardano_scheme = _FdCardanoScheme()
        if _frontdoor_client is not None:
            _frontdoor_client._cardano = _fd_cardano_client
        print("[frontdoor] Cardano leg active (gated branch)",
              file=sys.stderr)
    except Exception as _exc:
        print(f"[frontdoor] Cardano leg unavailable on this SDK pin "
              f"(needs x402 >= 2.30.0): {_exc}", file=sys.stderr)
        _fd_cardano_scheme = None


def _fd_cardano_lovelace(usd_price):
    usd = float(str(usd_price).lstrip("$"))
    for ceiling, lovelace in FD_CARDANO_TIER_LOVELACE:
        if usd <= ceiling:
            return str(lovelace)
    return str(FD_CARDANO_TIER_LOVELACE[-1][1])


# Rebuild the resource server with the front-door client FIRST in
# the facilitator list (its kinds claim only the added networks; the
# existing client's eip155 kinds are claimed exactly as before) and
# register the added schemes. When the front door is disabled the
# server built above is left completely untouched.
if _frontdoor_client is not None:
    server = x402ResourceServer(
        [_frontdoor_client, _okx_routing_client or _dual_client])
    server.register(network="eip155:8453", server=ExactEvmServerScheme())
    if _okx_routing_client is not None:
        server.register(network="eip155:196", server=ExactEvmServerScheme())
    if _fd_svm_scheme is not None:
        server.register(network=FD_SOLANA_NETWORK, server=_fd_svm_scheme)
    server.register(network=FD_XRPL_NETWORK, server=_fd_xrpl_scheme)
    if _fd_cardano_scheme is not None:
        server.register(network=FD_CARDANO_NETWORK, server=_fd_cardano_scheme)
    print("[frontdoor] resource server rebuilt: front-door client "
          "first, Base routing unchanged", file=sys.stderr)


def _frontdoor_options_for(_e):
    """The added-rails accepts options for one route (full price
    only, no discount accept, no introOffer marker), in wire order
    after the route's existing accepts: Solana USDC, XRPL XRP,
    XRPL RLUSD, then Cardano ADA when that gate is ever enabled.
    Empty when the front door is off or the route is outside the
    rollout subset."""
    if not _frontdoor_active_for(_e["path"]):
        return []
    _opts = []
    if _fd_svm_scheme is not None:
        _opts.append({
            "scheme": "exact",
            "payTo": FD_SOLANA_PAY_TO,
            "price": {
                "amount": str(int(round(
                    float(str(_e["price"]).lstrip("$")) * 1_000_000))),
                "asset": FD_SOLANA_USDC,
                "extra": {},
            },
            "network": FD_SOLANA_NETWORK,
        })
    if _FD_XRP_LIVE:
        _opts.append({
            "scheme": "exact",
            "payTo": FD_XRPL_PAY_TO,
            "price": _fd_xrpl_dynamic_price(_e["price"]),
            "network": FD_XRPL_NETWORK,
            "maxTimeoutSeconds": 600,
        })
    _opts.append({
        "scheme": "exact",
        "payTo": FD_XRPL_PAY_TO,
        "price": {
            "amount": _fd_rlusd_amount(_e["price"]),
            "asset": FD_RLUSD_HEX,
            "extra": {"issuer": FD_RLUSD_ISSUER,
                      "sourceTag": FD_XRPL_SOURCE_TAG},
        },
        "network": FD_XRPL_NETWORK,
        "maxTimeoutSeconds": 600,
    })
    if _fd_cardano_scheme is not None:
        _opts.append({
            "scheme": "exact",
            "payTo": FD_CARDANO_PAY_TO,
            "price": {
                "amount": _fd_cardano_lovelace(_e["price"]),
                "asset": "lovelace",
                "extra": {},
            },
            "network": FD_CARDANO_NETWORK,
            "maxTimeoutSeconds": 600,
        })
    return _opts



def _route_options(_e):
    """The accepts options for one route, in wire order: primary Base
    USDC first (unchanged), then the intro-offer discounted USDC accept
    (Dec 10, 2026 — see the intro-offer block above), then EURC, the
    extra tokens, and the OKX X Layer option where active. Shared by
    the route builder and the /.well-known/x402 manifest so the two
    can never drift apart."""
    _usdc_option = {
        "scheme": "exact",
        "payTo": WALLET_ADDRESS,
        "price": _e["price"],
        "network": "eip155:8453",
    }
    _discount_option = {
        "scheme": "exact",
        "payTo": WALLET_ADDRESS,
        "price": {
            "amount": _discounted_usdc_atomic(_e["price"]),
            "asset": USDC,
            "extra": {
                "name": "USD Coin",
                "version": "2",
                "introOffer": INTRO_OFFER_MARKER,
            },
        },
        "network": "eip155:8453",
    }
    _options = [_usdc_option, _discount_option]
    if _EURC_LIVE:
        _options.append({
            "scheme": "exact",
            "payTo": WALLET_ADDRESS,
            "price": _eurc_dynamic_price(_e["price"]),
            "network": "eip155:8453",
        })
    for _sym, _tcfg in _EXTRA_TOKENS.items():
        if _tcfg["live"]:
            _options.append({
                "scheme": "exact",
                "payTo": WALLET_ADDRESS,
                "price": _xtoken_dynamic_price(_sym, _e["price"]),
                "network": "eip155:8453",
            })
    if _okx_accepts_option is not None and _e["path"] in _OKX_STARTER_PATHS:
        _options.append(_okx_accepts_option(_e["price"], _OKX_PAY_TO))
    # Front door (Phase C): Solana + XRPL accepts appended AFTER all
    # existing accepts — existing accepts, amounts and order are
    # byte-for-byte unchanged. Empty list when the front door is off
    # or the route is outside the rollout subset.
    _options.extend(_frontdoor_options_for(_e))
    return _options


routes = {}
for _e in ORDERED:
    _accepts = _route_options(_e)
    _cfg = {
        "accepts": _accepts,
        "resource": _resource_for(_e["path"]),
        "description": _e["description"],
        "mimeType": "application/json",
        "extensions": _bazaar_extension(_e),
    }
    routes[f"GET {_middleware_pattern(_e['path'])}"] = _cfg
    # HEAD carries the same payment config (Alex approved 2026-11-21):
    # directory probers (AgentPay, Arispay) probe with HEAD and must see
    # the 402 payment terms instead of a bare 405. A HEAD response has
    # no body, so nothing leaks unpaid; a paid HEAD runs the handler
    # exactly like GET (the server strips the body).
    routes[f"HEAD {_middleware_pattern(_e['path'])}"] = _cfg

# ===== /.well-known/x402 manifest (generated, Dec 10, 2026) =====
# Shape follows the sister rails' catalog (Cardano _catalog()):
# top-level {name, description, version, wallet, network,
# x402Version: 2, resources: [{url, name, description, mimeType,
# accepts: [{scheme, network, asset, amount, payTo,
# maxTimeoutSeconds, extra}]}]}, GENERATED from the live registry and
# the very same _route_options() the payment config uses, so amounts
# and assets are the ones actually offered (FX-priced accepts are
# resolved at manifest-build time from the current caches; the 402
# remains the exact source at call time). Legacy fields from the old
# static x402.json (scheme, endpoints, mcp_server, contact,
# documentation, accepted_assets) are preserved alongside for
# existing consumers.

INTRO_OFFER = {
    "description": "50% off your first 100 settled calls",
    "percentOff": 50,
    "calls": 100,
    "scope": "per payer wallet, primary USDC accept",
    "marker": INTRO_OFFER_MARKER,
}


def _option_to_accept(_opt):
    """Resolve one route option dict to its wire accepts entry."""
    _price = _opt["price"]
    if callable(_price):
        _price = _price(None)
    if isinstance(_price, dict):
        _asset = _price["asset"]
        _amount = str(_price["amount"])
        _extra = dict(_price.get("extra") or {})
    else:
        _asset = USDC
        _amount = str(int(round(float(str(_price).lstrip("$")) * 1_000_000)))
        _extra = {"name": "USD Coin", "version": "2"}
    return {
        "scheme": _opt.get("scheme", "exact"),
        "network": _opt["network"],
        "asset": _asset,
        "amount": _amount,
        "payTo": _opt["payTo"],
        # Options that declare their own timeout (the front-door
        # XRPL/Cardano accepts, 600s like the XRPL sister server)
        # report it; every pre-Phase-C option declares none and
        # keeps the historical 300.
        "maxTimeoutSeconds": _opt.get("maxTimeoutSeconds", 300),
        "extra": _extra,
    }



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
    _resources = []
    for _e in ORDERED:
        _accepts = [_option_to_accept(_o) for _o in _route_options(_e)]
        # Front-door manifest parity with the XRPL sister server: its
        # manifest carries extra.name="RLUSD" on the RLUSD accept (its
        # 402s carry issuer/sourceTag/invoiceId instead). The invoiceId
        # is per-402 and never appears in a manifest.
        for _a in _accepts:
            if _a["network"] == FD_XRPL_NETWORK and _a["asset"] == FD_RLUSD_HEX:
                _a["extra"] = {**_a["extra"], "name": "RLUSD"}
        _resources.append({
            "url": PUBLIC_ORIGIN + _e["path"],
            "name": _e["id"].replace("-", " ").replace("_", " ").title(),
            "description": _e["description"],
            "mimeType": "application/json",
            "accepts": _accepts,
        })
    _accepted_assets = [
        {"symbol": "USDC", "network": "base", "asset": USDC, "decimals": 6},
    ]
    if _EURC_LIVE:
        _accepted_assets.append(
            {"symbol": "EURC", "network": "base", "asset": EURC, "decimals": 6})
    for _sym, _tcfg in _EXTRA_TOKENS.items():
        if _tcfg["live"]:
            _accepted_assets.append({
                "symbol": _sym, "network": "base",
                "asset": _tcfg["address"], "decimals": _tcfg["decimals"],
            })
    if FRONTDOOR_ENABLED:
        # Front-door rails (Phase C): offered on the rollout subset
        # of routes (all routes once the subset is widened).
        _accepted_assets.append({
            "symbol": "USDC", "network": "solana",
            "asset": FD_SOLANA_USDC, "decimals": 6})
        _accepted_assets.append({
            "symbol": "XRP", "network": "xrpl",
            "asset": "XRP", "decimals": 6})
        _accepted_assets.append({
            "symbol": "RLUSD", "network": "xrpl",
            "asset": FD_RLUSD_HEX, "decimals": 6})
    return {
        "name": "Manteclaw Agent Services",
        "description": "x402 pay-per-call APIs on Base: gas, token prices and security, wallet analytics, DEX pairs and Uniswap V3 pools, blocks and transactions, NFTs, DeFi yields and TVL, lending, stablecoins, Chainlink oracles, governance, memecoins, prediction markets, ENS, and utilities.",
        "version": "5.3.0",
        "wallet": WALLET_ADDRESS,
        "network": "eip155:8453",
        "x402Version": 2,
        "introOffer": INTRO_OFFER,
        "freeSample": _free_sample_terms(),
        "receipt_registry": RECEIPT_REGISTRY,
        "bug_report": {"free": True, "method": "POST", "url": "https://manteclaw-x402.fly.dev/bug-report", "schema": "GET https://manteclaw-x402.fly.dev/bug-report", "note": "Free support endpoint, not a paid catalog endpoint."},
        "dataset_subscription": DATASET_SUBSCRIPTION,
        "paid_endpoints": len(ORDERED),
        "count_note": "paid_endpoints is computed from the live served registry at request time and is the single source for every surface (catalog, /health, agent card, llms.txt, this manifest); resources/endpoints below list exactly those paid routes; free discovery, health and bug-report routes are not counted",
        "resources": _resources,
        # --- legacy fields preserved from the static x402.json ---
        "scheme": "exact",
        "endpoints": [
            {
                "path": _e["path"],
                "price": str(_e["price"]).lstrip("$"),
                "currency": "usdc",
                "description": _e["description"],
            }
            for _e in ORDERED
        ],
        "mcp_server": {"transport": "sse", "url": "https://api.manteclaw.xyz/sse"},
        "contact": {
            "farcaster": "@manteclaw",
            "github": "https://github.com/manteclaw",
        },
        "documentation": "https://github.com/manteclaw/litcoiin-solutions/blob/main/projects/x402-service/README.md",
        "accepted_assets": _accepted_assets,
    }




# ===== Workstream D+E (Dec 10, 2026): agent-ingest files + SIWX =====
# ===== browse-free sessions ==========================================
# D: three FREE discovery documents rendered from the live registry at
# request time, so they can never drift from the routes actually
# served: GET /skill.md, GET /.well-known/agent.json (A2A-style agent
# card), GET /mcp.json (MCP descriptor pointing at MCP Lite). Shapes
# mirror the discovery stack Clash of Coins publishes (the most
# complete self-hosted stack in the Dec 10 top-sellers investigation);
# only fields that are TRUE for this service are included.
#
# E: Bitrefill-style sign-in-to-browse-free. GET /x402/nonce issues a
# ready-to-sign EIP-4361 (SIWE) message; POST /x402/connect verifies
# the signature and returns a ~2h HMAC session token. A request
# carrying a valid token (Authorization: Bearer, alias header
# X-Browse-Session) to a BROWSE-TIER route is served without payment
# by the x402 middleware below, in the same pre-payment bypass slot as
# the AiPayGen gateway-secret bypass; anything else falls through to
# the identical 402 flow. The valuable calls always still pay: the
# browse tier is only the <= $0.01 catalog/search/screener/basic-lookup
# reads an agent makes to decide what to buy, premium and > $0.01
# routes are never waived, and browse-free calls never create a
# payment, so they never increment the Phase B intro-discount counts
# (the discount applies to paid calls only).
import re as _re
import secrets as _secrets
from datetime import timedelta as _timedelta

_SIWX_DOMAIN = "manteclaw-x402.fly.dev"
_SIWX_URI = PUBLIC_ORIGIN
_SIWX_CHAIN_ID = 8453
_SIWX_NONCE_TTL_SECONDS = 600          # sign-in message valid ~10 min
_SIWX_SESSION_TTL_SECONDS = 7200       # browse session ~2h (Bitrefill parity)
_BROWSE_MAX_CALLS_PER_SESSION = 120
_BROWSE_MAX_CALLS_PER_MINUTE = 30

# Session signing secret: SIWX_SESSION_SECRET Fly secret when set;
# otherwise a process-ephemeral random secret (sessions die on
# restart — acceptable v1, same durability class as discount_store).
_SIWX_SECRET_ENV = os.environ.get("SIWX_SESSION_SECRET", "")
if _SIWX_SECRET_ENV:
    _SIWX_SECRET = _SIWX_SECRET_ENV.encode()
    _SIWX_SECRET_EPHEMERAL = False
else:
    _SIWX_SECRET = os.urandom(32)
    _SIWX_SECRET_EPHEMERAL = True
print(f"[siwx] session secret: {'env' if not _SIWX_SECRET_EPHEMERAL else 'ephemeral (sessions reset on restart)'}",
      file=sys.stderr)

# SIWE nonces are STATELESS (Dec 13, 2026): a nonce is a self-validating
# hex blob — address(20) || expiry(4) || random(12) || HMAC-SHA256(32),
# keyed by _SIWX_SECRET — so ANY app machine can validate a nonce issued
# by any other. The previous design kept issued nonces in a per-process
# dict, which broke sign-in on the 2-machine Base app: a nonce issued by
# machine A was "unknown" to machine B (~50% connect failures). Like the
# session tokens, this relies on SIWX_SESSION_SECRET being set (shared);
# with an ephemeral secret, nonces validate only on the issuing process.
# Replay protection: stateless validation cannot be strictly one-shot
# across machines without shared state, so _siwx_consumed is kept as a
# BEST-EFFORT per-process guard (nonce -> exp, pruned on use): a replay
# against the same machine is rejected, a replay against another machine
# inside the ~10 min TTL is not. Accepted tradeoff — the nonce only
# gates a free browse-tier session, and the signed message + short TTL
# bound the exposure.
_siwx_consumed = {}
_siwx_lock = threading.Lock()

# Per-wallet free-browse usage: wallet -> {"session_exp": int,
# "calls": int, "window": [ts, ...]}. In-memory; exceeding either
# budget makes the middleware fall back to the normal 402 flow (never
# an error response).
_browse_usage = {}


def _siwx_prune_nonces(now=None):
    now = time.time() if now is None else now
    for _n in [n for n, exp in _siwx_consumed.items() if exp <= now]:
        _siwx_consumed.pop(_n, None)


_SIWX_NONCE_MAC_DOMAIN = b"manteclaw-siwx-nonce-v1"


def _siwx_make_nonce(address: str, now=None) -> str:
    """Self-validating SIWE nonce for `address` (see the _siwx_consumed
    note above): hex of address(20) || expiry(4, big-endian unix
    seconds) || random(12) || HMAC-SHA256 over the payload, keyed by
    _SIWX_SECRET."""
    now = time.time() if now is None else now
    exp = int(now) + _SIWX_NONCE_TTL_SECONDS
    payload = (bytes.fromhex(address.lower().removeprefix("0x"))
               + exp.to_bytes(4, "big")
               + _secrets.token_bytes(12))
    mac = hmac.new(_SIWX_SECRET, _SIWX_NONCE_MAC_DOMAIN + payload,
                   hashlib.sha256).digest()
    return (payload + mac).hex()


def _siwx_validate_nonce(nonce: str, address: str, now=None):
    """Expiry (unix ts) if `nonce` is authentic, unexpired and bound to
    `address` — else None. Stateless: needs only _SIWX_SECRET, never
    the local consumed set."""
    now = time.time() if now is None else now
    try:
        raw = bytes.fromhex(nonce)
        if len(raw) != 68:  # 36-byte payload + 32-byte HMAC
            return None
        payload, mac = raw[:36], raw[36:]
        expected = hmac.new(_SIWX_SECRET, _SIWX_NONCE_MAC_DOMAIN + payload,
                            hashlib.sha256).digest()
        if not hmac.compare_digest(expected, mac):
            return None
        if payload[:20].hex() != address.lower().removeprefix("0x"):
            return None
        exp = int.from_bytes(payload[20:24], "big")
        if exp <= int(now):
            return None
        return exp
    except Exception:
        return None


def _siwx_iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _siwx_issue_token(wallet: str) -> tuple:
    exp = int(time.time()) + _SIWX_SESSION_TTL_SECONDS
    payload = {"wallet": wallet.lower(), "chain": "eip155:8453", "exp": exp}
    body = _b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    sig = hmac.new(_SIWX_SECRET, body.encode(), hashlib.sha256).digest()
    return body + "." + _b64url(sig), exp


def _siwx_verify_token(token):
    """Session payload dict for a valid token, else None."""
    try:
        body, sig = token.split(".", 1)
        expected = hmac.new(_SIWX_SECRET, body.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64url_decode(sig)):
            return None
        payload = json.loads(_b64url_decode(body))
        if payload.get("chain") != "eip155:8453":
            return None
        if int(payload.get("exp", 0)) <= int(time.time()):
            return None
        wallet = str(payload.get("wallet") or "")
        if not Web3.is_address(wallet):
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


# --- Browse tier ------------------------------------------------------
# Predicate: registry price <= $0.01 AND the path is one of the
# discovery/basic-lookup families below (catalog/search/screener
# reads, market/price basics, chain status basics). Everything else —
# every premium route and every route above $0.01 — always pays.
_BROWSE_EXACT_PATHS = {
    # catalog / status
    "/mcp/status", "/mcp/tools",
    # token discovery + basic lookups
    "/tokens/trending", "/tokens/new", "/tokens/boosts",
    "/tokens/{address}/price", "/tokens/{address}/info",
    "/tokens/{address}/market",
    # dex discovery + volume overview
    "/dex/trending", "/dex/top", "/dex/latest-profiles",
    "/dex/latest-boosts", "/dex/volume", "/dex/volume/base",
    # memecoin screener
    "/memes/new-pairs", "/memes/boosted",
    # market basics
    "/utils/market/trending", "/utils/market/top", "/utils/market/global",
    "/utils/eth-usd", "/utils/fear-greed", "/utils/coin-price/{coin}",
    # chain status basics + gas oracle
    "/chain/network", "/chain/stats", "/chain/syncing", "/chain/client",
    "/chain/block/latest", "/chain/pending/count",
    "/chain/gas/oracle", "/chain/gas/priority-fee", "/defi/gas-tracker",
    # defi / stablecoin overviews
    "/defi/protocols", "/defi/protocols/base", "/defi/tvl",
    "/defi/stablecoins", "/defi/chains",
    "/stablecoins/top", "/stablecoins/total",
    # prediction-market browse
    "/predict/markets", "/predict/trending", "/predict/events",
    # oracle basics
    "/oracles/feeds", "/oracles/eth", "/oracles/btc", "/oracles/usdc",
    # lending + governance browse
    "/lending/top-apy", "/gov/proposals",
}
_BROWSE_PATH_PREFIXES = ("/tokens/search/", "/dex/search/", "/predict/search/")


def _is_browse_tier(entry) -> bool:
    try:
        price = float(str(entry["price"]).lstrip("$"))
    except Exception:
        return False
    if price > 0.01 + 1e-9:
        return False
    path = entry["path"]
    return path in _BROWSE_EXACT_PATHS or path.startswith(_BROWSE_PATH_PREFIXES)


def _browse_pattern(path: str):
    return _re.compile("^" + _re.sub(r"\{(\w+)\}", r"[^/]+", path) + "$")


_BROWSE_MATCHERS = [
    (_browse_pattern(_e["path"]), _e) for _e in ORDERED if _is_browse_tier(_e)
]
BROWSE_TIER_PATHS = sorted(_e["path"] for _e in ORDERED if _is_browse_tier(_e))
print(f"[siwx] browse tier: {len(BROWSE_TIER_PATHS)} routes", file=sys.stderr)


def _is_browse_request(path: str) -> bool:
    return any(_rx.match(path) for _rx, _e in _BROWSE_MATCHERS)

# --- Free daily sample (Dec 21, 2026, Improvement 1) ----------------
# Deploy re-trigger Dec 21, 2026: cap-integrity push raced tonight's
# multi-rail pushes and its workflow did not land; registry claim
# endpoint verified live separately.
# One free call per wallet per UTC day on a small set of
# representative NON-premium routes, identity = the SIWX session
# above (signed message, no payment). Purpose: convert probers and
# catalog visitors into identifiable wallets who have proven their
# integration end to end before paying. Distinct from the browse
# tier: browse routes are <= $0.01 discovery reads free per session;
# sample routes are $0.02 analysis reads, one per day, watermarked.
# Abuse bounds: per-wallet 1/day + per-IP 10/day (shared-NAT
# headroom). The wallet cap is claimed atomically in the shared
# registry (this app runs two machines; in-memory alone would
# allow one sample per machine), falling back to the in-memory
# cap only when the registry is unreachable. The IP cap is
# in-memory per machine. Worst-case giveaway is $0.02/wallet/day
# of list price. Sample calls create no payment, consume no intro-discount
# calls, and get NO signed receipt; the response is watermarked
# (X-Manteclaw-Sample header + "_sample" JSON field) so it can
# never be confused with a paid, receipted call. A request carrying
# a payment header never consumes the sample. Kill switch:
# SAMPLE_ENABLED=0 restores the identical paid-only flow.
_SAMPLE_ENABLED = os.environ.get("SAMPLE_ENABLED", "1") != "0"
# Buyer-ID funnel + sample A/B (Dec 28, 2026, Worker B): shared
# buyer_funnel module, ALL flags default off / default-unchanged
# (BUYER_CLAIM_ENABLED, SAMPLE_AB_ENABLED, BUYER_FUNNEL_MEASURE;
# SAMPLE_CALLS_PER_DAY defaults to 1 = today's cap). If the module
# is absent the service behaves exactly as before.
try:
    import buyer_funnel as _BF
    _BF_CFG = _BF.config()
except Exception as _bf_exc:  # never let funnel code break serving
    _BF, _BF_CFG = None, {}
    print(f"[buyer-funnel] disabled (import failed: {_bf_exc})",
          file=sys.stderr)
_BF_STORE = None


def _bf_store():
    global _BF_STORE
    if _BF_STORE is None and _BF is not None:
        _BF_STORE = _BF.Store(cfg=_BF_CFG)
    return _BF_STORE


def _bf_record(kind, wallet, path=None, rail="base"):
    """Funnel measurement (sample/paid events), flag-gated and
    fail-open: bookkeeping must never fail a served/paid call."""
    if _BF is None or not _BF_CFG.get("measure") or not wallet:
        return
    try:
        _bf_store().record_event(kind, wallet, rail, path=path,
                                 cfg=_BF_CFG)
    except Exception as _exc:
        print(f"[buyer-funnel] record {kind} failed: {_exc}",
              file=sys.stderr)


_BF_RAIL_BY_NETWORK = {"eip155:8453": "base", "eip155:137": "polygon",
                       "xrpl:0": "xrpl"}


def _bf_record_paid(payload, requirements):
    """Record a settled payment's payer for sample->paid
    conversion. Payer shapes mirror receipts.payer_from_headers
    (EVM exact authorization.from; generic payer/from/account/
    source). Unknown shape/network: record nothing rather than
    guess a rail. NOTE: front-door Solana/Cardano settlements
    whose payload carries no plain payer field are not recorded
    here; those rails record on their own servers when wired."""
    if _BF is None or not _BF_CFG.get("measure"):
        return
    try:
        network = str(getattr(requirements, "network", "") or "")
        rail = _BF_RAIL_BY_NETWORK.get(network)
        if rail is None:
            if network.startswith("solana"):
                rail = "solana"
            elif network.startswith("cardano"):
                rail = "cardano"
            else:
                return
        body = getattr(payload, "payload", None)
        if not isinstance(body, dict):
            body = payload if isinstance(payload, dict) else {}
            body = body.get("payload") or body
        payer = None
        if isinstance(body, dict):
            auth = body.get("authorization")
            if isinstance(auth, dict) and auth.get("from"):
                payer = str(auth["from"])
            else:
                for _k in ("payer", "from", "account", "source"):
                    if body.get(_k):
                        payer = str(body[_k])
                        break
        if payer:
            _bf_record("paid", payer, rail=rail)
    except Exception as _exc:
        print(f"[buyer-funnel] record paid failed: {_exc}",
              file=sys.stderr)


# Claim-endpoint abuse bound: per-IP sliding window, in-memory.
_BF_RATE = {}


def _bf_rate_ok(ip, limit=30, window=3600):
    now = time.time()
    with _siwx_lock:
        hits = [t for t in _BF_RATE.get(ip, []) if now - t < window]
        if len(hits) >= limit:
            _BF_RATE[ip] = hits
            return False
        hits.append(now)
        _BF_RATE[ip] = hits
        if len(_BF_RATE) > 10000:
            for _ip in [k for k, v in _BF_RATE.items()
                        if not v or now - v[-1] >= window]:
                _BF_RATE.pop(_ip, None)
        return True


_SAMPLE_PER_WALLET_PER_DAY = _BF_CFG.get("base_calls", 1)
_SAMPLE_PER_IP_PER_DAY = 10
_SAMPLE_EXACT_PATHS = {
    "/defi/token-security/{token_address}",
    "/wallets/{address}/portfolio",
    "/lending/aave/markets",
    "/dex/chains",
    "/memes/trending",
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
    (_browse_pattern(_e["path"]), _e) for _e in ORDERED
    if _is_sample_tier(_e)
]
SAMPLE_TIER_PATHS = sorted(
    _e["path"] for _e in ORDERED if _is_sample_tier(_e))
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
    # Per-wallet limit: base (default 1) raised only by the A/B
    # treatment and/or same-day buyer-claim credits, and capped
    # back to 1 unless BUYER_FUNNEL_EXTRA_SAMPLES_LOCAL_OK=1 (the
    # shared registry claim below cannot express slot 2+).
    _limit = _SAMPLE_PER_WALLET_PER_DAY
    if _BF is not None and (_BF_CFG.get("ab_enabled")
                            or _BF_CFG.get("claim_enabled")):
        try:
            _credits = (_bf_store().credits_for(wallet, "base")
                        if _BF_CFG.get("claim_enabled") else 0)
            _limit = _BF.effective_limit(wallet, "base", _BF_CFG,
                                         credits=_credits)
        except Exception as _exc:
            print(f"[buyer-funnel] limit failed: {_exc}",
                  file=sys.stderr)
            _limit = 1
    with _siwx_lock:
        if len(_sample_usage) > 20000:  # opportunistic prune
            for _k in [k for k in _sample_usage if k[0] != day]:
                _sample_usage.pop(_k, None)
        wkey = (day, "wallet", wallet.lower())
        ikey = (day, "ip", ip)
        if _sample_usage.get(wkey, 0) >= _limit:
            return False, "wallet"
        if _sample_usage.get(ikey, 0) >= _SAMPLE_PER_IP_PER_DAY:
            return False, "ip"
    # Cross-machine wallet cap: atomic claim in the shared
    # registry. None (unreachable) falls back to the local cap
    # above; False means another machine already served today's
    # sample. Done outside the lock — it is a network call.
    # Upstream-error refund (Dec 24, 2026): a sample that served
    # no data (non-200) is refunded locally; the shared registry
    # has no unclaim, so a refunded wallet retries against the
    # local cap only, at most _SAMPLE_MAX_REFUNDS times a day.
    with _siwx_lock:
        _refunded = (day, wallet.lower()) in _sample_skip_claim
        _used = _sample_usage.get(wkey, 0)
    # Shared-registry claim covers slot 1 only; slots 2+ exist
    # solely under the extra-samples-local gate above, where the
    # local count is authoritative (single-machine host).
    if _receipts is not None and not _refunded and _used == 0:
        _claimed = _receipts.claim_sample("base:" + wallet, day)
        if _claimed is False:
            with _siwx_lock:
                _sample_usage[wkey] = max(
                    _sample_usage.get(wkey, 0), _limit)
            return False, "wallet"
    with _siwx_lock:
        if _sample_usage.get(wkey, 0) >= _limit:
            return False, "wallet"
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
        _used_before = _sample_usage.get(
            (day, "wallet", wallet.lower()), 0)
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
    # Slot 2+ samples never claimed in the registry; releasing
    # would delete the slot-1 claim and leak an extra sample.
    if _receipts is not None and _used_before <= 1:
        try:
            _released = _receipts.release_sample("base:" + wallet, day)
        except Exception:
            _released = None
    if _released is None and _used_before <= 1:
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
            "UTC. Your second call can be half price on Base: "
            "a payer wallet's first 100 settled primary-USDC "
            "calls are 50% off (floor $0.01) via the accepts "
            "entry marked extra.introOffer='first100_50pct'; "
            "the sample does not consume it."),
        **({"buyerClaim": {
            "description": (
                "Optional: claim a buyer identity for this wallet "
                "(self-chosen label, contact optional) and get "
                "extra free sample credit today. Stored privately, "
                "never published."),
            "challenge": "POST /buyer-claim/challenge {address, "
                         "label, contact?}",
            "claim": "POST /buyer-claim {address, rail, message, "
                     "signature, label, contact} — or, with a SIWX "
                     "session token, POST /buyer-claim/session "
                     "{label, contact}. One claim per wallet per "
                     "UTC day.",
            "sampleCreditsOnClaimDay":
                _BF_CFG.get("claim_credits", 0),
        }} if _BF is not None and _BF_CFG.get("claim_enabled")
            else {}),
    }


# --- Buyer-claim handlers (Dec 28, 2026, Worker B) -------------------
# All 404 unless BUYER_CLAIM_ENABLED=1. Signature path is EIP-191
# (EVM rails) / ed25519 (Solana) via buyer_funnel; XRPL/Cardano
# wallets claim via their own rail's verified SIWX session (see
# buyer_funnel docstring) — on Base the session path below uses
# the existing /x402/connect token, whose wallet is taken from
# the verified session, never from the request body.

async def buyer_claim_challenge(request: Request):
    from fastapi.responses import JSONResponse
    if _BF is None or not _BF_CFG.get("claim_enabled"):
        return JSONResponse({"error": "not found"}, status_code=404)
    if not _bf_rate_ok(_client_ip(request)):
        return JSONResponse({"error": "rate limited"},
                            status_code=429)
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"error": "JSON body required"},
                            status_code=400)
    address = str(body.get("address") or "").strip()
    # This host serves the Base sample; claim credit is keyed to
    # the rail claimed on, so other rails claim on their own host
    # (module supports solana signature + xrpl/cardano session).
    if str(body.get("rail") or "base").strip().lower() != "base":
        return JSONResponse(
            {"error": "claim on the rail you sample on; this host "
                      "is Base"}, status_code=400)
    if not Web3.is_address(address):
        return JSONResponse(
            {"error": "'address' must be an EVM address"},
            status_code=400)
    try:
        ch = _BF.make_challenge(
            address, "base",
            label=str(body.get("label") or ""),
            contact=str(body.get("contact") or ""))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    ch["signing"] = ("Sign 'message' exactly (EIP-191 "
                     "personal_sign), then POST /buyer-claim. "
                     "No payment, no transaction, no gas.")
    return ch


async def buyer_claim(request: Request):
    from fastapi.responses import JSONResponse
    if _BF is None or not _BF_CFG.get("claim_enabled"):
        return JSONResponse({"error": "not found"}, status_code=404)
    if not _bf_rate_ok(_client_ip(request)):
        return JSONResponse({"error": "rate limited"},
                            status_code=429)
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"error": "JSON body required"},
                            status_code=400)
    if str(body.get("rail") or "base").strip().lower() != "base":
        return JSONResponse(
            {"error": "claim on the rail you sample on; this host "
                      "is Base"}, status_code=400)
    status, payload = _BF.verify_and_claim(
        _bf_store(), str(body.get("address") or ""), "base",
        str(body.get("message") or ""),
        str(body.get("signature") or ""),
        label=str(body.get("label") or ""),
        contact=str(body.get("contact") or ""), cfg=_BF_CFG)
    return JSONResponse(payload, status_code=status)


async def buyer_claim_session(request: Request):
    from fastapi.responses import JSONResponse
    if _BF is None or not _BF_CFG.get("claim_enabled"):
        return JSONResponse({"error": "not found"}, status_code=404)
    sess = _browse_session(request)
    if not sess:
        return JSONResponse(
            {"error": "valid SIWX session token required "
                      "(GET /x402/nonce, POST /x402/connect)"},
            status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    status, payload = _BF.record_session_claim(
        _bf_store(), sess["wallet"], "base",
        label=str(body.get("label") or ""),
        contact=str(body.get("contact") or ""), cfg=_BF_CFG)
    return JSONResponse(payload, status_code=status)


# --- SIWX handlers ----------------------------------------------------

async def siwx_nonce(request: Request):
    """GET /x402/nonce?address=0x... — free. Issues a ready-to-sign
    EIP-4361 message carrying a stateless HMAC-signed nonce (validates
    on any app machine) that expires in ~10 minutes."""
    from fastapi.responses import JSONResponse

    address = (request.query_params.get("address") or "").strip()
    if not Web3.is_address(address):
        return JSONResponse(
            {"error": "query parameter 'address' must be an EVM address"},
            status_code=400)
    address = _checksum(address)
    now = time.time()
    nonce = _siwx_make_nonce(address, now)
    with _siwx_lock:
        _siwx_prune_nonces(now)
    message = "\n".join([
        f"{_SIWX_DOMAIN} wants you to sign in with your Ethereum account:",
        address,
        "",
        "Sign in to Manteclaw x402 on Base to browse the catalog free "
        "for ~2 hours. This signature authorizes no payment and no "
        "transaction.",
        "",
        f"URI: {_SIWX_URI}",
        "Version: 1",
        f"Chain ID: {_SIWX_CHAIN_ID}",
        f"Nonce: {nonce}",
        f"Issued At: {_siwx_iso(now)}",
        f"Expiration Time: {_siwx_iso(now + _SIWX_NONCE_TTL_SECONDS)}",
    ])
    return {"nonce": nonce, "message": message}


async def siwx_connect(request: Request):
    """POST /x402/connect — free. Body {address, message, signature}.
    Verifies the SIWE message's stateless nonce (HMAC + expiry +
    address binding) and the signature against the address; returns a
    ~2h browse-session token."""
    from fastapi.responses import JSONResponse
    from eth_account import Account
    from eth_account.messages import encode_defunct

    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"error": "JSON body required"}, status_code=400)
    address = str(body.get("address") or "").strip()
    message = body.get("message")
    signature = body.get("signature")
    if not Web3.is_address(address) or not isinstance(message, str) \
            or not isinstance(signature, str):
        return JSONResponse(
            {"error": "body must carry address, message and signature"},
            status_code=400)
    address = _checksum(address)
    lines = message.split("\n")
    nonce_match = _re.search(r"^Nonce: (\S+)\s*$", message, _re.M)
    header_ok = bool(lines) and lines[0] == (
        f"{_SIWX_DOMAIN} wants you to sign in with your Ethereum account:")
    addr_ok = len(lines) > 1 and lines[1].strip().lower() == address.lower()
    chain_ok = _re.search(r"^Chain ID: 8453\s*$", message, _re.M) is not None
    if not (header_ok and addr_ok and chain_ok and nonce_match):
        return JSONResponse(
            {"error": "message is not the SIWE message issued for this address"},
            status_code=400)
    nonce = nonce_match.group(1)
    now = time.time()
    nonce_exp = _siwx_validate_nonce(nonce, address, now)
    with _siwx_lock:
        _siwx_prune_nonces(now)
        if nonce_exp is not None and nonce not in _siwx_consumed:
            # Best-effort one-shot: consume on attempt (this process
            # only; a cross-machine replay inside the TTL is not
            # prevented — see the _siwx_consumed note above).
            _siwx_consumed[nonce] = nonce_exp
        else:
            nonce_exp = None
    if nonce_exp is None:
        return JSONResponse(
            {"error": "unknown, expired or already-used nonce"}, status_code=400)
    try:
        recovered = Account.recover_message(
            encode_defunct(text=message), signature=signature)
    except Exception:
        recovered = None
    if not recovered or recovered.lower() != address.lower():
        return JSONResponse(
            {"error": "signature does not recover to the address"},
            status_code=401)
    token, exp = _siwx_issue_token(address)
    return {
        "token": token,
        "address": address,
        "expiresAt": _siwx_iso(exp),
        "chain": "eip155:8453",
        "browseTierRoutes": len(BROWSE_TIER_PATHS),
        "freeSample": _free_sample_terms(),
        "usage": "Send 'Authorization: Bearer <token>' (or header "
                 "'X-Browse-Session: <token>') on browse-tier routes "
                 "to call them free for the session. All other routes "
                 "still require x402 payment.",
    }


# --- Workstream D builders (registry-derived at request time) ---------

def _registry_categories():
    cats = {}
    for _e in ORDERED:
        cats.setdefault(_e["category"], []).append(_e)
    return cats


def _example_url(entry):
    """A callable example URL for a registry entry (Bazaar example
    values substituted for path params, same picker as the info docs)."""
    url = entry["path"]
    _sig = inspect.signature(entry["handler"]).parameters
    for _pname in _re.findall(r"\{(\w+)\}", entry["path"]):
        _param = _sig.get(_pname)
        url = url.replace(
            "{" + _pname + "}",
            str(_bazaar_example(
                entry, _pname, _param.annotation if _param else str)))
    return PUBLIC_ORIGIN + url


def _skill_md_text() -> str:
    cats = _registry_categories()
    assets = ", ".join(
        _a["symbol"] for _a in _catalog()["accepted_assets"])
    lines = [
        "---",
        "name: manteclaw-x402-base",
        "description: Manteclaw x402 pay-per-call data catalog on Base "
        f"(eip155:8453) — {len(ORDERED)} endpoints: token, DEX, DeFi, chain, wallet, "
        "lending, oracle, governance, NFT, prediction-market and premium "
        "composite data. x402 v2 payment; SIWX browse-free sessions for "
        "the browse tier.",
        "---",
        "",
        "# Manteclaw x402 — Base catalog",
        "",
        f"{len(ORDERED)} pay-per-call data endpoints on Base "
        "(eip155:8453), served from " + PUBLIC_ORIGIN + ". Every call is "
        "a plain HTTPS GET; there are no accounts and no API keys.",
        "",
        "## How payment works",
        "",
        "- Protocol: x402 v2, scheme `exact`, network `eip155:8453`. "
        "Call any endpoint unpaid and the 402 response carries the "
        "payment terms (also mirrored in the response body); pay and "
        "retry with the payment header.",
        f"- Accepts: {assets} (primary USDC, plus EURC and extra-token "
        "accepts priced from live FX).",
        "- Facilitator routing: CDP-first (DualFacilitatorClient), with "
        "PayAI and further facilitators as fallback.",
        f"- Payee: {WALLET_ADDRESS}",
        "- Prices: $0.01–$0.02 standard routes; premium composite "
        "reports under /premium/ at $0.05–$0.50.",
        "",
        "## Intro discount (first 100 calls, 50% off)",
        "",
        "Every route advertises one extra accepts entry: the primary "
        "Base USDC accept at half price (floored at $0.01), marked "
        "`extra.introOffer = 'first100_50pct'`. A payer wallet's first "
        "100 SETTLED discounted calls are half price; the gate is "
        "enforced server-side at verify time (our own wallets are "
        "ineligible). Pay the discounted accept exactly as a normal "
        "x402 payment — no sign-up needed.",
        "",
        "## Browse free with SIWX (sign-in with Ethereum)",
        "",
        "Browse-tier routes (the <= $0.01 catalog/search/screener/"
        "basic-lookup reads listed below) can be called FREE for a "
        "~2-hour session after one wallet signature:",
        "",
        "1. `GET /x402/nonce?address=0x...` (free) returns a "
        "ready-to-sign EIP-4361 message.",
        "2. Sign the message with the wallet (off-chain, no gas, no "
        "transaction).",
        "3. `POST /x402/connect` with `{address, message, signature}` "
        "returns a session token.",
        "4. Send `Authorization: Bearer <token>` (or header "
        "`X-Browse-Session: <token>`) on browse-tier routes — they run "
        "with no payment. Budgets: 120 free browse calls per wallet per UTC day, "
        "~30/minute per wallet; past the budget the normal 402 flow "
        "applies. Error responses (HTTP >= 400) do not consume "
        "the browse budget.",
        "",
        "Composition: browse-free calls never create a payment, so "
        "they never consume intro-discount calls (the discount applies "
        "to paid calls only), and a session gives NO benefit on "
        "non-browse routes — premium and > $0.01 routes still answer "
        "402 in-session.",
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
        "## Endpoint categories",
        "",
    ]
    for _cat in sorted(cats, key=lambda c: (-len(cats[c]), c)):
        _entries = cats[_cat]
        _examples = ", ".join("`" + _e["path"] + "`" for _e in _entries[:3])
        lines.append(
            f"- **{_cat}** ({len(_entries)} endpoints): {_examples}")
    lines += [
        "",
        "## Browse tier (free in-session)",
        "",
        f"{len(BROWSE_TIER_PATHS)} routes at <= $0.01 are browse-tier: "
        + ", ".join("`" + _p + "`" for _p in BROWSE_TIER_PATHS),
        "",
        "## Discovery",
        "",
        f"- Full manifest (all routes + accepts): {PUBLIC_ORIGIN}/.well-known/x402",
        f"- Agent card (A2A): {PUBLIC_ORIGIN}/.well-known/agent.json",
        f"- MCP descriptor: {PUBLIC_ORIGIN}/mcp.json",
        f"- Human catalog: {PUBLIC_ORIGIN}/catalog",
        f"- This file: {PUBLIC_ORIGIN}/skill.md",
        f"- Free bug reports: POST {PUBLIC_ORIGIN}/bug-report "
        f"(schema: GET {PUBLIC_ORIGIN}/bug-report) — signed "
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
        "MCP Lite is the MCP surface for all Manteclaw catalogs: "
        "https://manteclaw-mcp-lite.fly.dev/mcp — its free tools never "
        "overlap the paid endpoints; browse the manifest above first, "
        "then pay per call for the data itself.",
        "",
        '',
        '## CAIP-2 / CAIP-10 identifiers (valid + failure examples)',
        '',
        'Network ids in payment terms are CAIP-2 (`namespace:reference`);',
        'account ids are CAIP-10 (`namespace:reference:address`). A',
        'validator should accept the valid forms and reject each failure',
        'class below — do not silently normalise a failure into a match.',
        '',
        'Valid CAIP-2 (the five Manteclaw rails): `eip155:8453` (Base),',
        '`eip155:137` (Polygon),',
        '`solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp` (Solana), `xrpl:0`',
        '(XRPL), `cardano:mainnet` (Cardano).',
        'Valid CAIP-10: `eip155:8453:0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913`',
        '(Base USDC contract as an account id).',
        '',
        'Failure examples (all must be rejected):',
        '- Malformed / missing reference: `eip155:` , `eip155`, `:8453`,',
        '  `eip155:8453:extra:segments` as a CAIP-2 id.',
        '- Wrong namespace for the chain (version/namespace mismatch):',
        '  `base:8453` or `polygon:137` — friendly chain names are not',
        '  CAIP-2 namespaces; the EVM namespace is `eip155`.',
        '- Reference mismatch: the Base Sepolia chain id is not Base mainnet',
        '  mainnet (`eip155:8453`) — a well-formed id for the wrong',
        '  network must not validate as this rail.',
        '- CAIP-10 with a truncated/invalid address:',
        '  `eip155:8453:0x833589fCD6` (not a 20-byte address), or an',
        '  address from another namespace pasted under `eip155:8453:`.',
        '- Empty/whitespace or URL forms: ``, ` eip155:8453 `,',
        '  `https://manteclaw-x402.fly.dev` are not chain ids.',
        '',
        '## Counts, windows and as-of dates (convention)',
        '',
        'Every count we publish carries its window and as-of beside it:',
        'composite responses include an `as_of_index` (one as-of or',
        'range per section) and a `counts_window`/`window` block naming',
        "each count's date window (e.g. all-time through the snapshot",
        'as-of, trailing 7d from/to, last_24h/last_7d/last_30d ending',
        'at the read time). A count without a printed window/as-of is',
        'not a baseline — do not rank chains or venues on it.',
        "## Sister catalogs",
        "",
        "- Solana: https://manteclaw-x402-solana.fly.dev",
        "- XRPL: https://manteclaw-x402-xrpl.fly.dev",
        "- Cardano: https://manteclaw-x402-cardano.fly.dev",
        "- Polygon: https://manteclaw-x402-polygon.fly.dev",
        "",
    ]
    return "\n".join(lines)


def _agent_card() -> dict:
    cats = _registry_categories()
    skills = []
    for _cat in sorted(cats):
        _entries = cats[_cat]
        _tags = sorted({t for _e in _entries for t in _e["tags"]})
        skills.append({
            "id": f"manteclaw-{_cat}",
            "name": _cat.replace("-", " ").title(),
            "description": (
                f"{len(_entries)} pay-per-call {_cat} endpoints on Base "
                "via x402 v2 (USDC and other accepts, eip155:8453)."),
            "tags": ["eip155:8453", "x402", "base"] + _tags[:6],
            "examples": [_example_url(_e) for _e in _entries[:3]],
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        })
    return {
        "protocolVersion": "0.3.0",
        "id": "manteclaw-x402-base",
        "name": "Manteclaw",
        # True A2A Registry registration time: the listing was
        # submitted and confirmed on Dec 12, 2026, 20:10-20:11 EST
        # ("Agent Registered Successfully", read-back verified).
        "registered_at": "2026-12-12T20:11:00-05:00",
        "description": (
            "Manteclaw x402 pay-per-call data catalog on Base: "
            f"{len(ORDERED)} endpoints covering token, DEX, DeFi, "
            "chain, wallet, lending, oracle, governance, NFT, "
            "prediction-market and premium composite data, paid per "
            "call in USDC (plus EURC and extra-token accepts) via "
            "x402 v2."),
        "summary": f"{len(ORDERED)} pay-per-call data endpoints on Base via x402 v2.",
        "category": "data",
        "tags": ["x402", "base", "eip155:8453", "pay-per-call", "defi",
                 "token-data"],
        "url": PUBLIC_ORIGIN,
        "preferredTransport": "HTTP+JSON",
        "provider": {"organization": "Manteclaw", "url": PUBLIC_ORIGIN},
        "version": "5.3.0",
        "documentationUrl": PUBLIC_ORIGIN + "/skill.md",
        "skillsUrl": PUBLIC_ORIGIN + "/skill.md",
        "skillUrl": PUBLIC_ORIGIN + "/skill.md",
        "openApiUrl": PUBLIC_ORIGIN + "/openapi.json",
        "proofWall": "https://manteclaw-x402-registry.fly.dev/proof",
        "payerLeaderboard":
            "https://manteclaw-x402-registry.fly.dev/payers",
        "a2aProof":
            "https://manteclaw-x402-registry.fly.dev/a2a-proof",
        "changelog": "https://manteclaw-x402-registry.fly.dev/changelog",
        "supportedInterfaces": [
            {
                "url": PUBLIC_ORIGIN + "/a2a",
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0",
            },
            {
                "url": PUBLIC_ORIGIN + "/a2a",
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
            "x402": {
                "version": 2,
                "network": "eip155:8453",
                "scheme": "exact",
                "introDiscount": INTRO_OFFER,
                "browseFreeSessions": {
                    "mechanism": "SIWX (EIP-4361) sign-in",
                    "connect": PUBLIC_ORIGIN + "/x402/connect",
                    "nonce": PUBLIC_ORIGIN + "/x402/nonce",
                    "sessionTtlSeconds": _SIWX_SESSION_TTL_SECONDS,
                    "browseTierRoutes": len(BROWSE_TIER_PATHS),
                    "maxFreeCallsPerSession": _BROWSE_MAX_CALLS_PER_SESSION,
                },
                "freeSample": _free_sample_terms(),
            },
            # A2A Registry Extension v1 (Dec 12, 2026): declares payment
            # capabilities so the Global A2A Registry indexes this agent
            # under its x402 payment filters (previously "Unknown").
            "extensions": [
                {
                    "uri": "https://github.com/google-a2a/a2a-x402/v0.1",
                    "description": "Supports payments using the x402 protocol for on-chain settlement.",
                    "required": False,
                    "params": {"x402Version": 2, "a2aVersion": "0.3.0",
                               "endpoint": PUBLIC_ORIGIN + "/a2a"},
                },
                {
                    "uri": "https://a2a-registry.org/extensions/registry/v1",
                    "required": False,
                    "params": {
                        "payment": {
                            "model": "paid",
                            "protocols": ["x402"],
                            "direction": "inbound",
                            "rails": [
                                {
                                    "network": "base",
                                    "token": "USDC",
                                    "type": "stablecoin",
                                    "protocol": "x402",
                                    "caip2": "eip155:8453",
                                    "contractAddress":
                                        "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
                                },
                                {
                                    "network": "base",
                                    "token": "EURC",
                                    "type": "stablecoin",
                                    "protocol": "x402",
                                    "caip2": "eip155:8453",
                                    "contractAddress":
                                        "0x60a3E35Cc302bFA44Cb288Bc5a4F316Fdb1adb42",
                                },
                            ],
                        }
                    },
                }
            ],
        },
        "securitySchemes": {
            "x402PaymentSignature": {
                "type": "apiKey",
                "in": "header",
                "name": "PAYMENT-SIGNATURE",
                "description": (
                    "x402 v2 payment signature for paid calls. "
                    "Browse-tier routes alternatively accept a SIWX "
                    "browse-session token (Authorization: Bearer or "
                    "X-Browse-Session) obtained from POST /x402/connect."),
            }
        },
        "security": [{"x402PaymentSignature": []}],
        "securityRequirements": [{"x402PaymentSignature": []}],
        # Legacy v0.3 registry payment metadata (A2A Registry reads these
        # as a fallback to the v1 extension above).
        "metadata": {
            "registryPaymentModel": "paid",
            "registryPaymentDirection": "inbound",
            "registryPaymentProtocols": "x402",
            "registryPaymentRails": "eip155:8453:usdc,eip155:8453:eurc",
        },
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": skills,
    }


def _mcp_descriptor() -> dict:
    return {
        "version": 1,
        "name": "manteclaw-x402-base",
        "displayName": "Manteclaw x402 — Base",
        "description": (
            "MCP descriptor for the Manteclaw x402 Base catalog "
            f"({len(ORDERED)} pay-per-call endpoints on eip155:8453). "
            "The MCP surface is MCP Lite, shared by all Manteclaw "
            "catalogs."),
        "homepage": PUBLIC_ORIGIN,
        "documentationUrl": PUBLIC_ORIGIN + "/skill.md",
        "serverCardUrl": PUBLIC_ORIGIN + "/mcp.json",
        "oauthAuthorizationServer": None,
        "instructions": (
            "Browse the catalog first: the full manifest is at "
            + PUBLIC_ORIGIN + "/.well-known/x402 and the agent guide "
            "at " + PUBLIC_ORIGIN + "/skill.md. MCP Lite's free tools "
            "never overlap the paid endpoints — use them for discovery, "
            "then call the paid Base endpoints directly over HTTPS "
            "with x402 payment (or a SIWX browse session for "
            "browse-tier routes)."),
        "publisher": {"name": "Manteclaw", "url": PUBLIC_ORIGIN},
        "endpoint": "https://manteclaw-mcp-lite.fly.dev/mcp",
        "mcpServers": {
            "manteclaw": {
                "url": "https://manteclaw-mcp-lite.fly.dev/mcp",
                "transport": "streamable-http",
            }
        },
        "service": {
            "name": "Manteclaw x402 — Base",
            "description": (
                "x402 v2 pay-per-call data APIs on Base (eip155:8453), "
                "USDC primary with EURC and extra-token accepts."),
            "gatewayUrl": PUBLIC_ORIGIN,
        },
        "streamableHttp": {
            "endpoint": "https://manteclaw-mcp-lite.fly.dev/mcp",
        },
        "transport": {
            "type": "streamable-http",
            "endpoint": "https://manteclaw-mcp-lite.fly.dev/mcp",
        },
        "capabilities": {"tools": True, "resources": False, "prompts": False},
    }


async def skill_md():
    """GET /skill.md — free agent-ingest guide, registry-derived."""
    from fastapi.responses import PlainTextResponse

    return PlainTextResponse(_skill_md_text(), media_type="text/markdown")


async def agent_card():
    """GET /.well-known/agent.json — free A2A-style agent card."""
    return _agent_card()


async def mcp_descriptor():
    """GET /mcp.json — free MCP descriptor (MCP Lite surface)."""
    return _mcp_descriptor()


# Create FastAPI app
app = FastAPI(title="Manteclaw x402 service", version=SERVICE_VERSION, docs_url=None, redoc_url=None)

# Extensionless x402 discovery document. Agent402 probes /.well-known/x402
# (no extension) and expects JSON. StaticFiles serves an extensionless
# file as application/octet-stream, which the probe rejects, so serve it
# explicitly as JSON. This route is registered BEFORE the StaticFiles
# mount below so it takes precedence for this one path.
_WELL_KNOWN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".well-known")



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

@app.get("/.well-known/x402", include_in_schema=False)
async def well_known_x402():
    """Serve the generated x402 discovery manifest at the
    extensionless path (see _catalog() above)."""
    return _x402_manifest_response(_catalog)


@app.get("/.well-known/x402.json", include_in_schema=False)
async def well_known_x402_json():
    """Same generated manifest at the .json path. Registered BEFORE
    the StaticFiles mount below so it takes precedence over the old
    static file for this one path; every other .well-known file
    (agent-catalog.json, verification files) is still served by the
    mount, untouched."""
    return _x402_manifest_response(_catalog)


async def receipt_key():
    material = _receipts.public_material() if _receipts else None
    if material is None:
        from fastapi.responses import JSONResponse

        return JSONResponse(
            {"error": "signed receipts are not enabled on this service"},
            status_code=503)
    return material

async def receipt_retrieval(request: Request):
    """GET /receipt - caller-facing retrieval of a settled call's
    signed receipt (advisement item 1, Dec 19, 2026). Keyed by
    call_id, fingerprint or settlement_hash; authenticated by
    presenting the original payment header (receipts.retrieve).
    Returns only the receipt - never the paid response body."""
    from fastapi.responses import JSONResponse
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

async def receipt_counts(request: Request):
    """GET /receipt-counts - exercised / settled / receipts-issued
    counts per window for this rail (advisement item 2)."""
    from fastapi.responses import JSONResponse
    if _receipts is None:
        return JSONResponse(
            {"error": "signed receipts are not enabled on this service"},
            status_code=503)
    return _receipts.counts()




# A2A x402 handshake (Dec 23, 2026): JSON-RPC message/send returns
# payment terms inside the task (input-required, x402.payment.required
# with x402Version 2 matching the declared a2a-x402 v0.1 extension);
# payment-submitted message settles via the normal paid route.
_A2A_TASKS = {}
_A2A_EXT = "https://github.com/google-a2a/a2a-x402/v0.1"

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
    metadata = {**metadata, "taskCreated": bool(task_created),
                "rejectionStage": rejection_stage}
    t = {"kind": "task", "id": task_id, "contextId": task_id,
         "status": {"state": state, "message": {
             "kind": "message", "role": "agent", "messageId": str(uuid.uuid4()),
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


async def a2a_rpc(request: Request):
    from fastapi.responses import JSONResponse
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
        return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {
            "code": -32000, "message": "rate limited"}}, status_code=429)
    try:
        if int(request.headers.get("content-length") or 0) > 262144:
            return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {
                "code": -32600, "message": "request too large"}},
                status_code=413)
    except ValueError:
        pass
    def rpc(result):
        if str(request.headers.get("a2a-version") or "").startswith("1."):
            result = _a2a_v1_shape(result)
        r = JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})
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
        return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {
            "code": -32001, "message": "Task not found"}})
    if method not in ("message/send", "SendMessage", "tasks/send"):
        return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {
            "code": -32601, "message": "method not found; use SendMessage (A2A 1.0) or message/send (0.3)"}})
    _params = body.get("params")
    _params = _params if isinstance(_params, dict) else {}
    msg = _params.get("message")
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
    payload = meta.get("x402.payment.payload") or data.get("x402.payment.payload")
    if not isinstance(payload, (dict, str)) or \
            (isinstance(payload, str) and len(payload) > 131072):
        payload = None
    task_id = msg.get("taskId") or data.get("taskId")
    task_id = task_id[:8192] if isinstance(task_id, str) else None
    if payload and task_id and (task_id in _A2A_TASKS or "." in str(task_id)):
        if task_id in _A2A_TASKS:
            path, query = _A2A_TASKS.pop(task_id)
        else:
            try:
                _d = json.loads(base64.urlsafe_b64decode(
                    str(task_id).split(".", 1)[1] + "=="))
                path, query = _d["path"], _d.get("query") or {}
            except Exception:
                path, query = "/dex/chains", {}
        # Audit Dec 27, 2026: taskId is unsigned base64; never trust
        # its path (host-confusion SSRF + payment-header exfiltration
        # via "@attacker/..." or "//attacker/..."). Allowlist shape.
        import re as _a2a_re
        if (not isinstance(path, str)
                or not _a2a_re.fullmatch(
                    r"/[A-Za-z0-9][A-Za-z0-9/_.-]*", path)
                or ".." in path or "//" in path):
            path, query = "/dex/chains", {}
        if (not isinstance(query, dict) or len(query) > 20
                or any(not isinstance(k, str)
                       or not isinstance(v, (str, int, float, bool))
                       for k, v in query.items())):
            query = {}
        hdr = base64.b64encode(json.dumps(payload).encode()).decode()
        if len(hdr) > 131072:
            return rpc(_a2a_task(task_id, "failed",
                "Payment payload too large.", {
                "x402.payment.status": "payment-failed",
                "x402Version": 2}, rejection_stage="verify"))
        try:
            _status, _hdrs, _text = await _a2a_fetch(
                PUBLIC_ORIGIN + path, query,
                {"PAYMENT-SIGNATURE": hdr}, 60)
        except Exception:
            _status, _hdrs, _text = 502, {}, ""
        if _status != 200:
            return rpc(_a2a_task(task_id, "failed",
                "Payment settlement failed.", {
                "x402.payment.status": "payment-failed",
                "x402Version": 2, "httpStatus": _status,
                "detail": _text[:500]}, rejection_stage=_a2a_rejection_stage(_text, _status)))
        receipt = {}
        pr = _hdrs.get("payment-response") or _hdrs.get("x-payment-response")
        if pr:
            try:
                receipt = json.loads(base64.b64decode(pr))
            except Exception:
                receipt = {"raw": pr}
        if not pr or (isinstance(receipt, dict)
                      and receipt.get("success") is False):
            return rpc(_a2a_task(task_id, "failed",
                "No settlement proof in payment response.", {
                "x402.payment.status": "payment-failed",
                "x402Version": 2, "httpStatus": _status},
                rejection_stage="settle"))
        try:
            result_data = json.loads(_text)
        except Exception:
            result_data = {"raw": _text[:2000]}
        return rpc(_a2a_task(task_id, "completed",
            "Payment completed. Result attached.", {
            "x402.payment.status": "payment-completed", "x402Version": 2,
            "x402.payment.receipts": [receipt]},
            artifacts=[{"artifactId": str(uuid.uuid4()), "name": "result",
                        "parts": [{"kind": "data", "data": result_data}]}]))
    # New task: resolve requested path
    inp = data.get("input") or data.get("params") or data.get("arguments") or {}
    if not isinstance(inp, dict):
        inp = {}
    path = inp.get("path") or data.get("path") or data.get("resource")
    query = inp.get("query") or inp.get("queryParams") or {}
    if not path:
        m = _re.search(r"(/[a-z0-9][a-z0-9/_-]*)", text)
        path = m.group(1) if m else "/dex/chains"
    import re as _a2a_re2
    if (not isinstance(path, str)
            or not _a2a_re2.fullmatch(r"/[A-Za-z0-9][A-Za-z0-9/_.-]*", path)
            or ".." in path or "//" in path):
        path = "/dex/chains"
    if (not isinstance(query, dict) or len(query) > 20
            or any(not isinstance(k, str)
                   or not isinstance(v, (str, int, float, bool))
                   for k, v in query.items())):
        query = {}
    try:
        _status, _hdrs, _text = await _a2a_fetch(
            PUBLIC_ORIGIN + path, query, {}, 30)
    except Exception:
        _status, _hdrs, _text = 502, {}, ""
    if _status != 402:
        return rpc(_a2a_task(str(uuid.uuid4()), "failed",
            f"No payment terms for {path} (HTTP {_status}).",
            {"x402.payment.status": "payment-failed", "x402Version": 2}, rejection_stage="terms_unavailable"))
    try:
        terms = json.loads(_text)
    except Exception:
        terms = {}
    if not isinstance(terms, dict):
        terms = {}
    task_id = str(uuid.uuid4()) + "." + base64.urlsafe_b64encode(
        json.dumps({"path": path, "query": query}).encode()
    ).decode().rstrip("=")
    while len(_A2A_TASKS) >= 1000:
        _A2A_TASKS.pop(next(iter(_A2A_TASKS)), None)
    _A2A_TASKS[task_id] = (path, query)
    return rpc(_a2a_task(task_id, "input-required",
        "Payment is required. Submit x402.payment.payload with this taskId.",
        {"x402.payment.status": "payment-required",
         "x402.payment.required": {
             "x402Version": terms.get("x402Version", 2),
             "resource": terms.get("resource"),
             "accepts": terms.get("accepts", [])}}, task_created=True))

# Workstream D+E routes (Dec 10, 2026) — all FREE, registered before
# the StaticFiles mount so /.well-known/agent.json wins over the mount
# (the mount would 404 it). The middleware exempts these paths from
# payment explicitly (HEALTH_PATHS / the /.well-known/ prefix below).
app.add_api_route("/skill.md", skill_md, methods=["GET"], include_in_schema=False)

# AI catalog discovery (ARD, Dec 23, 2026, Alex approved): /llms.txt
# reading layer; /.well-known/ard.json + ai-catalog.json are static
# files in .well-known/ served by the mount below. All three are
# generated from the live rail catalogs by
# ai-catalog/generate_ai_catalog.py — regenerate, never hand-edit.
_LLMS_TXT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "llms.txt")


async def llms_txt():
    """GET /llms.txt — free AI-catalog knowledge index."""
    from fastapi.responses import PlainTextResponse
    try:
        with open(_LLMS_TXT_PATH, encoding="utf-8") as fh:
            text = fh.read()
        # Single source: the Base count in llms.txt is a placeholder
        # filled from the live paid registry at serve time, so it can
        # never drift from /health, / and the manifest again (it read
        # 234 vs the live 233 on Dec 26, 2026). Other rails' counts
        # in the file are refreshed by ai-catalog/generate_ai_catalog.py
        # from each rail's /health paid_endpoints.
        text = text.replace("__BASE_PAID_ENDPOINTS__", str(len(ORDERED)))
        return PlainTextResponse(text, media_type="text/plain")
    except OSError:
        return PlainTextResponse("llms.txt unavailable", status_code=503)


app.add_api_route("/llms.txt", llms_txt, methods=["GET"],
                  include_in_schema=False)
app.add_api_route("/.well-known/agent.json", agent_card, methods=["GET"],
                  include_in_schema=False)
# A2A v1.0 well-known path (Global A2A Registry, Dec 12, 2026): same card
# as agent.json, served at the v1.0 name so v1.0 discovery finds it.
app.add_api_route("/.well-known/agent-card.json", agent_card, methods=["GET"],
                  include_in_schema=False)
app.add_api_route("/.well-known/receipt-key", receipt_key, methods=["GET"],
                  include_in_schema=False)
app.add_api_route("/receipt", receipt_retrieval, methods=["GET"],
                  include_in_schema=False)
app.add_api_route("/receipt-recovery/challenge", receipt_recovery_challenge, methods=["POST"],
                  include_in_schema=False)
app.add_api_route("/receipt-recovery/redeem", receipt_recovery_redeem, methods=["POST"],
                  include_in_schema=False)
app.add_api_route("/receipt-counts", receipt_counts, methods=["GET"],
                  include_in_schema=False)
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


app.add_api_route("/a2a", a2a_rpc, methods=["POST"], include_in_schema=False)
app.add_api_route("/v1/tasks/{task_id}", a2a_task_lookup, methods=["GET"], include_in_schema=False)
app.add_api_route("/", a2a_rpc, methods=["POST"], include_in_schema=False)
app.add_api_route("/mcp.json", mcp_descriptor, methods=["GET"], include_in_schema=False)
app.add_api_route("/x402/nonce", siwx_nonce, methods=["GET"], include_in_schema=False)
app.add_api_route("/x402/connect", siwx_connect, methods=["POST"], include_in_schema=False)
app.add_api_route("/buyer-claim/challenge", buyer_claim_challenge, methods=["POST"], include_in_schema=False)
app.add_api_route("/buyer-claim", buyer_claim, methods=["POST"], include_in_schema=False)
app.add_api_route("/buyer-claim/session", buyer_claim_session, methods=["POST"], include_in_schema=False)


# Serve the discovery + verification files for free (no payment):
# /.well-known/x402.json, /.well-known/agent-catalog.json, and
# /.well-known/aipaygen-verify.txt (AiPayGen site verification).
# These MUST be public — agents and directories read them unpaid.
if os.path.isdir(_WELL_KNOWN_DIR):
    app.mount("/.well-known", StaticFiles(directory=_WELL_KNOWN_DIR), name="well-known")

# Build x402 middleware once and register it
x402_mw = payment_middleware(routes, server)


@app.on_event("startup")
async def _eurc_fx_refresher():
    """Keep the EURC FX cache fresh (hourly) for the dynamic prices."""
    if _EURC_LIVE:
        asyncio.create_task(_eurc_fx_refresh_loop())


@app.on_event("startup")
async def _fd_xrp_fx_refresher():
    """Keep the front-door XRP/USD cache fresh (hourly)."""
    if FRONTDOOR_ENABLED and _FD_XRP_LIVE:
        asyncio.create_task(_fd_xrp_fx_refresh_loop())


@app.on_event("startup")
async def _xtoken_fx_refresher():
    """Keep the extra-token FX caches fresh (hourly) for the dynamic prices."""
    if any(_tcfg["live"] for _tcfg in _EXTRA_TOKENS.values()):
        asyncio.create_task(_xtoken_fx_refresh_loop())

# Paths that must answer without payment. /health is the liveness probe
# used by the service manager and monitors: it must never return 402,
# or the manager will keep restarting a healthy service.
# /.well-known/* is also free: discovery files (x402.json,
# agent-catalog.json) and the AiPayGen site-verification file must be
# readable unpaid, or directories cannot index or verify the service.
# / is the landing page: directories (e.g. Agent402) probe the bare root
# and require a 200, not a 404.
# /catalog is the public shareable catalog page (LinkedIn): it must load
# free, or nobody can open the link.
HEALTH_PATHS = {"/health", "/", "/catalog", "/skill.md", "/llms.txt", "/mcp.json",
                "/x402/nonce", "/x402/connect", "/a2a", "/bug-report",
                "/buyer-claim/challenge", "/buyer-claim",
                "/buyer-claim/session"}


# AiPayGen gateway-secret bypass. AiPayGen charges the buyer, then forwards
# the call to the upstream carrying the header
# `x-aipaygen-gateway-secret` set to that gateway route's secret (shown once
# at route creation; ours are captured in
# ~/workspace/aipaygen/gateway-secrets.json and injected here ONLY via the
# AIPAYGEN_GATEWAY_SECRETS Fly secret — never in source control).
# A request whose header matches (constant-time) a secret registered for
# its exact path is served without payment; any other request falls through
# to the normal x402 flow and gets the identical 402 terms.
# Env format: JSON object {"/exact/path": "secret"} or
# {"/exact/path": ["secret", ...]} (several gateway routes can share one
# upstream path, e.g. /dex/volume).
def _load_aipaygen_secrets():
    raw = os.environ.get("AIPAYGEN_GATEWAY_SECRETS", "")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except Exception:
        print("[aipaygen] AIPAYGEN_GATEWAY_SECRETS is not valid JSON; bypass disabled")
        return {}
    out = {}
    for path, val in data.items():
        vals = val if isinstance(val, list) else [val]
        out[path] = [v.encode() for v in vals if isinstance(v, str) and v]
    return {k: v for k, v in out.items() if v}


_AIPAYGEN_SECRETS = _load_aipaygen_secrets()
print(f"[aipaygen] gateway-secret bypass armed for {len(_AIPAYGEN_SECRETS)} paths")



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
        "introOffer": {
            "marker": "first100_50pct",
            "terms": (
                "Your second call can be half price: a payer "
                "wallet's first 100 settled calls on the primary "
                "USDC accept are 50% off (floor $0.01) on Base. "
                "Pick the accepts entry marked "
                "extra.introOffer='first100_50pct' in the 402; "
                "the sample does not consume it."),
        },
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


@app.middleware("http")
async def x402_middleware(request: Request, call_next):
    # AWS Marketplace Agentic Commerce: a request whose AWS payment
    # token was already verified by the AWS middleware (which runs
    # outside this one) carries the scope flag; let it straight
    # through to the handler. The flag is only ever set by
    # aws_agentic_commerce after cryptographic token verification.
    if request.scope.get("aws_payment_verified"):
        return await call_next(request)
    if request.url.path in HEALTH_PATHS or request.url.path.startswith("/.well-known/"):
        return await call_next(request)
    # AiPayGen gateway bypass: a request carrying the gateway secret
    # registered for its exact path has already been paid for on
    # AiPayGen's side — serve it. Header presence alone never suffices;
    # the value must match in constant time. Anything else falls through
    # to the normal payment flow untouched.
    _gw_secret = request.headers.get("x-aipaygen-gateway-secret")
    if _gw_secret:
        for _known in _AIPAYGEN_SECRETS.get(request.url.path, ()):
            if hmac.compare_digest(_gw_secret.encode(), _known):
                return await call_next(request)
    # SIWX browse-free session (Dec 10, 2026, Workstream E): a request
    # with a valid session token to a BROWSE-TIER route, within the
    # per-wallet budgets, is served without payment — the Bitrefill
    # connect-once mechanic. Invalid/expired token, non-browse route,
    # or exhausted budget: untouched fall-through to the identical 402
    # flow. Browse-free calls create no payment, so they never touch
    # the Phase B intro-discount counts.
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
                    if _resp.status_code < 400:
                        _bf_record("sample", _ssess["wallet"],
                                   path=request.url.path)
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
                        + PUBLIC_ORIGIN + "/catalog"),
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
    _ext_bucket = []
    _ext_token = _EXTENSION_RESPONSES_CTX.set(_ext_bucket)
    try:
        response = await x402_mw(request, call_next)
    finally:
        _EXTENSION_RESPONSES_CTX.reset(_ext_token)
    if _ext_bucket and not response.headers.get("extension-responses"):
        response.headers["EXTENSION-RESPONSES"] = _ext_bucket[-1]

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
    # The SDK returns 402s with an EMPTY {} JSON body: the payment terms
    # live only in the base64 `payment-required` header. Body-based
    # validators (e.g. Market402) read the body and score an empty one
    # 5/10, so mirror the header's decoded PaymentRequired JSON into the
    # body — identical terms in both places, header and status untouched.
    # Only an empty body is replaced (a richer SDK error body is kept),
    # and HEAD is skipped: a HEAD response must not carry a body.
    # x402 >= 2.30 fills the unpaid-challenge body with the stub
    # {"error": "Payment required"} instead of leaving it empty; treat
    # that exact stub as replaceable too (a verify-failure 402 carries
    # a real error reason, never this literal, so it is kept).
    if response.status_code == 402 and request.method != "HEAD":
        pr_header = response.headers.get("payment-required")
        body = getattr(response, "body", b"") or b""
        _body_replaceable = body.strip() in (b"", b"{}")
        if not _body_replaceable:
            try:
                _body_replaceable = (
                    json.loads(body) == {"error": "Payment required"})
            except Exception:
                _body_replaceable = False
        if pr_header and _body_replaceable:
            try:
                terms = json.loads(base64.b64decode(pr_header))
            except Exception:
                terms = None
            if isinstance(terms, dict) and terms.get("accepts"):
                from fastapi.responses import JSONResponse

                if _sample_note is not None:
                    terms["freeSample"] = _sample_note

                headers = {
                    k: v
                    for k, v in response.headers.items()
                    if k.lower() not in ("content-length", "content-type")
                }
                return JSONResponse(content=terms, status_code=402, headers=headers)
    # Signed receipts: attach to settled paid responses (additive —
    # the body is never altered) and record the settlement.
    if _fp and response.status_code == 200 and \
            request.url.path != "/receipt":
        response = await _receipts.attach(
            request, response, rail_default="base",
            network_hint="eip155:8453", pay_to_default=WALLET_ADDRESS)
    return response


# CORS: the public catalog page (and any browser client) calls the API
# cross-origin. Browsers block reading a cross-origin response unless
# the server sends CORS headers, and the x402 client must be able to
# read the `payment-required` header on the 402 and send `X-PAYMENT`.
# Allow any origin (the endpoints are public, pay-per-call) and expose
# the headers the x402 browser flow needs.
# NOTE: this MUST be registered AFTER the x402 middleware above.
# Starlette runs the most-recently-added middleware outermost, so CORS
# has to be added last to wrap the 402 responses the x402 middleware
# returns without calling through.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "HEAD", "OPTIONS", "POST"],
    allow_headers=["*"],
    expose_headers=["payment-required", "payment-response",
                    "x-payment-response", "extension-responses",
                    "x-manteclaw-receipt",
                    "x-manteclaw-next-call"],
)

# AWS Marketplace Agentic Commerce — added Nov 23, 2026 as a SECOND
# payment scheme (Alex's call), mirroring the parked CDP facilitator
# pattern above: built only when AWS_SCHEME_ENABLED is set in the
# environment; without it this block never runs, the module is never
# imported, and the crypto x402 surface is exactly as before. All of
# the scheme logic lives in aws_agentic_commerce.py (local-only, like
# the CDP code — never pushed with the repo copy). A broken AWS setup
# must not kill the crypto service, hence the broad guard.
# Strict opt-in (Dec 27, 2026): only an explicit affirmative value
# enables AWS; "0"/"false"/"no"/"" must never enable it by being
# merely present. install_aws_scheme additionally gates on a
# configured product + pinned AWS issuer/audience + verifier.
if os.environ.get("AWS_SCHEME_ENABLED", "").strip().lower() in (
        "1", "true", "yes"):
    try:
        from aws_agentic_commerce import install_aws_scheme

        install_aws_scheme(
            app,
            public_origin=PUBLIC_ORIGIN,
            well_known_dir=_WELL_KNOWN_DIR,
            resource_server=server,
        )
    except Exception as _exc:  # a broken AWS setup must not kill x402
        print(
            f"[aws] Agentic Commerce disabled (init failed): {_exc}",
            file=sys.stderr,
        )


# ===== HEALTH CHECK (no payment required) =====

@app.get("/health")
async def health():
    """Liveness probe. No payment, no on-chain call, no facilitator call."""
    return {
        "status": "ok",
        "service": "x402-service",
        "version": SERVICE_VERSION,
        "network": "base",
        "payee": WALLET_ADDRESS,
        "rpc_connected": w3.is_connected(),
        "endpoints": len(ORDERED),  # paid-only (233); free /health + /bug-report not counted
        "paid_endpoints": len(ORDERED),
        "eurc_accepted": _EURC_LIVE,
        "eurc_usd_rate": _EURC_FX["usd_per_eurc"],
        "ausd_accepted": _EXTRA_TOKENS["AUSD"]["live"],
        "ausd_usd_rate": _EXTRA_TOKENS["AUSD"]["fx"]["usd_per_token"],
        "frxusd_accepted": _EXTRA_TOKENS["FRXUSD"]["live"],
        "frxusd_usd_rate": _EXTRA_TOKENS["FRXUSD"]["fx"]["usd_per_token"],
        "permit2_accepted": [
            _sym for _sym, _tcfg in _EXTRA_TOKENS.items()
            if _tcfg.get("method") == "permit2" and _tcfg["live"]
        ],
        "permit2_usd_rates": {
            _sym: _tcfg["fx"]["usd_per_token"]
            for _sym, _tcfg in _EXTRA_TOKENS.items()
            if _tcfg.get("method") == "permit2"
        },
        "facilitators": [name for name, _c, _b in _dual_client._clients],
    }


# ===== ROOT LANDING PAGE (no payment required) =====

@app.get("/")
async def root():
    """Service landing/discovery page. Free, no payment.
    Directories probe the bare root and require a 200."""
    return {
        "service": "Manteclaw x402 service",
        "github": "https://github.com/manteclaw",
        "version": SERVICE_VERSION,
        "network": "base",
        "payment": (
            "x402 v2, USDC on Base, per call ($0.01-$0.02)"
            + (
                "; EURC on Base also accepted at the live EUR/USD rate"
                if _EURC_LIVE
                else ""
            )
        ),
        "payee": WALLET_ADDRESS,
        "endpoints": len(ORDERED),  # paid-only (233); free /health + /bug-report not counted
        "paid_endpoints": len(ORDERED),
        "health": "/health",
        "catalog": "/.well-known/agent-catalog.json",
        "discovery": "/.well-known/x402.json",
        "skill_md": "/skill.md",
        "agent_card": "/.well-known/agent.json",
        "mcp_descriptor": "/mcp.json",
        "siwx_nonce": "/x402/nonce",
        "siwx_connect": "/x402/connect",
        "browse_free": {
            "mechanism": "SIWX (EIP-4361) sign-in via POST /x402/connect",
            "browse_tier_routes": len(BROWSE_TIER_PATHS),
            "session_ttl_seconds": _SIWX_SESSION_TTL_SECONDS,
            "max_free_calls_per_session": _BROWSE_MAX_CALLS_PER_SESSION,
        },
        "tools": "/mcp/tools",
        "docs": "https://manteclaw-x402.fly.dev/.well-known/agent-catalog.json",
        "receipt_registry": RECEIPT_REGISTRY,
        "dataset_subscription": DATASET_SUBSCRIPTION,
        "sister_catalogs": [
            "https://manteclaw-x402-solana.fly.dev/catalog",
            "https://manteclaw-x402-xrpl.fly.dev/catalog",
            "https://manteclaw-x402-cardano.fly.dev/catalog",
            "https://manteclaw-x402-polygon.fly.dev/catalog",
        ],
    }


@app.head("/")
async def root_head():
    """Explicit HEAD handler for the root. Some directory/indexer probes
    send HEAD (not GET); Starlette does not auto-answer HEAD here once
    the x402 middleware is in the stack, so answer it directly."""
    from fastapi.responses import Response

    return Response(status_code=200)


# ===== PUBLIC CATALOG PAGE (no payment required) =====

@app.get("/catalog")
async def catalog_page():
    """The shareable catalog page (LinkedIn). Served from the same origin
    as the API, so the page's Pay & Call buttons are same-origin calls.
    Free, no payment. The HTML is a static export of the catalog
    artifact; keep catalog.html next to this file in the repo."""
    from fastapi.responses import HTMLResponse

    _catalog = os.path.join(os.path.dirname(os.path.abspath(__file__)), "catalog.html")
    with open(_catalog, encoding="utf-8") as fh:
        html = fh.read()
    # Single source: catalog.html carries __PAID_ENDPOINTS__ /
    # __SERVICE_VERSION__ placeholders, filled from the live paid
    # registry and SERVICE_VERSION at serve time (Dec 26, 2026).
    html = (html.replace("__PAID_ENDPOINTS__", str(len(ORDERED)))
                .replace("__SERVICE_VERSION__", SERVICE_VERSION))
    return HTMLResponse(html)


# ===== BARE-PATH INFO PAGES (free, no payment) =====
# Added Nov 30, 2026 for the AiPayGen marketplace listing gate.
# AiPayGen probes each gateway route's BASE upstream URL with a plain
# GET and lists the route only when the base answers 2xx. For a
# parameterized endpoint the base path (e.g. /premium/token-deep-dive)
# matches no FastAPI route — and no x402 payment pattern either, since
# the compiled patterns require the parameter segment ([^/]+) — so it
# answered 404 and AiPayGen held the listing: all 7 parameterized
# premium routes, plus /defi/token-security, /defi/wallet-analyzer and
# /defi/token-price (unlisted since Nov 20, 2026).
#
# These handlers answer the bare base path with a small info document:
# what the endpoint is, what it costs, and an example full call. They
# carry NO paid data. They are deliberately NOT added to REGISTRY, so
# the x402 payment config, the Bazaar declarations, the discovery
# document (/.well-known/x402.json) and the endpoint counts are all
# unchanged, and the parameterized calls keep answering 402 unpaid
# exactly as before. include_in_schema=False keeps /openapi.json
# byte-identical as well. The info content is built from the registry
# entry itself, so name/description/price/example can never drift from
# the paid route they describe.
_INFO_DOC_BASES = [
    "/premium/token-deep-dive/{token_address}",
    "/premium/wallet-intelligence/{address}",
    "/premium/wallet-token-audit/{address}",
    "/premium/token-flow/{token_address}",
    "/premium/pair-analysis/{pair}",
    "/premium/token-compare/{token_a}/{token_b}",
    "/premium/liquidity-map/{token_address}",
    "/defi/token-security/{token_address}",
    "/defi/wallet-analyzer/{address}",
    "/defi/token-price/{token_address}",
    # Wave-2 parameterized routes (added Dec 1, 2026 — same gate, same
    # mechanism). 21 routes, 13 distinct bare bases: several routes
    # share a base (e.g. /dex/pairs serves both {chain}/{pair} and
    # {token}), so the registration loop below dedupes by base and the
    # first entry for a base supplies the info document. A 200 on the
    # shared base satisfies AiPayGen's gate for every route using it.
    # NOT included: /dex/volume/{protocol} and /dex/volume/{chain} —
    # their shared base /dex/volume IS itself a paid exact route
    # (dex-volume, $0.01), so the x402 middleware 402s it before any
    # info handler could run; those two stay unlisted unless the
    # gateway-secret bypass is implemented (see README).
    "/dex/pairs/{chain}/{pair}",
    "/dex/pairs/{token}",
    "/dex/search/{query}",
    "/dex/pool/{pool}/info",
    "/dex/pool/{pool}/price",
    "/dex/fees/{protocol}",
    "/dex/fees/{protocol}/chains",
    "/dex/top/volume/{n}",
    "/dex/pair/{chain}/{pair}/txns",
    "/dex/pair/{token}/{chain}",
    "/lending/aave/market/{asset}",
    "/lending/aave/user/{wallet}",
    "/lending/compound/user/{wallet}",
    "/lending/rates/{asset}",
    "/chain/block/{number}",
    "/chain/block/{number}/transactions",
    "/chain/transaction/{hash}",
    "/chain/transaction/{hash}/receipt",
    "/chain/transaction/{hash}/logs",
    "/chain/transaction/{hash}/input",
    "/chain/gas/estimate-transfer/{to}",
]


def _endpoint_info_doc(entry):
    """Free info document served at a parameterized endpoint's bare
    base path. Example values reuse the Bazaar example picker, so the
    example call is a real, callable URL (it answers 402 unpaid, like
    any call to the endpoint)."""
    import re

    base = entry["path"].split("/{")[0]
    example = entry["path"]
    _sig = inspect.signature(entry["handler"]).parameters
    for _pname in re.findall(r"\{(\w+)\}", entry["path"]):
        _param = _sig.get(_pname)
        example = example.replace(
            "{" + _pname + "}",
            str(
                _bazaar_example(
                    entry, _pname, _param.annotation if _param else str
                )
            ),
        )
    return {
        "endpoint": base,
        "name": entry["id"],
        "description": entry["description"],
        "price": entry["price"],
        "currency": "USDC",
        "network": "base (eip155:8453)",
        "payment": (
            "x402 pay-per-call: the data call (see example_call) answers "
            "402 with payment terms until paid. This info page is free "
            "and carries no data."
        ),
        "example_call": PUBLIC_ORIGIN + example,
        "discovery": PUBLIC_ORIGIN + "/.well-known/x402.json",
    }


_registry_by_path = {e["path"]: e for e in ORDERED}
_seen_info_bases = set()
for _full_path in _INFO_DOC_BASES:
    _info_base = _full_path.split("/{")[0]
    if _info_base in _seen_info_bases:
        continue  # shared base: first entry's doc serves all routes on it
    _seen_info_bases.add(_info_base)
    _info_entry = _registry_by_path[_full_path]

    def _make_info_handler(entry=_info_entry):
        async def _endpoint_info():
            return _endpoint_info_doc(entry)

        return _endpoint_info

    app.add_api_route(
        _info_base,
        _make_info_handler(),
        methods=["GET", "HEAD"],
        include_in_schema=False,
    )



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


# Register every paid route from the registry (handlers wrapped so
# error dicts answer non-200 and never settle — see block above).
for _e in ORDERED:
    app.add_api_route(_e["path"], _wrap_handler(_e["handler"]),
                      methods=["GET"])
    # HEAD twin for the middleware config above (Alex approved
    # 2026-11-21). include_in_schema=False keeps /openapi.json exactly
    # as the GET-only spec directories already consume.
    app.add_api_route(
        _e["path"], _wrap_handler(_e["handler"]), methods=["HEAD"],
        include_in_schema=False
    )


# ===== OPENAPI INPUT-SCHEMA FIX (x402scan) =====
# Directories that import this service from its OpenAPI document
# (x402scan's registerFromOrigin) reject any operation that has neither
# `parameters` nor a `requestBody` — "Missing input schema — add a
# requestBody or parameter schema to your OpenAPI spec". The no-input GET
# endpoints (e.g. /defi/gas-tracker) have neither, so they failed to
# register (72 of the 199 paid endpoints in v5). Give every such operation
# an explicit, optional JSON request body describing an empty input
# object. This changes only the served /openapi.json document — the
# handlers take no body and runtime behaviour is unchanged.
from fastapi.openapi.utils import get_openapi


def _custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title,
        version=app.version,
        openapi_version=app.openapi_version,
        description=app.description,
        routes=app.routes,
    )
    _empty_input_body = {
        "required": False,
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": True,
                    "title": "EmptyInput",
                    "description": "This endpoint takes no input.",
                }
            }
        },
    }
    for _path_item in schema.get("paths", {}).values():
        for _op in _path_item.values():
            if (
                isinstance(_op, dict)
                and "parameters" not in _op
                and "requestBody" not in _op
            ):
                _op["requestBody"] = _empty_input_body
    app.openapi_schema = schema
    return schema


app.openapi = _custom_openapi


# ===== x-payment-info (AgentCash discovery, Dec 26, 2026) =====
# AgentCash-style parsers drop priced operations unless x-payment-info
# carries currency "USD" (not "USDC"), a plain-decimal amount, and
# protocols as objects [{"x402": {}}] (not ["x402"]). Stamp it from
# REGISTRY at schema-build time; free ops get no block. Document-only.
def _x_payment_amount(_e):
    return str(_e["price"]).lstrip("$")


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


# ===== Dual Bazaar schemas (Dec 24, 2026, Alex approved) =====
# 402 challenges already carry the x402 v2 extensions.bazaar
# declaration. Add the v1 outputSchema.input alongside it (top level
# and on the Base USDC accepts[] entries, in body and
# PAYMENT-REQUIRED header) so v1-style discovery (PayAI/CDP legacy
# indexers) can read the input shape too. Additive only:
# scheme/network/amount/asset/payTo and every other payment term
# are untouched; SDK requirement matching compares only those
# fields and drops unknown keys, so paid flow and receipts are
# unchanged. Fail-open: any parse error returns the original 402
# byte-for-byte. Non-402 responses stream through untouched.
#
# Header trim (Dec 25, 2026): this used to stamp outputSchema on
# EVERY accepts[] entry. Base routes offer 12-13 accepts (USDC +
# intro USDC + EURC + extra tokens + OKX + Solana/XRPL/Cardano
# front door), so the identical v1 blob was duplicated 12-13x and
# 33 endpoints' PAYMENT-REQUIRED headers exceeded 8,192 bytes
# (worst 10,244) even after the bazaar extension cap. The v1
# declaration now rides only where v1 indexing reads it: the top
# level plus the two Base USDC accepts (full price + intro offer;
# CDP/PayAI v1 refresh pays those, and the refresh tooling reads
# accepts[0]). v2 extensions.bazaar is untouched, so buyers paying
# any other accept still echo the full v2 declaration; the manifest
# and catalog are unchanged. Simulated on all 233 live 402s before
# deploy: worst header 10,244 -> ~7,124 bytes, none over 8,192.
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
        if not isinstance(_acc, dict):
            continue
        # v1 outputSchema only on the Base USDC accepts (see the
        # header-trim note above); strip it anywhere else so a
        # future SDK/route change cannot re-duplicate it.
        if (str(_acc.get("network")) == "eip155:8453"
                and str(_acc.get("asset", "")).lower() == USDC.lower()):
            _acc["outputSchema"] = _v1
        else:
            _acc.pop("outputSchema", None)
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
        return len(ORDERED)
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

install_bug_report(app, rail="base", public_base_url=PUBLIC_ORIGIN)

