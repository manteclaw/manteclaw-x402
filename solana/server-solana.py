# Manteclaw x402 service — SOLANA-NATIVE EDITION (FastAPI + x402 2.9.0)
#
# 227 paid endpoints. Paid-only counting: free /health and
# /bug-report are not counted (Dec 25, 2026). Most endpoints serve
# SOLANA data (14 chain-agnostic families ported from Base Dec 21,
# 2026: prediction/perps, agent job board, receipt verification,
# Surplus board intelligence), and payments settle in USDC on Solana mainnet via the
# x402 "exact" SVM scheme through PayAI's facilitator.
# Dec 8, 2026: Roundhouse added as a USDC-only FAILOVER facilitator
# behind PayAI (probe settlement passed Dec 8; see the facilitator
# block below). ROUNDHOUSE_FACILITATOR_ENABLED=0 restores PayAI-only.
# Dec 3, 2026: every paid route also accepts EURC on Solana as a
# second x402 option, priced from the USD price at a live EUR/USD
# rate (see the EURC blocks below; EURC_ENABLED=0 disables it).
# Dec 5, 2026: every paid route also accepts USDT, PYUSD, AUSD, USDe
# and frxUSD on Solana, each priced from the USD price at that token's
# live USD rate (see the stablecoin blocks below; each token has its
# own <SYMBOL>_ENABLED=0 kill switch, and a token is only offered
# while its live rate sits inside the USD-peg sanity band).
# Dec 26, 2026: USDG and USD1 added on the same terms
# (USDG_ENABLED=0 / USD1_ENABLED=0 kill switches).
#
# (This service previously cloned the Base service's endpoint set and
# served Base/EVM data with Solana settlement. Alex directed on
# 2026-11-23 that the Solana APIs be Solana-focused, so the endpoint
# set was rebuilt Solana-native: the payment wiring is unchanged, the
# data is all Solana now.)
#
# Prices mirror the Base service's shape: 193 endpoints at $0.01, 6
# at $0.02, and a 10-endpoint premium tier at $0.10-$0.25 (added
# Dec 5, 2026, mirroring the Base premium set, Solana-native data;
# the price map lives in the REGISTRY below).
#
# Dec 21, 2026: free daily sample ported from Base — 1 free call per
# wallet per UTC day on 5 representative $0.02 routes, identity = the
# SIWX browse session, watermarked, no signed receipt (see the sample
# section below; SAMPLE_ENABLED=0 kill switch).
#
# Data sources (all free, no API keys):
#   - Solana public RPC (api.mainnet-beta.solana.com): slots, blocks,
#     epochs, supply, validators, SPL token mints/accounts, wallet
#     balances and signatures, transactions, stake accounts.
#   - Jupiter lite API (lite-api.jup.ag): token prices (price v3) and
#     token metadata search.
#   - Dexscreener public API: Solana DEX pairs, prices, liquidity,
#     volume, boosts and token profiles (chainId=solana; pair lists are
#     filtered to pairs where the token is the BASE asset).
#   - GeckoTerminal public API: Solana pools, trending/new pools,
#     pool trades and OHLCV.
#   - DeFiLlama public APIs: Solana TVL, protocols, DEX volumes, fees,
#     yields and stablecoins.
#   - Pyth Hermes public API: price-feed directory/metadata. (Pyth's
#     price-update endpoints now require an API key, so live prices
#     here come from Jupiter / Dexscreener / CoinGecko cross-checks;
#     the Pyth endpoints serve the real feed directory data.)
#   - pump.fun public API (frontend-api-v3): new / trending /
#     graduating memecoins.
#   - CoinGecko public API (no key): SOL and Solana-ecosystem market
#     data, global stats, trending.
#   - Magic Eden public API: NFT collection list and stats (small
#     family — it is the only free NFT source that answers reliably).
#   - Alternative.me public API: Fear & Greed index.
#
# No secrets, keys, or private keys anywhere in this file. The only
# wallet address is the payee (Alex's Solana payout wallet,
# receive-only), overridable via SOLANA_WALLET_ADDRESS env.

import os

# Single source for the public service version (health/root/app/
# catalog placeholder); bump here only. Dec 26, 2026.
SERVICE_VERSION = "2.2.0"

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
import secrets
import sys
import threading
import time
import base64
import inspect
import json
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv
import httpx

# x402 v2.9.0 imports
from x402 import x402ResourceServer
from x402.http import HTTPFacilitatorClient, FacilitatorConfig
from x402.schemas import AssetAmount, SupportedResponse, VerifyResponse
from x402.http.middleware.fastapi import payment_middleware

try:
    import receipts as _receipts  # noqa: E402
except Exception:  # receipts are additive; never block boot
    _receipts = None
try:
    import receipt_verify as _receipt_verify  # noqa: E402
except Exception:  # paid verify endpoints report unavailable, never block boot
    _receipt_verify = None
from x402.mechanisms.svm.exact import ExactSvmServerScheme
from x402.extensions.bazaar import OutputConfig, declare_discovery_extension

# Load environment variables from .env
load_dotenv()

# Wallet for receiving payments — Alex's Solana payout wallet
# (receive-only; no key material for it exists anywhere in this
# service). Overridable via SOLANA_WALLET_ADDRESS in the environment;
# never put a private key or seed phrase here or in .env.
WALLET_ADDRESS = os.environ.get(
    "SOLANA_WALLET_ADDRESS", "Bkd6W9THp8qKgCYcamEkYx4Rk6TTHkUnRsegMaDZXwz2"
)

# x402 v2 network id (CAIP-2) for Solana mainnet, and the Solana USDC
# mint (6 decimals — same prices as the Base service).
SOLANA_NETWORK = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"
SOLANA_USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"

# EURC on Solana (added Dec 3, 2026, Alex's call): every paid route
# also accepts Circle's EURC as a second payment option, priced from
# the route's USD price at a live EUR/USD rate (FX machinery below,
# next to the other price helpers). Mint per Circle's official
# developer docs (EURC contract addresses / token IDs), verified
# on-chain: the mint's owner is the classic SPL Token program
# (Tokenkeg…), NOT Token-2022; 6 decimals.
# Kill switch: set EURC_ENABLED=0 in the environment to serve
# USDC-only again, exactly as before this change.
# NOTE: PayAI's verifier processes EURC payloads identically to USDC
# (probed Dec 3, 2026), but a real EURC payment can only settle once
# the payee wallet has an EURC associated token account — see the
# build log (eurc-build-log.md in the Base service repo).
SOLANA_EURC = "HzwqbKZw8HxMN6bF2yFZNrht3c2iXXzpKcFu7uBEDKtr"
EURC_DECIMALS = 6
EURC_ENABLED = os.environ.get("EURC_ENABLED", "1").strip().lower() not in (
    "0", "false", "no", "off",
)

# More USD stablecoins on Solana (added Dec 5, 2026, Alex's call;
# USDG and USD1 added Dec 26, 2026, Alex's call):
# every paid route also accepts these as further x402 options, priced
# from the route's USD price at each token's live USD rate (FX
# machinery below, next to the EURC FX block). Mints verified on
# 2026-12-05 against issuer sources AND on-chain (getAccountInfo on
# Solana mainnet — owner program and decimals read from the mint
# accounts themselves):
#   USDT   — Tether's mint, per Tether/Circle-style official listings
#            and Jupiter's verified list; classic SPL Token program
#            (Tokenkeg…); 6 decimals.
#   PYUSD  — per PayPal's official PYUSD help page and solana.com:
#            2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo. (An earlier
#            research capture carried a one-character typo in this
#            mint — "…5ixEnx…" — which is a nonexistent account; the
#            correct segment is "…5ixfnx…".) Token-2022 program
#            (TokenzQdB…, with extensions); 6 decimals.
#   AUSD   — Agora Dollar, per Agora's official reserve reports
#            (docs.agora.finance); Token-2022 program; 6 decimals.
#   USDe   — Ethena USDe, per Ethena's official key-addresses page;
#            classic SPL Token program; 9 decimals (NOT 6).
#   frxUSD — Frax USD, per Frax's official docs
#            (docs.frax.com/frxusd/frxusd-contracts); classic SPL
#            Token program; 9 decimals (NOT 6).
#   USDG   — Paxos Global Dollar, per Paxos/Bybit Solana listing
#            and Jupiter's verified list; verified on-chain
#            Dec 26, 2026 (getAccountInfo, slot 486398205):
#            Token-2022 program (TokenzQdB…, extensions incl.
#            transferFeeConfig at 0 bps, permanentDelegate,
#            transferHook with no program set, tokenMetadata
#            name "Global Dollar" / symbol "USDG"); 6 decimals.
#   USD1   — World Liberty Financial USD, per WLF/BitGo published
#            contract lists and Jupiter's verified list; verified
#            on-chain Dec 26, 2026 (getAccountInfo, slot
#            486398223): classic SPL Token program (Tokenkeg…);
#            6 decimals.
# Kill switches: set <SYMBOL>_ENABLED=0 in the environment to drop
# that token's option from every route.
# NOTE: like EURC, a real payment in one of these tokens can only
# settle once the payee wallet holds an associated token account for
# that mint — until then the facilitator's simulation rejects the
# payment gracefully and the other options are unaffected.
SOLANA_USDT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
SOLANA_PYUSD = "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo"
SOLANA_AUSD = "AUSD1jCcCyPLybk1YnvPWsHQSrZ46dxwoMniN4N2UEB9"
SOLANA_USDE = "DEkqHyPN7GMRJ5cArtQFAWefqbZb33Hyf6s5iCwjEonT"
SOLANA_FRXUSD = "GzX1ireZDU865FiMaKrdVB1H6AE8LAqWYCg6chrMrfBw"
SOLANA_USDG = "2u1tszSeqZ3qBWF3uNGPFc8TzMk2tdiwknnRMWGWjGWH"
SOLANA_USD1 = "USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB"


def _env_flag_on(name):
    return os.environ.get(name, "1").strip().lower() not in (
        "0", "false", "no", "off",
    )


# symbol / mint / decimals / kill-switch env var for each extra
# stablecoin. The FX machinery below keeps a live USD rate per symbol.
EXTRA_STABLE_TOKENS = [
    {"symbol": "USDT", "mint": SOLANA_USDT, "decimals": 6,
     "enabled": _env_flag_on("USDT_ENABLED")},
    {"symbol": "PYUSD", "mint": SOLANA_PYUSD, "decimals": 6,
     "enabled": _env_flag_on("PYUSD_ENABLED")},
    {"symbol": "AUSD", "mint": SOLANA_AUSD, "decimals": 6,
     "enabled": _env_flag_on("AUSD_ENABLED")},
    {"symbol": "USDe", "mint": SOLANA_USDE, "decimals": 9,
     "enabled": _env_flag_on("USDE_ENABLED")},
    {"symbol": "frxUSD", "mint": SOLANA_FRXUSD, "decimals": 9,
     "enabled": _env_flag_on("FRXUSD_ENABLED")},
    {"symbol": "USDG", "mint": SOLANA_USDG, "decimals": 6,
     "enabled": _env_flag_on("USDG_ENABLED"),
     "since": "Dec 26, 2026"},
    {"symbol": "USD1", "mint": SOLANA_USD1, "decimals": 6,
     "enabled": _env_flag_on("USD1_ENABLED"),
     "since": "Dec 26, 2026"},
]

# ===== Stablecoin price sanity guard (Dec 24, 2026) =====
# A KNOWN stablecoin mint priced outside its sanity band is
# upstream / wrong-pair data (the Dec 24, 2026 Base NVDAc/USDC
# ~$140.89 bug family), never a price to serve. DexScreener pairs
# failing the guard are dropped in favour of sane pairs (honest
# stablecoin_price_sanity error if none remain); Jupiter entries
# failing it have usdPrice nulled + annotated in _jupiter_prices so
# every downstream price/value computation fails safe; pair/pool
# listings null + flag the rejected price. USD stables $0.90-$1.10;
# EURC tracks EUR/USD, band $0.90-$1.30 (outside it the EURC
# option/price is withheld rather than mispriced).
_STABLE_USD_BAND = (0.90, 1.10)
_EURC_USD_BAND = (0.90, 1.30)
_KNOWN_STABLECOINS = {
    SOLANA_USDC: ("USDC", _STABLE_USD_BAND),
    SOLANA_USDT: ("USDT", _STABLE_USD_BAND),
    SOLANA_PYUSD: ("PYUSD", _STABLE_USD_BAND),
    SOLANA_AUSD: ("AUSD", _STABLE_USD_BAND),
    SOLANA_USDE: ("USDe", _STABLE_USD_BAND),
    SOLANA_FRXUSD: ("frxUSD", _STABLE_USD_BAND),
    SOLANA_USDG: ("USDG", _STABLE_USD_BAND),
    SOLANA_USD1: ("USD1", _STABLE_USD_BAND),
    SOLANA_EURC: ("EURC", _EURC_USD_BAND),
}


def _stablecoin_sanity(mint, price):
    """None if sane / not a known stablecoin; else rejection dict.
    A missing/unparseable price for a known stable also rejects."""
    entry = _KNOWN_STABLECOINS.get(mint)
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


def _stablecoin_guard_error(mint, price):
    rej = _stablecoin_sanity(mint, price)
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
        "mint": mint,
        **rej,
    }


def _jupiter_guard_error(mint, entry):
    """Guard error from a _jupiter_prices annotation, else None."""
    rej = (entry or {}).get("stablecoin_sanity_rejected")
    if not rej:
        return None
    return _stablecoin_guard_error(mint, rej["rejected_price_usd"])


# Port: env-overridable, default 4020 (the port v3 has always used).
PORT = int(os.environ.get("PORT", "4020"))

# ===== x402 v2.9.0 SETUP =====

# Facilitator: PayAI — the same facilitator the Base service uses.
# Verified 2026-11-22 against https://facilitator.payai.network/supported:
# it lists x402Version 2, scheme "exact", network
# "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp" (Solana mainnet), and its
# Solana batch-settlement entry names the Solana USDC mint
# EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v as the asset.
# FACILITATOR_URL is env-configurable so a different Solana-capable
# facilitator can be swapped in without a code change.
FACILITATOR_URL = os.environ.get(
    "FACILITATOR_URL", "https://facilitator.payai.network"
)
facilitator = HTTPFacilitatorClient(FacilitatorConfig(url=FACILITATOR_URL))

# Roundhouse — added Dec 8, 2026 (Alex's call) as a FAILOVER facilitator
# behind PayAI, after a probe settlement passed: a $0.01 USDC /settle
# through https://x402.roundhouseai.io landed on-chain first try
# (verify + settle evidence in the Base service repo:
# x402-service/roundhouse-facilitator-check-2026-12-08.md §7). Free,
# keyless, non-custodial; its Solana signer is
# FAC42xNoVBZctsRJqwNcRZnXCwmGZvfHcZLD7hQPXuwu (funded and actively
# settling when checked Dec 8, 2026). Probe-proven for Solana USDC
# ONLY — every other asset stays PayAI-only (see the dual client
# below). Kill switch: ROUNDHOUSE_FACILITATOR_ENABLED=0 removes
# Roundhouse entirely and the service runs on PayAI alone, exactly as
# before this change.
ROUNDHOUSE_FACILITATOR_URL = os.environ.get(
    "ROUNDHOUSE_FACILITATOR_URL", "https://x402.roundhouseai.io"
)
ROUNDHOUSE_FACILITATOR_ENABLED = _env_flag_on(
    "ROUNDHOUSE_FACILITATOR_ENABLED"
)
# Solana feePayers (from each facilitator's live /supported, verified
# Dec 8, 2026). Used to route payments to the facilitator whose signer
# the payment names; refreshed from /supported at every sync.
PAYAI_SOLANA_FEEPAYER = "CjNFTjvBhbJJd2B5ePPMHRLx1ELZpa8dwQgGL727eKww"
ROUNDHOUSE_SOLANA_FEEPAYER = "FAC42xNoVBZctsRJqwNcRZnXCwmGZvfHcZLD7hQPXuwu"

_roundhouse_client = None
if ROUNDHOUSE_FACILITATOR_ENABLED:
    try:
        _roundhouse_client = HTTPFacilitatorClient(
            FacilitatorConfig(url=ROUNDHOUSE_FACILITATOR_URL)
        )
    except Exception as _exc:  # a broken Roundhouse must not kill PayAI
        print(
            f"[facilitator] Roundhouse client disabled (init failed): "
            f"{_exc}",
            file=sys.stderr,
        )
        _roundhouse_client = None


# ===== First-100-calls intro discount (added Dec 10, 2026) =====
# Mirrors Nansen's x402 promotion: a payer wallet's first 100 SETTLED
# paid calls are 50% off. The discount applies ONLY to the route's
# primary USDC accept: every route gains ONE additional accepts entry
# (see _route_config) carrying the discounted USDC amount and marked
# extra.introOffer="first100_50pct". Full-price accepts are unchanged.
# Discounted amount = ceil(full_atomic / 2), floored at $0.01 (10000
# atomic; USDC has 6 decimals) — so $0.01 routes show a discounted
# accept equal to full price, distinguished only by the marker.
# Enforcement lives in DualFacilitatorClient.verify/settle below:
# a discounted payment whose payer has already settled 100 discounted
# calls fails verify; a confirmed discounted settle increments the
# payer's count by 1. Counts persist in discount_store.json next to
# this file, following the app's tx_store.json pattern (a plain JSON
# file in the app directory; the Fly app has NO volume, so counts live
# on the machine filesystem and reset on redeploy/machine replacement —
# the same durability class as tx_store.json).
INTRO_OFFER_MARKER = "first100_50pct"
INTRO_OFFER_CALLS = 100
INTRO_OFFER_MIN_ATOMIC = 10000  # $0.01 floor (USDC, 6 decimals)
# Our own Solana agent wallet is INELIGIBLE for the discount.
SELF_PAYERS_SOL = {"3NGJCYzYHDfGvyhozLd2GUTHNAdUxq8FA2CZXiHJWj9j"}

_DISCOUNT_STORE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "discount_store.json")
_DISCOUNT_LOCK = threading.Lock()
_DISCOUNT_COUNTS = {}


def _discount_store_load():
    global _DISCOUNT_COUNTS
    try:
        with open(_DISCOUNT_STORE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        counts = data.get("counts") if isinstance(data, dict) else None
        _DISCOUNT_COUNTS = {
            str(k)[:128]: max(0, min(int(v), 1000000))
            for k, v in list((counts or {}).items())[:200000]
        }
    except FileNotFoundError:
        _DISCOUNT_COUNTS = {}
    except Exception as exc:
        print(f"[intro-offer] discount store load failed: {exc}",
              file=sys.stderr)
        _DISCOUNT_COUNTS = {}


def _discount_store_save_locked():
    tmp = _DISCOUNT_STORE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"counts": _DISCOUNT_COUNTS}, f, indent=1, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, _DISCOUNT_STORE_PATH)


def _discount_count(payer):
    with _DISCOUNT_LOCK:
        return _DISCOUNT_COUNTS.get(payer, 0)


def _discount_increment(payer):
    with _DISCOUNT_LOCK:
        if payer not in _DISCOUNT_COUNTS and len(_DISCOUNT_COUNTS) >= 200000:
            return INTRO_OFFER_CALLS  # bounded store
        _DISCOUNT_COUNTS[payer] = _DISCOUNT_COUNTS.get(payer, 0) + 1
        try:
            _discount_store_save_locked()
        except Exception as exc:
            print(f"[intro-offer] discount store save failed: {exc}",
                  file=sys.stderr)
        return _DISCOUNT_COUNTS[payer]


# Reservation ledger (audit Dec 27, 2026): verify checked the count
# and settle incremented later, so concurrent verifies at count=99
# all settled discounted. Verify reserves atomically; settle
# commits/releases. Reservations expire after 10 minutes.
_DISCOUNT_RESERVATIONS = {}  # payer -> [expiry_ts, ...]


def _discount_reserve(payer):
    now = time.time()
    with _DISCOUNT_LOCK:
        live = [t for t in _DISCOUNT_RESERVATIONS.get(payer, [])
                if t > now]
        if _DISCOUNT_COUNTS.get(payer, 0) + len(live) >= INTRO_OFFER_CALLS:
            _DISCOUNT_RESERVATIONS[payer] = live
            return False
        live.append(now + 600)
        _DISCOUNT_RESERVATIONS[payer] = live
        if len(_DISCOUNT_RESERVATIONS) > 10000:
            for _p in [p for p, ts in _DISCOUNT_RESERVATIONS.items()
                       if not ts or max(ts) <= now]:
                _DISCOUNT_RESERVATIONS.pop(_p, None)
        return True


def _discount_release(payer):
    now = time.time()
    with _DISCOUNT_LOCK:
        live = [t for t in _DISCOUNT_RESERVATIONS.get(payer, [])
                if t > now]
        if live:
            live.pop(0)
        if live:
            _DISCOUNT_RESERVATIONS[payer] = live
        else:
            _DISCOUNT_RESERVATIONS.pop(payer, None)


def _discount_commit(payer):
    with _DISCOUNT_LOCK:
        now = time.time()
        live = [t for t in _DISCOUNT_RESERVATIONS.get(payer, [])
                if t > now]
        if live:
            live.pop(0)
        if live:
            _DISCOUNT_RESERVATIONS[payer] = live
        else:
            _DISCOUNT_RESERVATIONS.pop(payer, None)
        if payer not in _DISCOUNT_COUNTS and len(_DISCOUNT_COUNTS) >= 200000:
            return INTRO_OFFER_CALLS
        _DISCOUNT_COUNTS[payer] = _DISCOUNT_COUNTS.get(payer, 0) + 1
        try:
            _discount_store_save_locked()
        except Exception as exc:
            print(f"[intro-offer] discount store save failed: {exc}",
                  file=sys.stderr)
        return _DISCOUNT_COUNTS[payer]


_discount_store_load()


def _discounted_usdc_atomic(full_atomic):
    """ceil(full/2) floored at $0.01, for an atomic USDC amount (int/str)."""
    full = int(full_atomic)
    return max((full + 1) // 2, INTRO_OFFER_MIN_ATOMIC)


def _usdc_atomic_for_price(usd_price):
    """Atomic USDC amount for a price string like '$0.01'."""
    return int(round(float(str(usd_price).lstrip("$")) * 1_000_000))


def _is_discounted_requirements(requirements):
    """True when the payment requirements are the intro-discount accept:
    primary USDC asset + the introOffer marker in extra (only the
    discounted accepts carry the marker; see _route_config)."""
    if getattr(requirements, "asset", None) != SOLANA_USDC:
        return False
    extra = getattr(requirements, "extra", None)
    return isinstance(extra, dict) and extra.get("introOffer") == INTRO_OFFER_MARKER


def _extract_payer(payload):
    """Token payer (owner of the source token account) from an SVM
    payment payload — the same derivation the facilitator's SVM scheme
    uses (get_token_payer_from_transaction on the decoded transaction).
    Returns '' when the payload cannot be decoded."""
    try:
        from x402.mechanisms.svm.types import ExactSvmPayload
        from x402.mechanisms.svm.utils import (
            decode_transaction_from_payload,
            get_token_payer_from_transaction,
        )
        raw = getattr(payload, "payload", None)
        if isinstance(raw, dict):
            svm_payload = ExactSvmPayload.from_dict(raw)
        elif raw is not None and hasattr(raw, "transaction"):
            svm_payload = raw
        else:
            return ""
        tx = decode_transaction_from_payload(svm_payload)
        return get_token_payer_from_transaction(tx) or ""
    except Exception:
        return ""


class DualFacilitatorClient:
    """PayAI primary + Roundhouse failover for Solana payments.

    Ported from the Base service's DualFacilitatorClient
    (x402-service/server-v5.py) and adapted to the SVM exact scheme.
    x402ResourceServer maps network -> scheme -> ONE facilitator
    client, so this wrapper is the single client the resource server
    sees; internally each verify/settle is routed to exactly one real
    client:

    - Routing is by the payment requirements, never by resource:
      * Non-USDC assets ALWAYS route to PayAI. Roundhouse is
        probe-proven for Solana USDC only; EURC, USDT, PYUSD, AUSD,
        USDe, frxUSD, USDG and USD1 stay PayAI-only and never fall
        back.
      * USDC payments route to the facilitator whose Solana signer is
        named as feePayer in requirements.extra. An SVM transaction
        names its fee payer and only that facilitator can co-sign and
        broadcast it, so routing by feePayer is the only correct
        routing. Unknown or absent feePayer -> PayAI (the primary).
    - verify: if the routed client RAISES (transport/HTTP error), a
      USDC payment falls back to the other client. A normal response
      — even is_valid=False — is returned as-is, no fallback. (For an
      SVM payload the fallback facilitator will normally reject the
      foreign feePayer; the walk is a transport-level safety net and
      costs nothing when it cannot help.)
    - settle: same exception-only fallback. That is safe here even
      though the Base client never falls back on settle: the payload
      is one specific signed transaction naming one fee payer, and
      the other facilitator cannot complete that signature, so a
      retry can never broadcast a second, duplicate payment — worst
      case it returns an error. (On EVM EIP-3009 any facilitator can
      submit the same authorization, which is why Base is stricter.)
    - get_supported: merged across active clients, PayAI first, so
      402 challenges keep carrying PayAI's feePayer in the normal
      case and buyer-facing behaviour is unchanged. Kinds are deduped
      by network+scheme+x402Version (first wins), extensions unioned,
      signers merged. If PayAI's get_supported raises at sync time
      and Roundhouse answers, the merged response carries only
      Roundhouse's kind: newly issued challenges then name
      Roundhouse's feePayer and those payments route to Roundhouse —
      the genuine failover path for a PayAI outage. If ALL clients
      raise, the first error propagates (the same failure mode as a
      lone facilitator being down at startup).
    """

    def __init__(self, clients):
        # clients: list of (name, FacilitatorClient) in preference
        # order; index 0 is the primary (PayAI).
        self._clients = list(clients)
        self._signers = {
            "payai": {PAYAI_SOLANA_FEEPAYER},
            "roundhouse": {ROUNDHOUSE_SOLANA_FEEPAYER},
        }

    @staticmethod
    def _is_usdc(requirements) -> bool:
        return getattr(requirements, "asset", None) == SOLANA_USDC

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
        # The fallback walk is USDC-only: other assets are PayAI-only.
        if self._is_usdc(requirements):
            order += [
                i for i in range(len(self._clients)) if i != idx
            ]
        return order

    @staticmethod
    def _intro_rejection_exhausted(payer):
        return VerifyResponse(
            is_valid=False,
            invalid_reason="intro_offer_exhausted",
            invalid_message=(
                "This payer wallet has already settled "
                f"{INTRO_OFFER_CALLS} discounted calls; the "
                "full-price accept remains available."),
            payer=payer,
        )

    @staticmethod
    def _intro_rejection(payer):
        """VerifyResponse (the wrapper's normal invalid-result shape)
        for an ineligible/exhausted intro-discount payment, or None
        when the payer may still use the discount."""
        if payer in SELF_PAYERS_SOL:
            return VerifyResponse(
                is_valid=False,
                invalid_reason="intro_offer_self_payer_ineligible",
                invalid_message=(
                    "This payer wallet is ineligible for the "
                    "first-100-calls intro discount."),
                payer=payer,
            )
        if payer and _discount_count(payer) >= INTRO_OFFER_CALLS:
            return VerifyResponse(
                is_valid=False,
                invalid_reason="intro_offer_exhausted",
                invalid_message=(
                    "This payer wallet has already settled "
                    f"{INTRO_OFFER_CALLS} discounted calls; the "
                    "full-price accept remains available."),
                payer=payer,
            )
        return None

    async def verify(self, payload, requirements):
        # Intro-discount gate (Dec 10, 2026): only payments matching
        # the discounted USDC accept are gated; all other payments
        # take exactly the pre-discount path below.
        discounted = _is_discounted_requirements(requirements)
        payer = _extract_payer(payload) if discounted else ""
        if discounted and payer:
            rejection = self._intro_rejection(payer)
            if rejection is not None:
                if _receipts is not None:
                    _receipts.note_payment_rejection(
                        "verify", "solana", "intro_gate",
                        getattr(rejection, "invalid_reason", None),
                        getattr(rejection, "invalid_message", None))
                return rejection
        order = self._order(payload, requirements)
        first_error = None
        for pos, i in enumerate(order):
            name, client = self._clients[i]
            try:
                result = await client.verify(payload, requirements)
                if not getattr(result, "is_valid", False):
                    if _receipts is not None:
                        _receipts.note_payment_rejection(
                            "verify", "solana", name,
                            getattr(result, "invalid_reason", None),
                            getattr(result, "invalid_message", None))
                if discounted and getattr(result, "is_valid", False):
                    # Payer fallback: the facilitator's own payer field
                    # covers payloads our local derivation missed.
                    eff_payer = payer or getattr(result, "payer", "") or ""
                    rejection = self._intro_rejection(eff_payer)
                    if rejection is not None:
                        if _receipts is not None:
                            _receipts.note_payment_rejection(
                                "verify", "solana", "intro_gate",
                                getattr(rejection, "invalid_reason",
                                        None),
                                getattr(rejection, "invalid_message",
                                        None))
                        return rejection
                    if eff_payer and not _discount_reserve(eff_payer):
                        return self._intro_rejection_exhausted(eff_payer)
                return result
            except Exception as exc:
                if first_error is None:
                    first_error = exc
                if pos + 1 < len(order):
                    print(
                        f"[facilitator] verify via {name} raised; "
                        f"falling back to "
                        f"{self._clients[order[pos + 1]][0]}",
                        file=sys.stderr,
                    )
        raise first_error

    async def settle(self, payload, requirements):
        # Exception-only fallback — safe for SVM payloads (see the
        # class docstring): the other facilitator cannot complete a
        # signature for a fee payer it does not control, so a retry
        # can never double-settle.
        order = self._order(payload, requirements)
        first_error = None
        for pos, i in enumerate(order):
            name, client = self._clients[i]
            try:
                result = await client.settle(payload, requirements)
                # Facilitator-gas failure (Dec 21, 2026): payment
                # is valid, nothing broadcast — alert and retry
                # the SAME payment once on the same facilitator
                # (SVM payloads are fee-payer-bound, so the other
                # facilitator cannot co-sign; no cross-failover).
                # Never send the buyer back to re-sign.
                if (_receipts is not None
                        and _receipts.is_facilitator_gas_failure(result)):
                    _receipts.note_facilitator_gas(
                        "solana", name,
                        getattr(result, "error_reason", None))
                    await asyncio.sleep(2.0)
                    result = await client.settle(payload, requirements)
                    if _receipts.is_facilitator_gas_failure(result):
                        _receipts.note_facilitator_gas(
                            "solana", name,
                            getattr(result, "error_reason", None))
                # Facilitator-trust guard (audit Dec 27, 2026):
                # success without a tx hash / matching network is
                # not settlement proof — fail closed, do-not-repay.
                if getattr(result, "success", False):
                    _tx = str(getattr(result, "transaction", "") or "")
                    _net = str(getattr(result, "network", "") or "")
                    _req_net = str(getattr(requirements, "network", "")
                                   or "")
                    if not _tx or (_net and _req_net
                                   and _net != _req_net):
                        result = result.model_copy(update={
                            "success": False,
                            "error_reason":
                                "settlement_unresolved_do_not_repay",
                            "error_message": (
                                "Facilitator reported success without "
                                "a matching transaction. The payment "
                                "may have settled — do NOT pay again.")})
                if (not getattr(result, "success", False)
                        and _receipts is not None
                        and not _receipts.is_facilitator_gas_failure(
                            result)):
                    _receipts.note_payment_rejection(
                        "settle", "solana", name,
                        getattr(result, "error_reason", None),
                        getattr(result, "error_message", None))
                # Intro-discount accounting: commit the verify-time
                # reservation on confirmed success, release otherwise
                # (exactly once — only the final result is inspected).
                if _is_discounted_requirements(requirements):
                    payer = (_extract_payer(payload)
                             or getattr(result, "payer", "") or "")
                    if payer:
                        if getattr(result, "success", False):
                            n = _discount_commit(payer)
                            print(
                                f"[intro-offer] discounted settle by "
                                f"{payer}: {n}/{INTRO_OFFER_CALLS} used",
                                file=sys.stderr,
                            )
                        else:
                            _discount_release(payer)
                return result
            except Exception as exc:
                if first_error is None:
                    first_error = exc
                if pos + 1 < len(order):
                    print(
                        f"[facilitator] settle via {name} raised; "
                        f"falling back to "
                        f"{self._clients[order[pos + 1]][0]}",
                        file=sys.stderr,
                    )
        if _is_discounted_requirements(requirements):
            _payer = _extract_payer(payload)
            if _payer:
                _discount_release(_payer)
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
                print(
                    f"[facilitator] get_supported from {name} failed: "
                    f"{exc}",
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
                # Learn the client's Solana feePayer(s) for routing.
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
            kinds=kinds, extensions=extensions, signers=signers
        )


_facilitator_clients = [("payai", facilitator)]
if _roundhouse_client is not None:
    _facilitator_clients.append(("roundhouse", _roundhouse_client))
print(
    f"[facilitator] active: {[name for name, _ in _facilitator_clients]}",
    file=sys.stderr,
)

server = x402ResourceServer(DualFacilitatorClient(_facilitator_clients))
server.register(network=SOLANA_NETWORK, server=ExactSvmServerScheme())

# ===== shared HTTP client (free public APIs, no keys) =====

HTTP_TIMEOUT = 20.0
http_client = httpx.AsyncClient(timeout=HTTP_TIMEOUT, follow_redirects=False)

SOLANA_RPC = os.environ.get("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
JUPITER = "https://lite-api.jup.ag"
DEXSCREENER = "https://api.dexscreener.com"
GECKOTERMINAL = "https://api.geckoterminal.com/api/v2"
LLAMA = "https://api.llama.fi"
YIELDS = "https://yields.llama.fi"
STABLECOINS_API = "https://stablecoins.llama.fi"
COINGECKO = "https://api.coingecko.com/api/v3"
PYTH_HERMES = "https://hermes.pyth.network"
PUMPFUN = "https://frontend-api-v3.pump.fun"
MAGICEDEN = "https://api-mainnet.magiceden.dev/v2"
FNG = "https://api.alternative.me"

LAMPORTS_PER_SOL = 1_000_000_000
U64_MAX = 18446744073709551615

# Well-known Solana programs and mints.
SYSTEM_PROGRAM = "11111111111111111111111111111111"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
STAKE_PROGRAM = "Stake11111111111111111111111111111111111111"
VOTE_PROGRAM = "Vote111111111111111111111111111111111111111"
ATA_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
WSOL = "So11111111111111111111111111111111111111112"
USDT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"

# Curated Solana majors for batch-price / cross-source endpoints.
MAJOR_MINTS = {
    "SOL": WSOL,
    "USDC": SOLANA_USDC,
    "USDT": USDT,
    "JUP": "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",
    "JTO": "jtojtomepa8beP8AuQc6eXt5FriJwfFMwQx2v2f9mCL",
    "PYTH": "HZ1JovNiVvGrGNiiYvEozEVgZ58xaU3RKwX8eACQBCt3",
    "WIF": "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm",
    "BONK": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",
    "RAY": "4k3Dyjzvzp8eMZWUXbBCjEvwSkkk59S5iCNLY3QrkX6R",  # verified vs Jupiter token search Dec 24, 2026 (was ...X6P: Jupiter price v3 returned {} -> RAY null)
}

# ===== tiny TTL cache (public RPC / free APIs are rate-limited) =====

_CACHE = {}


def _cache_get(key):
    ent = _CACHE.get(key)
    if ent and ent[0] > time.time():
        return ent[1]
    return None


def _cache_put(key, value, ttl):
    if ttl and ttl > 0:
        _CACHE[key] = (time.time() + ttl, value)
    return value


# ===== generic JSON GET with cache + one connection retry =====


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


async def _get_json(url, params=None, ttl=0):
    """GET a public JSON API. Returns the parsed body, or an error dict."""
    key = None
    if ttl:
        key = "GET:" + url + ":" + json.dumps(params or {}, sort_keys=True, default=str)
        hit = _cache_get(key)
        if hit is not None:
            return hit
    last_err = None
    for attempt in range(2):
        _status, data, err = await _capped_json_request(
            "GET", url, params=params)
        if not err:
            if key:
                _cache_put(key, data, ttl)
            return data
        last_err = err
        if _status != 502:
            return {"error": err, "url": _safe_url(url)}
        if attempt == 0:
            await asyncio.sleep(0.6)
    return {"error": last_err, "url": _safe_url(url)}


def _is_error(data):
    return isinstance(data, dict) and "error" in data


# ===== Solana JSON-RPC =====

# Per-method cache TTLs (seconds). Freshness-critical reads get tiny
# TTLs; slow-moving cluster data gets longer ones. The public RPC
# rate-limits aggressively, so even 2-5s of caching matters.
_RPC_TTL = {
    "getSlot": 2, "getBlockHeight": 2, "getEpochInfo": 5,
    "getRecentPerformanceSamples": 10, "getRecentPrioritizationFees": 10,
    "getBlockProduction": 30, "getSupply": 30, "getTransactionCount": 5,
    "getVoteAccounts": 60, "getLeaderSchedule": 120, "getClusterNodes": 120,
    "getVersion": 3600, "getGenesisHash": 3600, "getEpochSchedule": 3600,
    "getInflationRate": 300, "getInflationGovernor": 300,
    "getHealth": 20, "minimumLedgerSlot": 10, "getHighestSnapshotSlot": 10,
    "getMaxRetransmitSlot": 5, "getMaxShredInsertSlot": 5,
}

# Methods the public RPC throttles hard: retry with backoff on 429.
_RPC_HEAVY = {
    "getTokenLargestAccounts", "getProgramAccounts", "getBlock",
    "getVoteAccounts", "getClusterNodes", "getLeaderSchedule", "getSupply",
}

_rpc_id = [0]


async def _rpc(method, params=None, ttl=None, retries=None):
    """One Solana JSON-RPC call. Returns the `result` value, or an
    error dict {"error": ...} (the service-wide error convention)."""
    params = params or []
    if ttl is None:
        ttl = _RPC_TTL.get(method, 0)
    key = None
    if ttl:
        key = "RPC:" + method + ":" + json.dumps(params, sort_keys=True, default=str)
        hit = _cache_get(key)
        if hit is not None:
            return hit
    if retries is None:
        retries = 3 if method in _RPC_HEAVY else 1
    last_err = None
    for attempt in range(retries + 1):
        _rpc_id[0] += 1
        _status, data, _err = await _capped_json_request(
            "POST", SOLANA_RPC, allow_private=True, json_body={
                "jsonrpc": "2.0", "id": _rpc_id[0], "method": method,
                "params": params})
        if _err:
            if _status == 429:
                last_err = "upstream HTTP 429"
                if attempt < retries:
                    await asyncio.sleep(0.8 * (attempt + 1))
                    continue
                return {"error": last_err, "url": _safe_url(SOLANA_RPC)}
            if _status != 502:
                return {"error": _err, "url": _safe_url(SOLANA_RPC)}
            last_err = _err
            if attempt < retries:
                await asyncio.sleep(0.6 * (attempt + 1))
                continue
            return {"error": last_err, "url": _safe_url(SOLANA_RPC)}
        if isinstance(data, dict) and data.get("error"):
            err = data["error"]
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            code = err.get("code") if isinstance(err, dict) else None
            if code == -32429 or "429" in str(msg) or "rate" in str(msg).lower():
                if attempt < retries:
                    await asyncio.sleep(0.8 * (attempt + 1))
                    continue
            return {"error": f"RPC error: {_safe_err(msg)}", "url": _safe_url(SOLANA_RPC)}
        result = data.get("result") if isinstance(data, dict) else None
        if key:
            _cache_put(key, result, ttl)
        return result
    return {"error": _safe_err(last_err), "url": _safe_url(SOLANA_RPC)}


# ===== small helpers =====

def _sol(lamports):
    """Lamports -> SOL as a float (None-safe)."""
    if lamports is None:
        return None
    return lamports / LAMPORTS_PER_SOL


def _round(x, nd=6):
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        return round(float(x), nd)
    return x


def _fnum(x):
    """Best-effort float conversion (APIs mix strings and numbers)."""
    try:
        if x is None:
            return None
        return float(x)
    except (TypeError, ValueError):
        return None


def _is_sol_address(s):
    if not isinstance(s, str) or not (32 <= len(s) <= 44):
        return False
    try:
        from solders.pubkey import Pubkey
        Pubkey.from_string(s)
        return True
    except Exception:
        return False


def _on_curve(s):
    try:
        from solders.pubkey import Pubkey
        return bool(Pubkey.from_string(s).is_on_curve())
    except Exception:
        return None


def _err_addr(param="address"):
    return {"error": f"invalid Solana {param} (expected a base58 public key)"}


# ===== Jupiter (prices + token metadata) =====

async def _jupiter_prices(mints, ttl=15):
    """Jupiter price v3 for a list of mints -> {mint: price-entry}."""
    if not mints:
        return {}
    data = await _get_json(
        f"{JUPITER}/price/v3", params={"ids": ",".join(mints)}, ttl=ttl
    )
    if _is_error(data) or not isinstance(data, dict):
        return data if _is_error(data) else {}
    # Stablecoin sanity guard: null + annotate out-of-band known-
    # stable entries (on copies — the cached payload stays raw) so
    # no caller can ship or compute from a possibly wrong price.
    out = dict(data)
    for mint, entry in data.items():
        if isinstance(entry, dict):
            rej = _stablecoin_sanity(mint, entry.get("usdPrice"))
            if rej:
                entry = dict(entry)
                entry["usdPrice"] = None
                entry["stablecoin_sanity_rejected"] = rej
                out[mint] = entry
    return out


async def _sol_price_usd():
    """Live SOL price in USD from Jupiter price v3 (cached 30s)."""
    data = await _jupiter_prices([WSOL], ttl=30)
    entry = data.get(WSOL) if isinstance(data, dict) else None
    if isinstance(entry, dict):
        return _fnum(entry.get("usdPrice"))
    return None


# ===== EURC FX rate (USD per EURC) =====
# The EURC accepts option on every route is priced by a DynamicPrice
# callable that reads this cache at request time, so the amount tracks
# the live rate without a restart. The cache is seeded synchronously at
# import (below) and refreshed hourly by a background task started at
# app startup. A failed refresh keeps the last good rate; if the seed
# fetch fails, no EURC options are built at all and the service is
# USDC-only — a wrong EURC price is never served.
_EURC_FX = {"usd_per_eurc": None, "fetched_at": 0.0, "source": None}
_EURC_FX_REFRESH_SECONDS = 3600
# Defensive only: used if a EURC price is ever requested with an empty
# cache (unreachable while the route builder gates on a seeded rate).
# Chosen above any EUR/USD level in the float era so it cannot
# undercharge.
_EURC_FX_LAST_RESORT_USD = 0.90


def _eurc_rate_from_dex_pairs(pairs):
    """USD per EURC from DexScreener Solana pairs with EURC as base."""
    if not pairs:
        return None
    base_pairs = [
        p for p in pairs
        if p.get("chainId") == "solana"
        and (p.get("baseToken") or {}).get("address") == SOLANA_EURC
    ]
    best = None
    best_liq = -1.0
    for p in base_pairs:
        liq = _fnum((p.get("liquidity") or {}).get("usd")) or 0.0
        if liq > best_liq:
            best, best_liq = p, liq
    if not best:
        return None
    rate = _fnum(best.get("priceUsd"))
    lo, hi = _EURC_USD_BAND
    return rate if rate and lo <= rate <= hi else None


def _eurc_rate_sync_fetch():
    """Blocking USD-per-EURC fetch: DexScreener, then Frankfurter (ECB)."""
    try:
        _data = _sync_get_json_capped(
            f"{DEXSCREENER}/latest/dex/tokens/{SOLANA_EURC}")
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
    """Async USD-per-EURC: Jupiter price v3, then DexScreener/Frankfurter."""
    data = await _jupiter_prices([SOLANA_EURC], ttl=30)
    entry = data.get(SOLANA_EURC) if isinstance(data, dict) else None
    if isinstance(entry, dict):
        rate = _fnum(entry.get("usdPrice"))
        lo, hi = _EURC_USD_BAND
        if rate and lo <= rate <= hi:
            return rate, "jupiter"
    pairs_data = await _get_json(
        f"{DEXSCREENER}/latest/dex/tokens/{SOLANA_EURC}", ttl=30
    )
    if isinstance(pairs_data, dict) and not _is_error(pairs_data):
        rate = _eurc_rate_from_dex_pairs(pairs_data.get("pairs"))
        if rate:
            return rate, "dexscreener"
    return await asyncio.to_thread(_eurc_rate_sync_fetch_frankfurter)


def _eurc_rate_sync_fetch_frankfurter():
    """Frankfurter-only fetch (run in a thread from the async path)."""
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


def _eurc_seed_fx_cache():
    """Seed the FX cache once at import. Failure leaves it empty, which
    the route builder treats as 'EURC unavailable' (USDC-only)."""
    if not EURC_ENABLED:
        return
    rate, source = _eurc_rate_sync_fetch()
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
    _stable_atomic_amount; 0.0001 caps the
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
    the freshest cached FX rate. Returns an AssetAmount dict; the SVM
    exact scheme adds the facilitator's feePayer to extra itself.
    """
    def _price(_ctx):
        return {
            "amount": _eurc_atomic_amount(usd_price),
            "asset": SOLANA_EURC,
            "extra": {},
        }

    return _price


_eurc_seed_fx_cache()


# ===== Extra USD stablecoin FX rates (USD per token) =====
# The EURC design above, generalised to the USD stablecoins in
# EXTRA_STABLE_TOKENS: each token's accepts option on every route is
# priced by a DynamicPrice callable that reads a per-token cache at
# request time. Each cache is seeded synchronously at import (below)
# and refreshed hourly by a background task started at app startup.
# A failed refresh keeps the last good rate; if the seed fetch fails
# — or the live rate sits outside the USD-peg sanity band — the token
# is not offered on any route at all: a wrong price is never served.
# (The band matters in practice: on 2026-12-05 AUSD's Solana market
# was nearly empty — deepest DexScreener pool ~$815 pricing it ~$0.66,
# Jupiter ~$0.57 — so AUSD stays dark until its market prices it like
# a dollar again, while the other four seed inside the band.)
_STABLE_FX = {}  # symbol -> {"usd_per_token", "fetched_at", "source"}
_STABLE_FX_REFRESH_SECONDS = 3600
# _STABLE_USD_BAND (0.90, 1.10) is defined by the sanity guard above.
# Defensive only: used if a price is ever requested with an empty
# cache (unreachable while the route builder gates on a seeded rate).
# Chosen above the peg so it can only overcharge, never undercharge.
_STABLE_FX_LAST_RESORT_USD = 0.90


def _stable_rate_in_band(rate):
    return rate is not None and _STABLE_USD_BAND[0] <= rate <= _STABLE_USD_BAND[1]


def _stable_rate_from_dex_pairs(pairs, mint):
    """USD per token from DexScreener Solana pairs with mint as base."""
    if not pairs:
        return None
    base_pairs = [
        p for p in pairs
        if p.get("chainId") == "solana"
        and (p.get("baseToken") or {}).get("address") == mint
    ]
    best = None
    best_liq = -1.0
    for p in base_pairs:
        liq = _fnum((p.get("liquidity") or {}).get("usd")) or 0.0
        if liq > best_liq:
            best, best_liq = p, liq
    if not best:
        return None
    return _fnum(best.get("priceUsd"))


def _stable_combine_rates(local_rates, global_rate):
    """Sane conversion rate from local (Jupiter/DexScreener — the
    same thin Solana pools, so one candidate) and global
    (CoinGecko) reads. Both present: median with the $1 peg, so a
    thin local pool cannot move the rate (Dec 24, 2026: frxUSD
    Solana liquidity ~$444 priced it $0.9875 vs $0.9999 global, a
    ~1.3% misprice on every frxUSD accept; a genuine depeg both
    sides agree on still passes through). Local only: clamp to
    within 1% of peg."""
    local = None
    # A numeric local read outside the peg band is a broken/empty
    # local market (AUSD Solana ~$0.34), not missing data: stay
    # dark instead of pricing at the global rate.
    if any(isinstance(r, (int, float)) and r
           and not _stable_rate_in_band(r) for r in local_rates) and \
            not any(_stable_rate_in_band(r) for r in local_rates):
        return None
    vals = sorted(r for r in local_rates if _stable_rate_in_band(r))
    if vals:
        local = vals[len(vals) // 2] if len(vals) % 2 else \
            (vals[len(vals) // 2 - 1] + vals[len(vals) // 2]) / 2
    glob = global_rate if _stable_rate_in_band(global_rate) else None
    if local and glob:
        if abs(local / glob - 1) > 0.02:
            # Local market is broken/empty (AUSD Solana ~$0.66 vs
            # $1 global): stay dark rather than price at global.
            return None
        return sorted([local, glob, 1.0])[1]
    if local:
        return min(max(local, 0.99), 1.01)
    if glob:
        return min(max(glob, 0.99), 1.01)
    return None


def _stable_rate_from_defillama(spec, data):
    """USD per token from a DefiLlama coins.llama.fi prices response
    (global fallback when CoinGecko misses/rate-limits at consolidated
    startup; mirrors the Base/Polygon rails, Dec 26, 2026). Band- and
    confidence-gated like the other rails."""
    try:
        want = f"solana:{spec['mint']}"
        coin = next(v for k, v in data["coins"].items() if k == want)
        rate = float(coin["price"])
        if float(coin.get("confidence") or 0) < 0.5:
            return None
    except Exception:
        return None
    return rate if _stable_rate_in_band(rate) else None


def _stable_rate_sync_fetch(spec):
    """Blocking USD-per-token fetch: Jupiter + DexScreener (local)
    and CoinGecko (global, DefiLlama fallback), combined by
    _stable_combine_rates."""
    local_rates, global_rate = [], None
    global_src = "coingecko"
    try:
        _data = _sync_get_json_capped(
            f"{JUPITER}/price/v3", params={"ids": spec["mint"]})
        if isinstance(_data, dict):
            entry = _data.get(spec["mint"])
            if isinstance(entry, dict):
                local_rates.append(_fnum(entry.get("usdPrice")))
    except Exception:
        pass
    try:
        _data = _sync_get_json_capped(
            f"{DEXSCREENER}/latest/dex/tokens/{spec['mint']}")
        if isinstance(_data, dict):
            local_rates.append(_stable_rate_from_dex_pairs(
                _data.get("pairs"), spec["mint"]))
    except Exception:
        pass
    try:
        _data = _sync_get_json_capped(
            f"{COINGECKO}/simple/token_price/solana",
            params={"contract_addresses": spec["mint"],
                    "vs_currencies": "usd"})
        if isinstance(_data, dict):
            entry = _data.get(spec["mint"])
            if isinstance(entry, dict):
                global_rate = _fnum(entry.get("usd"))
    except Exception:
        pass
    if not global_rate:
        try:
            _data = _sync_get_json_capped(
                "https://coins.llama.fi/prices/current/"
                f"solana:{spec['mint']}")
            if isinstance(_data, dict):
                global_rate = _stable_rate_from_defillama(spec, _data)
                if global_rate:
                    global_src = "defillama"
        except Exception:
            pass
    rate = _stable_combine_rates(local_rates, global_rate)
    if rate:
        return rate, f"local+{global_src} median-peg"
    return None, None


async def _stable_rate_async_fetch(spec):
    """Async USD-per-token: Jupiter + DexScreener (local) and
    CoinGecko (global), combined by _stable_combine_rates."""
    local_rates, global_rate = [], None
    data = await _jupiter_prices([spec["mint"]], ttl=30)
    entry = data.get(spec["mint"]) if isinstance(data, dict) else None
    if isinstance(entry, dict):
        local_rates.append(_fnum(entry.get("usdPrice")))
    pairs_data = await _get_json(
        f"{DEXSCREENER}/latest/dex/tokens/{spec['mint']}", ttl=30
    )
    if isinstance(pairs_data, dict) and not _is_error(pairs_data):
        local_rates.append(_stable_rate_from_dex_pairs(
            pairs_data.get("pairs"), spec["mint"]))
    cg = await _get_json(
        f"{COINGECKO}/simple/token_price/solana"
        f"?contract_addresses={spec['mint']}&vs_currencies=usd", ttl=30)
    global_src = "coingecko"
    if isinstance(cg, dict) and not _is_error(cg):
        entry = cg.get(spec["mint"])
        if isinstance(entry, dict):
            global_rate = _fnum(entry.get("usd"))
    if not global_rate:
        llama = await _get_json(
            "https://coins.llama.fi/prices/current/"
            f"solana:{spec['mint']}", ttl=30)
        if isinstance(llama, dict) and not _is_error(llama):
            global_rate = _stable_rate_from_defillama(spec, llama)
            if global_rate:
                global_src = "defillama"
    rate = _stable_combine_rates(local_rates, global_rate)
    if rate:
        return rate, f"local+{global_src} median-peg"
    return None, None


def _stable_seed_fx_cache():
    """Seed every token's FX cache at import, retrying failures.

    Dec 26, 2026: this rail had neither the seed retry nor the
    DefiLlama fallback the Base/Polygon rails got, so one transient
    CoinGecko rate-limit at consolidated startup (all rails seed at
    once) would keep a token dark for the process lifetime, accepts
    being frozen at import. Retry only failed tokens (3 attempts
    total, 3s/6s backoff). A token whose seed still fails — or whose
    local market prices outside the peg band (AUSD Solana ~$0.34 on
    ~$28 liquidity vs ~$0.999 global, read live Dec 26, 2026: the
    _stable_combine_rates local-market veto, by design) — stays
    unoffered; a wrong price is still never served."""
    for spec in EXTRA_STABLE_TOKENS:
        _STABLE_FX[spec["symbol"]] = {
            "usd_per_token": None, "fetched_at": 0.0, "source": None,
        }
    _pending = [spec for spec in EXTRA_STABLE_TOKENS if spec["enabled"]]
    for _attempt in range(3):
        _failed = []
        for spec in _pending:
            rate, source = _stable_rate_sync_fetch(spec)
            if not rate:
                _failed.append(spec)
                continue
            _STABLE_FX[spec["symbol"]].update(
                usd_per_token=rate, fetched_at=time.time(), source=source
            )
            print(
                f"[stable] FX seeded: 1 {spec['symbol']} = ${rate:.4f} "
                f"(via {source})",
                file=sys.stderr,
            )
        _pending = _failed
        if not _pending:
            return
        if _attempt < 2:
            time.sleep(3 * (_attempt + 1))
    for spec in _pending:
        print(
            f"[stable] FX seed failed or out-of-band for "
            f"{spec['symbol']}; not offering it",
            file=sys.stderr,
        )


async def _stable_fx_refresh_loop():
    """Refresh the stablecoin FX caches hourly; an out-of-band or
    failed fetch keeps the last good rate (EURC semantics)."""
    while True:
        await asyncio.sleep(_STABLE_FX_REFRESH_SECONDS)
        for spec in EXTRA_STABLE_TOKENS:
            if not spec["enabled"]:
                continue
            if (_STABLE_FX.get(spec["symbol"]) or {}).get(
                    "usd_per_token") is None:
                # Seed-dark token: accepts are frozen at import, so a
                # later refresh must not flip health/manifest to
                # accepted=true for an accept the 402s do not carry
                # (Base rail contract, Dec 25, 2026).
                continue
            try:
                rate, source = await _stable_rate_async_fetch(spec)
            except Exception:
                rate, source = None, None
            if rate:
                _STABLE_FX[spec["symbol"]].update(
                    usd_per_token=rate, fetched_at=time.time(),
                    source=source,
                )
            else:
                print(
                    f"[stable] FX refresh failed for {spec['symbol']}; "
                    f"keeping last good rate",
                    file=sys.stderr,
                )


def _stable_atomic_amount(spec, usd_price: str):
    """Atomic amount for a USD price string like '$0.01'.

    Converts at the cached rate and rounds UP to 0.0001-token
    granularity so the option never undercharges versus the USD
    price. (Dec 24, 2026: the old nearest-1000-atomic rule was
    0.001-token granularity on 6-decimal mints, turning a sane
    ~$0.999 rate into 0.011 token for a $0.01 route — 10% over.)
    """
    cache = _STABLE_FX.get(spec["symbol"]) or {}
    rate = cache.get("usd_per_token")
    if not rate or time.time() - cache.get("fetched_at", 0) > 6 * 3600:
        rate = _STABLE_USD_BAND[0]  # stale FX expires (audit)
    usd = float(str(usd_price).lstrip("$"))
    gran = 10 ** max(spec["decimals"] - 4, 0)
    atomic = math.ceil((usd / rate) * (10 ** spec["decimals"]) / gran) * gran
    return str(int(atomic))


def _stable_dynamic_price(spec, usd_price: str):
    """DynamicPrice callable for one route's extra-token accepts option.

    The x402 middleware resolves this per request, so the amount uses
    the freshest cached FX rate. Returns an AssetAmount dict; the SVM
    exact scheme adds the facilitator's feePayer to extra itself.
    """
    def _price(_ctx):
        return {
            "amount": _stable_atomic_amount(spec, usd_price),
            "asset": spec["mint"],
            "extra": {},
        }

    return _price


def _stable_live(spec):
    """True when the token is enabled AND a sane rate was seeded."""
    if not spec["enabled"]:
        return False
    cache = _STABLE_FX.get(spec["symbol"]) or {}
    return cache.get("usd_per_token") is not None


_stable_seed_fx_cache()


async def _jupiter_search(query, ttl=60):
    """Jupiter token search -> list of token metadata entries."""
    data = await _get_json(f"{JUPITER}/tokens/v2/search", params={"query": query}, ttl=ttl)
    if _is_error(data):
        return data
    return data if isinstance(data, list) else []


def _jupiter_token_trim(t):
    stats = t.get("stats24h") or {}
    return {
        "mint": t.get("id"),
        "name": t.get("name"),
        "symbol": t.get("symbol"),
        "decimals": t.get("decimals"),
        "icon": t.get("icon"),
        "tags": t.get("tags"),
        "buy_volume_24h": _round(_fnum(stats.get("buyVolume")), 2),
        "sell_volume_24h": _round(_fnum(stats.get("sellVolume")), 2),
        "holder_count": t.get("holderCount"),
        "fdv": _round(_fnum(t.get("fdv")), 2),
        "market_cap": _round(_fnum(t.get("mcap")), 2),
        "liquidity": _round(_fnum(t.get("liquidity")), 2),
        "price_usd": _round(_fnum(t.get("usdPrice")), 8),
        "organic_score": t.get("organicScore"),
        "is_verified": "verified" in (t.get("tags") or []),
    }


# ===== Dexscreener (Solana pairs; BASE-asset filtering) =====

async def _ds_token_pairs(mint, ttl=20):
    """All Dexscreener pairs for a token on Solana (either side)."""
    data = await _get_json(f"{DEXSCREENER}/latest/dex/tokens/{mint}", ttl=ttl)
    if _is_error(data):
        return data
    pairs = data.get("pairs") if isinstance(data, dict) else None
    if not pairs:
        return {"error": "no DEX pairs found for token", "token": mint}
    return [p for p in pairs if p.get("chainId") == "solana"]


async def _ds_base_pairs(mint, ttl=20):
    """Solana pairs where the token is the BASE asset.

    Dexscreener's token endpoint also returns pairs where the token is
    only the QUOTE currency; counting those as the token's own pairs
    misstates its price/liquidity (the quote-side bug found on the Base
    service). Always filter to base-asset pairs for token statistics.
    """
    pairs = await _ds_token_pairs(mint, ttl=ttl)
    if _is_error(pairs):
        return pairs
    base_pairs = [p for p in pairs
                  if (p.get("baseToken") or {}).get("address") == mint]
    if mint in _KNOWN_STABLECOINS and base_pairs:
        kept = [p for p in base_pairs
                if not _stablecoin_sanity(mint, p.get("priceUsd"))]
        if not kept:
            deepest = max(base_pairs, key=lambda p: _fnum(
                (p.get("liquidity") or {}).get("usd")) or 0.0)
            return _stablecoin_guard_error(mint, deepest.get("priceUsd"))
        return kept
    return base_pairs


def _best_pair(pairs):
    """Pick the Dexscreener pair with the most liquidity."""
    if not pairs:
        return None
    def liq(p):
        return _fnum((p.get("liquidity") or {}).get("usd")) or 0.0
    return max(pairs, key=liq)


def _trim_pair(p):
    out = {
        "chain": p.get("chainId"),
        "dex": p.get("dexId"),
        "pair": p.get("pairAddress"),
        "url": p.get("url"),
        "base_token": (p.get("baseToken") or {}).get("symbol"),
        "base_address": (p.get("baseToken") or {}).get("address"),
        "quote_token": (p.get("quoteToken") or {}).get("symbol"),
        "quote_address": (p.get("quoteToken") or {}).get("address"),
        "price_usd": p.get("priceUsd"),
        "price_native": p.get("priceNative"),
        "liquidity_usd": (p.get("liquidity") or {}).get("usd"),
        "volume_24h": (p.get("volume") or {}).get("h24"),
        "market_cap": p.get("marketCap"),
        "fdv": p.get("fdv"),
        "pair_created_at": p.get("pairCreatedAt"),
    }
    if p.get("chainId") == "solana":
        rej = _stablecoin_sanity(
            (p.get("baseToken") or {}).get("address"), p.get("priceUsd"))
        if rej:
            out["price_usd"] = None
            out["price_sanity"] = "rejected_out_of_band"
            out["stablecoin_symbol"] = rej["symbol"]
            out["rejected_price_usd"] = rej["rejected_price_usd"]
            out["sanity_band_usd"] = rej["sanity_band_usd"]
    return out


async def _ds_search(query, ttl=20):
    """Dexscreener search, Solana pairs only."""
    data = await _get_json(f"{DEXSCREENER}/latest/dex/search", params={"q": query}, ttl=ttl)
    if _is_error(data):
        return data
    pairs = data.get("pairs") if isinstance(data, dict) else None
    if not pairs:
        return {"error": "no DEX pairs found", "query": query}
    return [p for p in pairs if p.get("chainId") == "solana"]


async def _ds_boosts(kind, ttl=30):
    """Dexscreener token boosts ('top' or 'latest'), Solana only."""
    data = await _get_json(f"{DEXSCREENER}/token-boosts/{kind}/v1", ttl=ttl)
    if _is_error(data):
        return data
    items = data if isinstance(data, list) else []
    return [b for b in items if b.get("chainId") == "solana"]


def _trim_boost(b):
    return {
        "token": b.get("tokenAddress"),
        "chain": b.get("chainId"),
        "url": b.get("url"),
        "description": (b.get("description") or "")[:200] or None,
        "boost_amount": b.get("amount"),
        "boost_total": b.get("totalAmount"),
        "links": b.get("links"),
    }


# ===== GeckoTerminal (Solana pools) =====

async def _gt(path, ttl=30):
    return await _get_json(f"{GECKOTERMINAL}{path}", ttl=ttl)


def _gt_pool_trim(pool):
    a = pool.get("attributes") or {}
    rel = pool.get("relationships") or {}
    out = {
        "pool": a.get("address"),
        "name": a.get("name"),
        "dex": ((rel.get("dex") or {}).get("data") or {}).get("id"),
        "base_token": ((rel.get("base_token") or {}).get("data") or {}).get("id"),
        "quote_token": ((rel.get("quote_token") or {}).get("data") or {}).get("id"),
        "base_price_usd": _fnum(a.get("base_token_price_usd")),
        "quote_price_usd": _fnum(a.get("quote_token_price_usd")),
        "reserve_usd": _round(_fnum(a.get("reserve_in_usd")), 2),
        "volume_24h_usd": _round(_fnum((a.get("volume_usd") or {}).get("h24")), 2),
        "volume_1h_usd": _round(_fnum((a.get("volume_usd") or {}).get("h1")), 2),
        "price_change_24h_pct": _fnum((a.get("price_change_percentage") or {}).get("h24")),
        "txns_24h": (a.get("transactions") or {}).get("h24"),
        "created_at": a.get("pool_created_at"),
        "fdv_usd": _round(_fnum(a.get("fdv_usd")), 2),
        "market_cap_usd": _round(_fnum(a.get("market_cap_usd")), 2),
    }
    for side in ("base", "quote"):
        token_id = str(out.get(f"{side}_token") or "")
        mint = token_id.rsplit("_", 1)[-1]
        rej = _stablecoin_sanity(mint, out.get(f"{side}_price_usd"))
        if rej:
            out[f"{side}_price_usd"] = None
            out[f"{side}_price_sanity"] = "rejected_out_of_band"
            out[f"{side}_rejected_price_usd"] = rej["rejected_price_usd"]
            out["sanity_band_usd"] = rej["sanity_band_usd"]
    return out


# ===== DeFiLlama (cached heavy payloads) =====

async def _llama_protocols(ttl=300):
    return await _get_json(f"{LLAMA}/protocols", ttl=ttl)


async def _llama_chains(ttl=120):
    return await _get_json(f"{LLAMA}/v2/chains", ttl=ttl)


async def _llama_yield_pools(ttl=300):
    data = await _get_json(f"{YIELDS}/pools", ttl=ttl)
    if _is_error(data):
        return data
    pools = data.get("data") if isinstance(data, dict) else None
    return pools or []


async def _llama_stablecoins(ttl=300):
    data = await _get_json(
        f"{STABLECOINS_API}/stablecoins", params={"includePrices": "true"}, ttl=ttl
    )
    if _is_error(data):
        return data
    return data.get("peggedAssets") if isinstance(data, dict) else None


def _solana_protocols(protocols):
    """Protocols with a Solana TVL entry, richest first."""
    out = []
    for p in protocols or []:
        ct = (p.get("chainTvls") or {}).get("Solana")
        if ct:
            out.append(p)
    out.sort(key=lambda p: -((p.get("chainTvls") or {}).get("Solana") or 0))
    return out


def _trim_protocol(p):
    return {
        "name": p.get("name"),
        "slug": p.get("slug"),
        "symbol": p.get("symbol"),
        "category": p.get("category"),
        "solana_tvl": _round(_fnum((p.get("chainTvls") or {}).get("Solana")), 2),
        "total_tvl": _round(_fnum(p.get("tvl")), 2),
        "change_1d_pct": _round(_fnum(p.get("change_1d")), 3),
        "change_7d_pct": _round(_fnum(p.get("change_7d")), 3),
        "url": p.get("url"),
    }


def _trim_yield_pool(p):
    return {
        "pool": p.get("pool"),
        "project": p.get("project"),
        "symbol": p.get("symbol"),
        "chain": p.get("chain"),
        "tvl_usd": _round(_fnum(p.get("tvlUsd")), 2),
        "apy": _round(_fnum(p.get("apy")), 4),
        "apy_base": _round(_fnum(p.get("apyBase")), 4),
        "apy_reward": _round(_fnum(p.get("apyReward")), 4),
        "stablecoin": p.get("stablecoin"),
        "il_risk": p.get("ilRisk"),
        "exposure": p.get("exposure"),
    }


def _overview_top_protocols(overview, limit=10):
    """Top protocols from a DeFiLlama overview payload (dexs/fees).

    The overview response shape varies: prefer its `protocols` list
    (entries carry total24h), then breakdown24h, then the last day of
    totalDataChartBreakdown. Returns [] if none is usable.
    """
    if not isinstance(overview, dict):
        return []
    protos = overview.get("protocols")
    if isinstance(protos, list) and protos:
        rows = []
        for p in protos:
            if not isinstance(p, dict):
                continue
            total = _fnum(p.get("total24h"))
            if total is None:
                continue
            rows.append({
                "name": p.get("displayName") or p.get("name"),
                "slug": p.get("slug") or p.get("name"),
                "total_24h": _round(total, 2),
                "change_1d_pct": _round(_fnum(p.get("change_1d")), 3),
            })
        rows.sort(key=lambda r: -(r["total_24h"] or 0))
        if rows:
            return rows[:limit]
    breakdown = overview.get("breakdown24h")
    if isinstance(breakdown, dict) and breakdown:
        rows = []
        for chain_map in breakdown.values():
            if isinstance(chain_map, dict):
                for name, val in chain_map.items():
                    v = _fnum(val[0] if isinstance(val, list) and val else val)
                    if v is not None:
                        rows.append({"name": name, "slug": name, "total_24h": _round(v, 2),
                                     "change_1d_pct": None})
        rows.sort(key=lambda r: -(r["total_24h"] or 0))
        if rows:
            return rows[:limit]
    chart_bd = overview.get("totalDataChartBreakdown")
    if isinstance(chart_bd, list) and chart_bd:
        last = chart_bd[-1]
        if isinstance(last, list) and len(last) == 2 and isinstance(last[1], dict):
            rows = [{"name": k, "slug": k, "total_24h": _round(_fnum(v), 2),
                     "change_1d_pct": None}
                    for k, v in last[1].items() if _fnum(v) is not None]
            rows.sort(key=lambda r: -(r["total_24h"] or 0))
            return rows[:limit]
    return []


# ===== Pyth Hermes (feed directory — price updates are key-gated) =====

async def _pyth_feeds(query=None, ttl=600):
    params = {"asset_type": "crypto"}
    if query:
        params["query"] = query
    return await _get_json(f"{PYTH_HERMES}/v2/price_feeds", params=params, ttl=ttl)


def _trim_pyth_feed(f):
    a = f.get("attributes") or {}
    return {
        "id": f.get("id"),
        "symbol": a.get("symbol"),
        "base": a.get("base"),
        "quote_currency": a.get("quote_currency"),
        "display_symbol": a.get("display_symbol"),
        "asset_type": a.get("asset_type"),
        "market_open": (f.get("market_hours") or {}).get("is_open"),
    }


# ===== SPL token helpers (RPC) =====

async def _mint_info(mint):
    """Parsed mint account info via getAccountInfo (jsonParsed)."""
    res = await _rpc("getAccountInfo", [mint, {"encoding": "jsonParsed"}])
    if _is_error(res):
        return res
    value = (res or {}).get("value")
    if not value:
        return {"error": "account not found", "mint": mint}
    parsed = ((value.get("data") or {}).get("parsed") or {})
    if parsed.get("type") != "mint":
        return {"error": "account is not an SPL token mint", "mint": mint,
                "owner_program": value.get("owner")}
    return {"info": parsed.get("info") or {}, "owner_program": value.get("owner"),
            "lamports": value.get("lamports"),
            "slot": ((res or {}).get("context") or {}).get("slot")}


async def _token_accounts_by_owner(owner, mint=None, program=None):
    """getTokenAccountsByOwner (jsonParsed). Returns the value list.

    The RPC filter map must contain a SINGLE key — {mint} XOR
    {programId}; passing both is rejected ("expected map with a single
    key"). When both are requested, query by mint (the canonical form;
    the node resolves the mint's token program) and post-filter the
    returned accounts by their owner program.
    """
    filt = {}
    if mint:
        filt["mint"] = mint
    elif program:
        filt["programId"] = program
    res = await _rpc("getTokenAccountsByOwner", [owner, filt, {"encoding": "jsonParsed"}])
    if _is_error(res):
        return res
    value = (res or {}).get("value") or []
    if mint and program:
        value = [e for e in value
                 if (e.get("account") or {}).get("owner") == program]
    return value


def _trim_token_account(entry, program=None):
    acct = entry.get("account") or {}
    parsed = ((acct.get("data") or {}).get("parsed") or {})
    info = parsed.get("info") or {}
    amt = info.get("tokenAmount") or {}
    return {
        "account": entry.get("pubkey"),
        "mint": info.get("mint"),
        "owner": info.get("owner"),
        "amount": amt.get("uiAmount"),
        "amount_raw": amt.get("amount"),
        "decimals": amt.get("decimals"),
        "program": program,
        "lamports": acct.get("lamports"),
        "state": info.get("state"),
    }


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


# ===== SERVICE STATUS =====

@endpoint("/mcp/status", "$0.01",
          "MCP server status for the Solana x402 service. Use when checking whether this service is online before routing calls to it. $0.01 USDC per call.",
          "status", ["status", "mcp", "solana"], "mcp-status")
async def mcp_status():
    return {"status": "online", "version": "5.0", "endpoints": len(REGISTRY),
            "network": "solana", "data_chain": "solana", "x402_version": "2.9.0"}


@endpoint("/mcp/tools", "$0.01",
          "MCP tools list for the Solana x402 service. Use when discovering which MCP tools this service exposes before selecting one. $0.01 USDC per call.",
          "status", ["tools", "mcp", "solana"], "mcp-tools")
async def mcp_tools():
    # Generated from the registry at request time, so it always matches
    # the live route set.
    return {
        "tools": [
            {"name": e["id"], "price": e["price"].lstrip("$"), "endpoint": e["path"]}
            for e in REGISTRY
        ],
        "pricing_model": "per_call_usdc_on_solana",
        "wallet": WALLET_ADDRESS,
        "x402_version": "2.9.0",
    }


# ===== CHAIN (Solana RPC) =====

@endpoint("/chain/slot", "$0.01",
          "Current Solana slot (finalized). Use when inspecting chain timing, blocks, or ledgers before selecting a narrower lookup. $0.01 USDC per call.",
          "chain", ["chain", "slot", "solana"], "chain-slot")
async def chain_slot():
    slot = await _rpc("getSlot", [{"commitment": "finalized"}])
    if _is_error(slot):
        return slot
    height = await _rpc("getBlockHeight", [{"commitment": "finalized"}])
    return {"slot": slot, "block_height": height if not _is_error(height) else None,
            "network": "solana"}


@endpoint("/chain/block/latest", "$0.01",
          "Latest finalized Solana block summary: hash, height, time, transaction count. Use when anchoring a workflow to the chain’s current block or ledger state. $0.01 USDC per call.",
          "chain", ["chain", "block", "solana"], "chain-block-latest")
async def chain_block_latest():
    slot = await _rpc("getSlot", [{"commitment": "finalized"}])
    if _is_error(slot):
        return slot
    block = await _rpc("getBlock", [slot, {"encoding": "json",
                                           "transactionDetails": "signatures",
                                           "rewards": False,
                                           "maxSupportedTransactionVersion": 0}])
    if _is_error(block) or not block:
        return block if _is_error(block) else {"error": "block not available", "slot": slot}
    sigs = block.get("signatures") or []
    return {
        "slot": slot,
        "block_height": block.get("blockHeight"),
        "blockhash": block.get("blockhash"),
        "parent_slot": block.get("parentSlot"),
        "previous_blockhash": block.get("previousBlockhash"),
        "block_time": block.get("blockTime"),
        "transaction_count": len(sigs),
        "first_signatures": sigs[:5],
        "network": "solana",
    }


@endpoint("/chain/block/{slot}", "$0.01",
          "One Solana block by slot: hash, height, time, parent, transaction count and sample signatures. Use when retrieving a block or ledger already identified by its number or slot. $0.01 USDC per call.",
          "chain", ["chain", "block", "solana"], "chain-block")
async def chain_block(slot: int):
    block = await _rpc("getBlock", [slot, {"encoding": "json",
                                           "transactionDetails": "signatures",
                                           "rewards": False,
                                           "maxSupportedTransactionVersion": 0}])
    if _is_error(block):
        return block
    if not block:
        return {"error": "block not available (pruned or skipped slot)", "slot": slot}
    sigs = block.get("signatures") or []
    return {
        "slot": slot,
        "block_height": block.get("blockHeight"),
        "blockhash": block.get("blockhash"),
        "parent_slot": block.get("parentSlot"),
        "previous_blockhash": block.get("previousBlockhash"),
        "block_time": block.get("blockTime"),
        "transaction_count": len(sigs),
        "signatures": sigs[:25],
        "network": "solana",
    }


@endpoint("/chain/block/{slot}/signatures", "$0.01",
          "Transaction signatures included in one Solana block (first 50 plus total count). Use when listing the transaction signatures recorded in a known block before fetching individual transactions. $0.01 USDC per call.",
          "chain", ["chain", "block", "signatures"], "chain-block-signatures")
async def chain_block_signatures(slot: int):
    block = await _rpc("getBlock", [slot, {"encoding": "json",
                                           "transactionDetails": "signatures",
                                           "rewards": False,
                                           "maxSupportedTransactionVersion": 0}])
    if _is_error(block):
        return block
    if not block:
        return {"error": "block not available (pruned or skipped slot)", "slot": slot}
    sigs = block.get("signatures") or []
    return {"slot": slot, "count": len(sigs), "signatures": sigs[:50], "network": "solana"}


@endpoint("/chain/block-time/{slot}", "$0.01",
          "Estimated Unix timestamp of one Solana slot (getBlockTime). Use when translating a chain slot or block reference into wall-clock time for reporting or scheduling. $0.01 USDC per call.",
          "chain", ["chain", "block", "time"], "chain-block-time")
async def chain_block_time(slot: int):
    t = await _rpc("getBlockTime", [slot])
    if _is_error(t):
        return t
    return {"slot": slot, "block_time": t, "network": "solana",
            "note": None if t is not None else "no block was produced at this slot"}


@endpoint("/chain/blocks/recent", "$0.01",
          "The most recent slots that produced blocks on Solana (getBlocksWithLimit). Use when reviewing the most recent blocks before selecting one for a detailed lookup. $0.01 USDC per call.",
          "chain", ["chain", "blocks", "recent"], "chain-blocks-recent")
async def chain_blocks_recent():
    slot = await _rpc("getSlot", [{"commitment": "finalized"}])
    if _is_error(slot):
        return slot
    start = max(slot - 1000, 0)
    blocks = await _rpc("getBlocksWithLimit", [start, 25])
    if _is_error(blocks):
        return blocks
    return {"current_slot": slot, "recent_block_slots": blocks,
            "count": len(blocks or []), "network": "solana"}


@endpoint("/chain/block-production", "$0.01",
          "Solana block production for the current epoch: validator count, blocks produced, leader slots, top producers. Use when reviewing which validators produced blocks during the current epoch. $0.01 USDC per call.",
          "chain", ["chain", "validators", "blocks"], "chain-block-production")
async def chain_block_production():
    res = await _rpc("getBlockProduction", [])
    if _is_error(res):
        return res
    value = (res or {}).get("value") or {}
    by_id = value.get("byIdentity") or {}
    rows = [{"identity": k, "leader_slots": v[0], "blocks_produced": v[1]}
            for k, v in by_id.items() if isinstance(v, list) and len(v) == 2]
    rows.sort(key=lambda r: -r["blocks_produced"])
    return {
        "range": value.get("range"),
        "validator_count": len(rows),
        "total_blocks_produced": sum(r["blocks_produced"] for r in rows),
        "total_leader_slots": sum(r["leader_slots"] for r in rows),
        "top_producers": rows[:5],
        "network": "solana",
    }


@endpoint("/chain/block-production/{identity}", "$0.01",
          "Block production of one Solana validator identity in the current epoch. Use when reviewing which validators produced blocks during the current epoch. $0.01 USDC per call.",
          "chain", ["chain", "validators", "blocks"], "chain-block-production-validator")
async def chain_block_production_validator(identity: str):
    if not _is_sol_address(identity):
        return _err_addr("identity")
    res = await _rpc("getBlockProduction", [{"identity": identity}])
    if _is_error(res):
        return res
    value = (res or {}).get("value") or {}
    entry = (value.get("byIdentity") or {}).get(identity)
    return {
        "identity": identity,
        "range": value.get("range"),
        "leader_slots": entry[0] if entry else 0,
        "blocks_produced": entry[1] if entry else 0,
        "network": "solana",
    }


@endpoint("/chain/epoch/info", "$0.01",
          "Current Solana epoch info: epoch, absolute slot, slot index, slots in epoch, block height, transaction count. Use when reviewing the timing, activity, and stake figures recorded for an epoch. $0.01 USDC per call.",
          "chain", ["chain", "epoch", "solana"], "chain-epoch-info")
async def chain_epoch_info():
    info = await _rpc("getEpochInfo", [])
    if _is_error(info):
        return info
    info = dict(info or {})
    info["network"] = "solana"
    return info


@endpoint("/chain/epoch/schedule", "$0.01",
          "Solana epoch schedule: slots per epoch, leader schedule offset, warmup, first normal epoch/slot. Use when checking which validators are scheduled to lead slots in an epoch. $0.01 USDC per call.",
          "chain", ["chain", "epoch", "schedule"], "chain-epoch-schedule")
async def chain_epoch_schedule():
    sched = await _rpc("getEpochSchedule", [])
    if _is_error(sched):
        return sched
    sched = dict(sched or {})
    sched["network"] = "solana"
    return sched


@endpoint("/chain/epoch/progress", "$0.01",
          "Progress through the current Solana epoch: percent complete, slots remaining, estimated time to epoch end. Use when estimating how far the current epoch has progressed and how much remains. $0.01 USDC per call.",
          "chain", ["chain", "epoch", "progress"], "chain-epoch-progress")
async def chain_epoch_progress():
    info = await _rpc("getEpochInfo", [])
    if _is_error(info):
        return info
    samples = await _rpc("getRecentPerformanceSamples", [12])
    slot_secs = None
    if not _is_error(samples) and samples:
        tot_slots = sum(s.get("numSlots") or 0 for s in samples)
        tot_secs = sum(s.get("samplePeriodSecs") or 0 for s in samples)
        if tot_slots and tot_secs:
            slot_secs = tot_secs / tot_slots
    idx = info.get("slotIndex") or 0
    total = info.get("slotsInEpoch") or 432000
    remaining = total - idx
    return {
        "epoch": info.get("epoch"),
        "slot_index": idx,
        "slots_in_epoch": total,
        "percent_complete": round(100.0 * idx / total, 3) if total else None,
        "slots_remaining": remaining,
        "avg_slot_seconds": _round(slot_secs, 4),
        "estimated_seconds_remaining": int(remaining * slot_secs) if slot_secs else None,
        "estimated_end_unix": int(time.time() + remaining * slot_secs) if slot_secs else None,
        "network": "solana",
    }


@endpoint("/chain/leader-schedule/{epoch}", "$0.01",
          "Leader schedule summary for one Solana epoch: validator count, total leader slots, top leaders. Use when reviewing the leader schedule summary for one Solana epoch before checking which validators lead its slots. $0.01 USDC per call.",
          "chain", ["chain", "epoch", "leaders"], "chain-leader-schedule")
async def chain_leader_schedule(epoch: int):
    sched = await _rpc("getEpochSchedule", [])
    if _is_error(sched):
        return sched
    slots_per_epoch = sched.get("slotsPerEpoch") or 432000
    first_normal_slot = sched.get("firstNormalSlot") or 0
    first_slot = first_normal_slot + epoch * slots_per_epoch
    res = await _rpc("getLeaderSchedule", [first_slot, {"commitment": "finalized"}])
    if _is_error(res):
        return res
    if not res:
        return {"error": "no leader schedule available for epoch", "epoch": epoch}
    rows = [{"identity": k, "leader_slots": len(v)} for k, v in res.items()]
    rows.sort(key=lambda r: -r["leader_slots"])
    return {
        "epoch": epoch,
        "epoch_first_slot": first_slot,
        "validator_count": len(rows),
        "total_leader_slots": sum(r["leader_slots"] for r in rows),
        "top_leaders": rows[:10],
        "network": "solana",
    }


@endpoint("/chain/slot-leaders/{start}/{limit}", "$0.01",
          "Solana slot leaders starting at a slot (limit capped at 100). Use when checking which validators are scheduled to lead slots in an epoch. $0.01 USDC per call.",
          "chain", ["chain", "leaders", "slots"], "chain-slot-leaders")
async def chain_slot_leaders(start: int, limit: int):
    limit = max(1, min(limit, 100))
    leaders = await _rpc("getSlotLeaders", [start, limit])
    if _is_error(leaders):
        return leaders
    return {"start_slot": start, "count": len(leaders or []),
            "leaders": leaders, "network": "solana"}


@endpoint("/chain/supply", "$0.01",
          "Solana supply: total, circulating and non-circulating SOL (non-circulating account list replaced by its count). Use when checking Solana’s supply figures for a supply report rather than a single token’s supply. $0.01 USDC per call.",
          "chain", ["chain", "supply", "sol"], "chain-supply")
async def chain_supply():
    res = await _rpc("getSupply", [{"excludeNonCirculatingAccountsList": True}])
    if _is_error(res):
        # Some nodes ignore the exclude flag; retry plain and trim locally.
        res = await _rpc("getSupply", [])
        if _is_error(res):
            return res
    value = (res or {}).get("value") or {}
    accounts = value.get("nonCirculatingAccounts") or []
    total = value.get("total")
    circ = value.get("circulating")
    return {
        "total_lamports": total,
        "total_sol": _round(_sol(total), 2),
        "circulating_lamports": circ,
        "circulating_sol": _round(_sol(circ), 2),
        "non_circulating_lamports": value.get("nonCirculating"),
        "non_circulating_sol": _round(_sol(value.get("nonCirculating")), 2),
        "non_circulating_accounts": len(accounts),
        "circulating_percent": round(100.0 * circ / total, 3) if total and circ else None,
        "network": "solana",
    }


@endpoint("/chain/supply/circulating", "$0.01",
          "Circulating SOL supply with its USD value at the live SOL price. Use when checking Solana’s supply figures for a supply report rather than a single token’s supply. $0.01 USDC per call.",
          "chain", ["chain", "supply", "circulating"], "chain-supply-circulating")
async def chain_supply_circulating():
    res = await _rpc("getSupply", [{"excludeNonCirculatingAccountsList": True}])
    if _is_error(res):
        res = await _rpc("getSupply", [])
        if _is_error(res):
            return res
    value = (res or {}).get("value") or {}
    circ_sol = _sol(value.get("circulating"))
    price = await _sol_price_usd()
    return {
        "circulating_sol": _round(circ_sol, 2),
        "sol_price_usd": _round(price, 4),
        "circulating_value_usd": _round(circ_sol * price, 2) if circ_sol and price else None,
        "network": "solana",
    }


@endpoint("/chain/inflation", "$0.01",
          "Current Solana inflation rate: total, validator and foundation percentages for the current epoch. Use when checking Solana’s current inflation rate for a supply or staking report. $0.01 USDC per call.",
          "chain", ["chain", "inflation", "sol"], "chain-inflation")
async def chain_inflation():
    rate = await _rpc("getInflationRate", [])
    if _is_error(rate):
        return rate
    rate = dict(rate or {})
    rate["network"] = "solana"
    return rate


@endpoint("/chain/inflation/governor", "$0.01",
          "Solana inflation governor parameters: initial, terminal, taper, foundation percent and term. Use when checking the parameters that govern Solana’s inflation schedule. $0.01 USDC per call.",
          "chain", ["chain", "inflation", "governor"], "chain-inflation-governor")
async def chain_inflation_governor():
    gov = await _rpc("getInflationGovernor", [])
    if _is_error(gov):
        return gov
    gov = dict(gov or {})
    gov["network"] = "solana"
    return gov


@endpoint("/chain/performance", "$0.01",
          "Latest Solana performance sample: transactions per second over the most recent sample window. Use when checking recent Solana performance samples and average TPS before assessing current network load. $0.01 USDC per call.",
          "chain", ["chain", "performance", "tps"], "chain-performance")
async def chain_performance():
    samples = await _rpc("getRecentPerformanceSamples", [1])
    if _is_error(samples):
        return samples
    if not samples:
        return {"error": "no performance samples returned"}
    s = samples[0]
    secs = s.get("samplePeriodSecs") or 0
    return {
        "slot": s.get("slot"),
        "sample_period_secs": secs,
        "num_slots": s.get("numSlots"),
        "num_transactions": s.get("numTransactions"),
        "num_non_vote_transactions": s.get("numNonVoteTransactions"),
        "tps": round(s["numTransactions"] / secs, 2) if secs else None,
        "non_vote_tps": round(s["numNonVoteTransactions"] / secs, 2) if secs else None,
        "network": "solana",
    }


@endpoint("/chain/performance/{limit}", "$0.01",
          "Recent Solana performance samples with average TPS (limit capped at 60). Use when checking recent Solana performance samples and average TPS before assessing current network load. $0.01 USDC per call.",
          "chain", ["chain", "performance", "tps"], "chain-performance-history")
async def chain_performance_history(limit: int):
    limit = max(1, min(limit, 60))
    samples = await _rpc("getRecentPerformanceSamples", [limit])
    if _is_error(samples):
        return samples
    rows = []
    tps_vals = []
    for s in samples or []:
        secs = s.get("samplePeriodSecs") or 0
        tps = round(s["numTransactions"] / secs, 2) if secs and s.get("numTransactions") is not None else None
        if tps is not None:
            tps_vals.append(tps)
        rows.append({"slot": s.get("slot"), "num_slots": s.get("numSlots"),
                     "num_transactions": s.get("numTransactions"),
                     "num_non_vote_transactions": s.get("numNonVoteTransactions"),
                     "sample_period_secs": secs, "tps": tps})
    return {
        "samples": rows,
        "count": len(rows),
        "avg_tps": round(sum(tps_vals) / len(tps_vals), 2) if tps_vals else None,
        "network": "solana",
    }


@endpoint("/chain/version", "$0.01",
          "Solana cluster software version and feature set of the RPC node. Use when identifying the Solana cluster software version and feature set reported by the RPC node. $0.01 USDC per call.",
          "chain", ["chain", "version", "node"], "chain-version")
async def chain_version():
    v = await _rpc("getVersion", [])
    if _is_error(v):
        return v
    return {"solana_core": (v or {}).get("solana-core"),
            "feature_set": (v or {}).get("feature-set"), "network": "solana"}


@endpoint("/chain/cluster-nodes", "$0.01",
          "Solana cluster nodes summary: node count, nodes with RPC, version histogram, sample nodes. Use when reviewing the Solana cluster nodes summary before assessing node coverage or software distribution. $0.01 USDC per call.",
          "chain", ["chain", "nodes", "cluster"], "chain-cluster-nodes")
async def chain_cluster_nodes():
    nodes = await _rpc("getClusterNodes", [])
    if _is_error(nodes):
        return nodes
    nodes = nodes or []
    versions = {}
    for n in nodes:
        ver = n.get("version") or "unknown"
        versions[ver] = versions.get(ver, 0) + 1
    top_versions = sorted(versions.items(), key=lambda kv: -kv[1])[:5]
    return {
        "node_count": len(nodes),
        "nodes_with_rpc": sum(1 for n in nodes if n.get("rpc")),
        "versions": [{"version": v, "nodes": c} for v, c in top_versions],
        "sample": [{"pubkey": n.get("pubkey"), "gossip": n.get("gossip"),
                    "version": n.get("version")} for n in nodes[:10]],
        "network": "solana",
    }


@endpoint("/chain/vote-accounts", "$0.01",
          "Solana validator vote accounts summary: current and delinquent counts, total activated stake, largest validator share. Use when counting validators or stake positions before a detailed staking review. $0.01 USDC per call.",
          "chain", ["chain", "validators", "stake"], "chain-vote-accounts")
async def chain_vote_accounts():
    res = await _rpc("getVoteAccounts", [])
    if _is_error(res):
        return res
    current = (res or {}).get("current") or []
    delinquent = (res or {}).get("delinquent") or []
    total_stake = sum(v.get("activatedStake") or 0 for v in current)
    top = max(current, key=lambda v: v.get("activatedStake") or 0) if current else None
    return {
        "current_validators": len(current),
        "delinquent_validators": len(delinquent),
        "total_activated_stake_sol": _round(_sol(total_stake), 2),
        "largest_validator": {
            "vote_pubkey": top.get("votePubkey"),
            "node_pubkey": top.get("nodePubkey"),
            "stake_sol": _round(_sol(top.get("activatedStake")), 2),
            "share_percent": round(100.0 * (top.get("activatedStake") or 0) / total_stake, 3) if total_stake else None,
        } if top else None,
        "network": "solana",
    }


@endpoint("/chain/vote-accounts/current", "$0.01",
          "Top 20 current Solana validators by activated stake: vote account, node identity, stake, commission, last vote. Use when counting validators or stake positions before a detailed staking review. $0.01 USDC per call.",
          "chain", ["chain", "validators", "stake"], "chain-vote-accounts-current")
async def chain_vote_accounts_current():
    res = await _rpc("getVoteAccounts", [])
    if _is_error(res):
        return res
    current = sorted((res or {}).get("current") or [],
                     key=lambda v: -(v.get("activatedStake") or 0))[:20]
    return {
        "validators": [{
            "vote_pubkey": v.get("votePubkey"),
            "node_pubkey": v.get("nodePubkey"),
            "stake_sol": _round(_sol(v.get("activatedStake")), 4),
            "commission": v.get("commission"),
            "last_vote": v.get("lastVote"),
            "root_slot": v.get("rootSlot"),
        } for v in current],
        "count": len(current),
        "network": "solana",
    }


@endpoint("/chain/vote-accounts/delinquent", "$0.01",
          "Delinquent Solana validators: count and the 20 with the most stake at risk. Use when counting validators or stake positions before a detailed staking review. $0.01 USDC per call.",
          "chain", ["chain", "validators", "delinquent"], "chain-vote-accounts-delinquent")
async def chain_vote_accounts_delinquent():
    res = await _rpc("getVoteAccounts", [])
    if _is_error(res):
        return res
    delinquent = sorted((res or {}).get("delinquent") or [],
                        key=lambda v: -(v.get("activatedStake") or 0))
    return {
        "delinquent_count": len(delinquent),
        "validators": [{
            "vote_pubkey": v.get("votePubkey"),
            "node_pubkey": v.get("nodePubkey"),
            "stake_sol": _round(_sol(v.get("activatedStake")), 4),
            "commission": v.get("commission"),
            "last_vote": v.get("lastVote"),
        } for v in delinquent[:20]],
        "network": "solana",
    }


@endpoint("/chain/block-commitment/{slot}", "$0.01",
          "Block commitment for one Solana slot: per-cluster stake commitment levels and total active stake. Use when checking the stake commitment behind a slot before assessing its confirmation status. $0.01 USDC per call.",
          "chain", ["chain", "block", "commitment"], "chain-block-commitment")
async def chain_block_commitment(slot: int):
    res = await _rpc("getBlockCommitment", [slot])
    if _is_error(res):
        return res
    commitment = (res or {}).get("commitment")
    return {
        "slot": slot,
        "total_stake_lamports": (res or {}).get("totalStake"),
        "total_stake_sol": _round(_sol((res or {}).get("totalStake")), 2),
        "commitment_levels": commitment,
        "note": None if commitment else "commitment is only tracked for recent slots",
        "network": "solana",
    }


@endpoint("/chain/prioritization-fees", "$0.01",
          "Recent Solana prioritization fees (micro-lamports per compute unit): min, median, p75, p90, max across recent slots. Use when estimating the priority fee for a Solana transaction at current network conditions. $0.01 USDC per call.",
          "chain", ["chain", "fees", "priority"], "chain-prioritization-fees")
async def chain_prioritization_fees():
    fees = await _rpc("getRecentPrioritizationFees", [])
    if _is_error(fees):
        return fees
    vals = sorted(f.get("prioritizationFee") or 0 for f in (fees or []))
    if not vals:
        return {"error": "no prioritization fee data returned"}
    def pct(p):
        return vals[min(len(vals) - 1, int(len(vals) * p))]
    nonzero = [v for v in vals if v > 0]
    return {
        "slots_sampled": len(vals),
        "min_micro_lamports": vals[0],
        "median_micro_lamports": vals[len(vals) // 2],
        "p75_micro_lamports": pct(0.75),
        "p90_micro_lamports": pct(0.90),
        "max_micro_lamports": vals[-1],
        "slots_with_fees_percent": round(100.0 * len(nonzero) / len(vals), 1),
        "network": "solana",
    }


@endpoint("/chain/prioritization-fees/{address}", "$0.01",
          "Recent prioritization fees for transactions writing to one Solana account: median, p90 and max. Use when estimating priority fees for transactions writing to one Solana account. $0.01 USDC per call.",
          "chain", ["chain", "fees", "priority"], "chain-prioritization-fees-account")
async def chain_prioritization_fees_account(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    fees = await _rpc("getRecentPrioritizationFees", [[address]])
    if _is_error(fees):
        return fees
    vals = sorted(f.get("prioritizationFee") or 0 for f in (fees or []))
    if not vals:
        return {"error": "no prioritization fee data for account", "address": address}
    return {
        "address": address,
        "slots_sampled": len(vals),
        "median_micro_lamports": vals[len(vals) // 2],
        "p90_micro_lamports": vals[min(len(vals) - 1, int(len(vals) * 0.9))],
        "max_micro_lamports": vals[-1],
        "network": "solana",
    }


@endpoint("/chain/minimum-ledger-slot", "$0.01",
          "Minimum ledger slot still available on the Solana RPC node. Use when checking the oldest ledger slot the Solana RPC node can still serve before requesting historical data. $0.01 USDC per call.",
          "chain", ["chain", "ledger", "slot"], "chain-minimum-ledger-slot")
async def chain_minimum_ledger_slot():
    slot = await _rpc("minimumLedgerSlot", [])
    if _is_error(slot):
        return slot
    return {"minimum_ledger_slot": slot, "network": "solana"}


@endpoint("/chain/genesis-hash", "$0.01",
          "Solana mainnet genesis hash. Use when confirming the network identity of the chain before comparing it with another cluster or deployment. $0.01 USDC per call.",
          "chain", ["chain", "genesis"], "chain-genesis-hash")
async def chain_genesis_hash():
    h = await _rpc("getGenesisHash", [])
    if _is_error(h):
        return h
    return {"genesis_hash": h, "network": "solana"}


@endpoint("/chain/identity", "$0.01",
          "Identity public key of the Solana RPC node answering. Use when identifying the RPC node before recording which node supplied a chain read. $0.01 USDC per call.",
          "chain", ["chain", "node", "identity"], "chain-identity")
async def chain_identity():
    res = await _rpc("getIdentity", [])
    if _is_error(res):
        return res
    return {"identity": (res or {}).get("identity"), "network": "solana"}


@endpoint("/chain/health", "$0.01",
          "Solana cluster health as reported by the RPC node (getHealth). Use when checking service or network health before relying on time-sensitive reads. $0.01 USDC per call.",
          "chain", ["chain", "health", "node"], "chain-health")
async def chain_health():
    h = await _rpc("getHealth", [])
    if _is_error(h):
        return h
    return {"health": h, "network": "solana"}


@endpoint("/chain/snapshot-slot", "$0.01",
          "Highest full and incremental snapshot slots on the Solana RPC node. Use when checking the highest snapshot slot available from the RPC node for state-recovery work. $0.01 USDC per call.",
          "chain", ["chain", "snapshot", "node"], "chain-snapshot-slot")
async def chain_snapshot_slot():
    res = await _rpc("getHighestSnapshotSlot", [])
    if _is_error(res):
        return res
    return {"full": (res or {}).get("full"),
            "incremental": (res or {}).get("incremental"), "network": "solana"}


@endpoint("/chain/transaction-count", "$0.01",
          "Total transaction count processed by the Solana cluster. Use when checking the cumulative Solana transaction count as a chain activity indicator. $0.01 USDC per call.",
          "chain", ["chain", "transactions", "count"], "chain-transaction-count")
async def chain_transaction_count():
    n = await _rpc("getTransactionCount", [])
    if _is_error(n):
        return n
    return {"transaction_count": n, "network": "solana"}


@endpoint("/chain/stake-activation/{address}", "$0.01",
          "Activation state of one Solana stake account, computed from its on-chain delegation epochs (the legacy getStakeActivation RPC was removed). Use when checking whether a stake account is activating, active, deactivating, or inactive. $0.01 USDC per call.",
          "chain", ["chain", "stake", "activation"], "chain-stake-activation")
async def chain_stake_activation(address: str):
    if not _is_sol_address(address):
        return _err_addr("stake account")
    res = await _rpc("getAccountInfo", [address, {"encoding": "jsonParsed"}])
    if _is_error(res):
        return res
    value = (res or {}).get("value")
    if not value:
        return {"error": "account not found", "address": address}
    if value.get("owner") != STAKE_PROGRAM:
        return {"error": "account is not a stake account", "address": address,
                "owner_program": value.get("owner")}
    parsed = ((value.get("data") or {}).get("parsed") or {})
    info = parsed.get("info") or {}
    stake = info.get("stake")
    epoch_info = await _rpc("getEpochInfo", [])
    epoch = epoch_info.get("epoch") if isinstance(epoch_info, dict) else None
    if not stake:
        return {"address": address, "state": "initialized",
                "note": "stake account exists but has no delegation",
                "lamports": value.get("lamports"), "network": "solana"}
    delegation = stake.get("delegation") or {}
    act_epoch = delegation.get("activationEpoch")
    deact_epoch = delegation.get("deactivationEpoch")
    stake_lamports = delegation.get("stake")
    if deact_epoch is not None and deact_epoch != U64_MAX:
        state = "deactivating" if (epoch is not None and deact_epoch > epoch) else "inactive"
    elif act_epoch is not None and epoch is not None:
        if act_epoch < epoch:
            state = "active"
        elif act_epoch == epoch:
            state = "activating"
        else:
            state = "inactive"
    else:
        state = "unknown"
    return {
        "address": address,
        "state": state,
        "current_epoch": epoch,
        "activation_epoch": act_epoch,
        "deactivation_epoch": None if deact_epoch == U64_MAX else deact_epoch,
        "delegated_stake_lamports": stake_lamports,
        "delegated_stake_sol": _round(_sol(stake_lamports), 6),
        "voter_pubkey": delegation.get("voterPubkey"),
        "account_lamports": value.get("lamports"),
        "network": "solana",
    }


@endpoint("/chain/rent/{size}", "$0.01",
          "Minimum balance for rent exemption for a Solana account of the given data size in bytes. Use when calculating the minimum balance for rent exemption before creating a Solana account of a given data size. $0.01 USDC per call.",
          "chain", ["chain", "rent", "lamports"], "chain-rent")
async def chain_rent(size: int):
    lamports = await _rpc("getMinimumBalanceForRentExemption", [size])
    if _is_error(lamports):
        return lamports
    return {"data_bytes": size, "lamports": lamports,
            "sol": _round(_sol(lamports), 9), "network": "solana"}


# ===== TOKENS (SPL mints + Jupiter + Dexscreener + GeckoTerminal) =====

@endpoint("/tokens/{mint}/supply", "$0.01",
          "Live SPL token supply for one Solana mint (getTokenSupply): raw amount, decimals, formatted supply. Use when checking supply as part of a token’s market or contract profile. $0.01 USDC per call.",
          "token", ["token", "supply", "spl"], "token-supply")
async def token_supply(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    res = await _rpc("getTokenSupply", [mint])
    if _is_error(res):
        return res
    value = (res or {}).get("value") or {}
    return {
        "mint": mint,
        "amount_raw": value.get("amount"),
        "decimals": value.get("decimals"),
        "supply": value.get("uiAmount"),
        "supply_string": value.get("uiAmountString"),
        "network": "solana",
    }


@endpoint("/tokens/{mint}/info", "$0.01",
          "SPL mint account info: decimals, supply, mint authority, freeze authority, token program. Use when checking who can mint or freeze a token before assessing its control risks. $0.01 USDC per call.",
          "token", ["token", "mint", "spl"], "token-info")
async def token_info(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    res = await _mint_info(mint)
    if _is_error(res):
        return res
    info = res["info"]
    supply_raw = _fnum(info.get("supply"))
    decimals = info.get("decimals")
    supply_ui = supply_raw / (10 ** decimals) if supply_raw is not None and decimals is not None else None
    return {
        "mint": mint,
        "decimals": decimals,
        "supply_raw": info.get("supply"),
        "supply": supply_ui,
        "mint_authority": info.get("mintAuthority"),
        "freeze_authority": info.get("freezeAuthority"),
        "is_initialized": info.get("isInitialized"),
        "token_program": res.get("owner_program"),
        "network": "solana",
    }


@endpoint("/tokens/{mint}/decimals", "$0.01",
          "Decimals and initialization state of one SPL mint. Use when resolving a token’s decimal places before converting or displaying its raw amounts. $0.01 USDC per call.",
          "token", ["token", "decimals", "spl"], "token-decimals")
async def token_decimals(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    res = await _mint_info(mint)
    if _is_error(res):
        return res
    return {"mint": mint, "decimals": res["info"].get("decimals"),
            "is_initialized": res["info"].get("isInitialized"), "network": "solana"}


@endpoint("/tokens/{mint}/authorities", "$0.01",
          "Mint and freeze authorities of one SPL token (null means the authority is revoked). Use when checking who can mint or freeze a token before assessing its control risks. $0.01 USDC per call.",
          "token", ["token", "authority", "spl"], "token-authorities")
async def token_authorities(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    res = await _mint_info(mint)
    if _is_error(res):
        return res
    info = res["info"]
    return {
        "mint": mint,
        "mint_authority": info.get("mintAuthority"),
        "mint_authority_revoked": info.get("mintAuthority") is None,
        "freeze_authority": info.get("freezeAuthority"),
        "freeze_authority_revoked": info.get("freezeAuthority") is None,
        "network": "solana",
    }


@endpoint("/tokens/{mint}/largest-accounts", "$0.01",
          "Largest accounts holding one SPL token (getTokenLargestAccounts): top 20 token accounts with balances and share of supply. Use when checking whether token ownership is concentrated before assessing holder risk. $0.01 USDC per call.",
          "token", ["token", "holders", "spl"], "token-largest-accounts")
async def token_largest_accounts(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    res = await _rpc("getTokenLargestAccounts", [mint])
    if _is_error(res):
        return res
    value = (res or {}).get("value") or []
    supply_res = await _rpc("getTokenSupply", [mint])
    supply_raw = None
    if not _is_error(supply_res):
        supply_raw = _fnum(((supply_res or {}).get("value") or {}).get("amount"))
    rows = []
    for a in value:
        raw = _fnum(a.get("amount"))
        rows.append({
            "account": a.get("address"),
            "amount": a.get("uiAmount"),
            "amount_raw": a.get("amount"),
            "decimals": a.get("decimals"),
            "share_percent": round(100.0 * raw / supply_raw, 4) if raw is not None and supply_raw else None,
        })
    return {"mint": mint, "accounts": rows, "count": len(rows), "network": "solana"}


@endpoint("/tokens/{mint}/holders/concentration", "$0.02",
          "Holder concentration of one SPL token: share of supply held by the top 1, 5, 10 and 20 accounts. Use when checking whether token ownership is concentrated before assessing holder risk. $0.02 USDC per call.",
          "token", ["token", "holders", "concentration"], "token-holder-concentration")
async def token_holder_concentration(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    res = await _rpc("getTokenLargestAccounts", [mint])
    if _is_error(res):
        return res
    value = (res or {}).get("value") or []
    supply_res = await _rpc("getTokenSupply", [mint])
    if _is_error(supply_res):
        return supply_res
    svalue = (supply_res or {}).get("value") or {}
    supply_raw = _fnum(svalue.get("amount"))
    amounts = [_fnum(a.get("amount")) or 0 for a in value]
    def share(n):
        if not supply_raw:
            return None
        return round(100.0 * sum(amounts[:n]) / supply_raw, 4)
    return {
        "mint": mint,
        "supply": svalue.get("uiAmount"),
        "decimals": svalue.get("decimals"),
        "accounts_sampled": len(amounts),
        "top_1_share_percent": share(1),
        "top_5_share_percent": share(5),
        "top_10_share_percent": share(10),
        "top_20_share_percent": share(20),
        "network": "solana",
    }


@endpoint("/tokens/{mint}/price", "$0.01",
          "Live USD price of one Solana token from Jupiter price v3, with 24h change and Jupiter-side liquidity. Use when a current price is needed for valuation, comparison, or display. $0.01 USDC per call.",
          "token", ["token", "price", "jupiter"], "token-price")
async def token_price(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    data = await _jupiter_prices([mint])
    if _is_error(data):
        return data
    entry = data.get(mint)
    if not entry:
        return {"error": "Jupiter has no price for this mint", "mint": mint}
    guard = _jupiter_guard_error(mint, entry)
    if guard:
        return guard
    return {
        "mint": mint,
        "price_usd": _round(_fnum(entry.get("usdPrice")), 10),
        "price_change_24h_percent": _round(_fnum(entry.get("priceChange24h")), 4),
        "liquidity_usd": _round(_fnum(entry.get("liquidity")), 2),
        "decimals": entry.get("decimals"),
        "source": "jupiter",
        "network": "solana",
    }


@endpoint("/tokens/{mint}/price/dexscreener", "$0.01",
          "USD price of one Solana token from its deepest Dexscreener pair (token as base asset). Use when a current price is needed for valuation, comparison, or display. $0.01 USDC per call.",
          "token", ["token", "price", "dexscreener"], "token-price-dexscreener")
async def token_price_dexscreener(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs):
        return pairs
    best = _best_pair(pairs)
    if not best:
        return {"error": "token is not the base asset of any Solana pair", "mint": mint}
    return {
        "mint": mint,
        "price_usd": best.get("priceUsd"),
        "price_native": best.get("priceNative"),
        "pair": best.get("pairAddress"),
        "dex": best.get("dexId"),
        "liquidity_usd": (best.get("liquidity") or {}).get("usd"),
        "source": "dexscreener",
        "network": "solana",
    }


@endpoint("/tokens/{mint}/pairs", "$0.01",
          "All Solana DEX pairs where the token is the BASE asset, deepest first (Dexscreener, quote-side pairs excluded). Use when identifying the two assets in a pool before analysing the pool itself. $0.01 USDC per call.",
          "token", ["token", "dex", "pairs"], "token-pairs")
async def token_pairs(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs):
        return pairs
    pairs = sorted(pairs, key=lambda p: -(_fnum((p.get("liquidity") or {}).get("usd")) or 0))
    return {"mint": mint, "pairs": [_trim_pair(p) for p in pairs[:20]],
            "count": len(pairs), "network": "solana"}


@endpoint("/tokens/{mint}/best-pair", "$0.01",
          "Deepest Solana DEX pair for one token (as base asset): price, liquidity, volume, market cap. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "token", ["token", "dex", "pairs"], "token-best-pair")
async def token_best_pair(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs):
        return pairs
    best = _best_pair(pairs)
    if not best:
        return {"error": "token is not the base asset of any Solana pair", "mint": mint}
    out = _trim_pair(best)
    out["mint"] = mint
    out["network"] = "solana"
    return out


@endpoint("/tokens/{mint}/liquidity", "$0.01",
          "Total liquidity across a token's Solana pairs (as base asset), pair count, and the deepest pair. Use when checking how much liquidity supports an asset or pair before relying on its quoted price. $0.01 USDC per call.",
          "token", ["token", "liquidity", "dex"], "token-liquidity")
async def token_liquidity(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs):
        return pairs
    total = sum(_fnum((p.get("liquidity") or {}).get("usd")) or 0 for p in pairs)
    best = _best_pair(pairs)
    return {
        "mint": mint,
        "total_liquidity_usd": _round(total, 2),
        "pair_count": len(pairs),
        "deepest_pair": _trim_pair(best) if best else None,
        "network": "solana",
    }


@endpoint("/tokens/{mint}/volume", "$0.01",
          "Trading volume of one Solana token: total 24h volume across its base-asset pairs plus the best pair's volume windows. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.",
          "token", ["token", "volume", "dex"], "token-volume")
async def token_volume(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs):
        return pairs
    total24 = sum(_fnum((p.get("volume") or {}).get("h24")) or 0 for p in pairs)
    best = _best_pair(pairs)
    return {
        "mint": mint,
        "total_volume_24h_usd": _round(total24, 2),
        "pair_count": len(pairs),
        "best_pair_volume": (best.get("volume") if best else None),
        "best_pair": best.get("pairAddress") if best else None,
        "network": "solana",
    }


@endpoint("/tokens/{mint}/volume/cross-dex", "$0.01",
          "24h volume of one Solana token broken down by DEX across its base-asset pairs. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.",
          "token", ["token", "volume", "dex"], "token-volume-cross-dex")
async def token_volume_cross_dex(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs):
        return pairs
    by_dex = {}
    for p in pairs:
        dex = p.get("dexId") or "unknown"
        by_dex[dex] = by_dex.get(dex, 0.0) + (_fnum((p.get("volume") or {}).get("h24")) or 0)
    rows = [{"dex": k, "volume_24h_usd": _round(v, 2)} for k, v in by_dex.items()]
    rows.sort(key=lambda r: -r["volume_24h_usd"])
    return {"mint": mint, "by_dex": rows,
            "total_volume_24h_usd": _round(sum(by_dex.values()), 2), "network": "solana"}


@endpoint("/tokens/{mint}/price-change", "$0.01",
          "Price changes (5m, 1h, 6h, 24h) of one Solana token on its deepest pair. Use when checking how a price moved across the stated time windows before describing its momentum. $0.01 USDC per call.",
          "token", ["token", "price", "change"], "token-price-change")
async def token_price_change(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs):
        return pairs
    best = _best_pair(pairs)
    if not best:
        return {"error": "token is not the base asset of any Solana pair", "mint": mint}
    return {
        "mint": mint,
        "price_usd": best.get("priceUsd"),
        "price_change": best.get("priceChange"),
        "pair": best.get("pairAddress"),
        "dex": best.get("dexId"),
        "network": "solana",
    }


@endpoint("/tokens/{mint}/txns", "$0.01",
          "Buy/sell transaction counts (5m, 1h, 6h, 24h) for one Solana token on its deepest pair. Use when gauging buying and selling activity around an asset or pool over the stated windows. $0.01 USDC per call.",
          "token", ["token", "transactions", "dex"], "token-txns")
async def token_txns(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs):
        return pairs
    best = _best_pair(pairs)
    if not best:
        return {"error": "token is not the base asset of any Solana pair", "mint": mint}
    return {
        "mint": mint,
        "txns": best.get("txns"),
        "pair": best.get("pairAddress"),
        "dex": best.get("dexId"),
        "network": "solana",
    }


@endpoint("/tokens/{mint}/fdv", "$0.01",
          "Fully diluted valuation and market cap of one Solana token from its deepest pair. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "token", ["token", "fdv", "market-cap"], "token-fdv")
async def token_fdv(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs):
        return pairs
    best = _best_pair(pairs)
    if not best:
        return {"error": "token is not the base asset of any Solana pair", "mint": mint}
    return {
        "mint": mint,
        "price_usd": best.get("priceUsd"),
        "market_cap": best.get("marketCap"),
        "fdv": best.get("fdv"),
        "pair": best.get("pairAddress"),
        "network": "solana",
    }


@endpoint("/tokens/{mint}/market", "$0.02",
          "Combined market snapshot for one Solana token: Jupiter price, on-chain supply, computed market cap, DEX liquidity, volume and FDV. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.02 USDC per call.",
          "token", ["token", "market", "snapshot"], "token-market")
async def token_market(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    prices = await _jupiter_prices([mint])
    if _is_error(prices):
        return prices
    entry = prices.get(mint) or {}
    price = _fnum(entry.get("usdPrice"))
    supply_res = await _rpc("getTokenSupply", [mint])
    supply_ui = None
    if not _is_error(supply_res):
        supply_ui = ((supply_res or {}).get("value") or {}).get("uiAmount")
    pairs = await _ds_base_pairs(mint)
    total_liq = total_vol = None
    best = None
    if not _is_error(pairs):
        total_liq = _round(sum(_fnum((p.get("liquidity") or {}).get("usd")) or 0 for p in pairs), 2)
        total_vol = _round(sum(_fnum((p.get("volume") or {}).get("h24")) or 0 for p in pairs), 2)
        best = _best_pair(pairs)
    return {
        "mint": mint,
        "price_usd": _round(price, 10),
        "price_change_24h_percent": _round(_fnum(entry.get("priceChange24h")), 4),
        "supply": supply_ui,
        "computed_market_cap_usd": _round(price * supply_ui, 2) if price and supply_ui else None,
        "dex_total_liquidity_usd": total_liq,
        "dex_total_volume_24h_usd": total_vol,
        "dex_fdv": best.get("fdv") if best else None,
        "dex_pair_count": len(pairs) if not _is_error(pairs) else None,
        "network": "solana",
    }


@endpoint("/tokens/{mint}/links", "$0.01",
          "Websites and social links for one Solana token from its deepest pair's Dexscreener profile. Use when finding a token’s published links before opening its project or trading pages. $0.01 USDC per call.",
          "token", ["token", "links", "socials"], "token-links")
async def token_links(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs):
        return pairs
    best = _best_pair(pairs)
    if not best:
        return {"error": "token is not the base asset of any Solana pair", "mint": mint}
    info = best.get("info") or {}
    return {
        "mint": mint,
        "websites": info.get("websites"),
        "socials": info.get("socials"),
        "image_url": info.get("imageUrl"),
        "pair": best.get("pairAddress"),
        "network": "solana",
    }


@endpoint("/tokens/{mint}/first-pair", "$0.01",
          "Earliest known DEX pair for one Solana token: when it first traded, on which DEX. Use when checking how long a token has been trading before assessing its track record. $0.01 USDC per call.",
          "token", ["token", "dex", "age"], "token-first-pair")
async def token_first_pair(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs):
        return pairs
    dated = [p for p in pairs if p.get("pairCreatedAt")]
    if not dated:
        return {"error": "no pair creation dates available", "mint": mint}
    first = min(dated, key=lambda p: p["pairCreatedAt"])
    return {
        "mint": mint,
        "first_pair_created_at_ms": first.get("pairCreatedAt"),
        "pair": first.get("pairAddress"),
        "dex": first.get("dexId"),
        "url": first.get("url"),
        "network": "solana",
    }


@endpoint("/tokens/{mint}/reserves", "$0.01",
          "Pool reserves of a token's deepest Solana pair: base and quote amounts held in the pool. Use when checking the reserves behind a pool or market before relying on its reported value. $0.01 USDC per call.",
          "token", ["token", "liquidity", "reserves"], "token-reserves")
async def token_reserves(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs):
        return pairs
    best = _best_pair(pairs)
    if not best:
        return {"error": "token is not the base asset of any Solana pair", "mint": mint}
    liq = best.get("liquidity") or {}
    return {
        "mint": mint,
        "pair": best.get("pairAddress"),
        "dex": best.get("dexId"),
        "liquidity_usd": liq.get("usd"),
        "base_reserve": liq.get("base"),
        "quote_reserve": liq.get("quote"),
        "base_token": (best.get("baseToken") or {}).get("symbol"),
        "quote_token": (best.get("quoteToken") or {}).get("symbol"),
        "network": "solana",
    }


@endpoint("/tokens/{mint}/pools", "$0.01",
          "GeckoTerminal pools for one Solana token, top 10 by reserve. Use when finding the pools that trade a Solana token before selecting one for price or liquidity analysis. $0.01 USDC per call.",
          "token", ["token", "pools", "geckoterminal"], "token-pools-gt")
async def token_pools_gt(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    data = await _gt(f"/networks/solana/tokens/{mint}/pools?page=1")
    if _is_error(data):
        return data
    pools = data.get("data") or []
    return {"mint": mint, "pools": [_gt_pool_trim(p) for p in pools[:10]],
            "count": len(pools), "network": "solana"}


@endpoint("/tokens/{mint}/info/geckoterminal", "$0.01",
          "GeckoTerminal token info for one Solana mint: name, symbol, decimals, supply, price, FDV, volume. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.",
          "token", ["token", "info", "geckoterminal"], "token-info-gt")
async def token_info_gt(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    data = await _gt(f"/tokens/{mint}")
    if _is_error(data):
        # GT also exposes a network-scoped token route.
        data = await _gt(f"/networks/solana/tokens/{mint}")
        if _is_error(data):
            return data
    a = ((data.get("data") or {}).get("attributes")) or {}
    return {
        "mint": mint,
        "name": a.get("name"),
        "symbol": a.get("symbol"),
        "decimals": a.get("decimals"),
        "price_usd": _fnum(a.get("price_usd")),
        "total_supply": a.get("total_supply"),
        "fdv_usd": _round(_fnum(a.get("fdv_usd")), 2),
        "market_cap_usd": _round(_fnum(a.get("market_cap_usd")), 2),
        "volume_24h_usd": _round(_fnum((a.get("volume_usd") or {}).get("h24")), 2),
        "gt_score": a.get("gt_score"),
        "network": "solana",
    }


@endpoint("/tokens/{mint}/info/jupiter", "$0.01",
          "Jupiter token metadata for one Solana mint: name, tags, holder count, organic score, liquidity, FDV. Use when checking how much liquidity supports an asset or pair before relying on its quoted price. $0.01 USDC per call.",
          "token", ["token", "info", "jupiter"], "token-info-jupiter")
async def token_info_jupiter(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    results = await _jupiter_search(mint)
    if _is_error(results):
        return results
    exact = next((t for t in results if t.get("id") == mint), None)
    if not exact:
        return {"error": "Jupiter has no metadata for this mint", "mint": mint}
    out = _jupiter_token_trim(exact)
    out["network"] = "solana"
    return out


@endpoint("/tokens/{mint}/coingecko", "$0.01",
          "CoinGecko market data for one Solana token by contract: price, market cap rank, volume, 24h range. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "token", ["token", "coingecko", "market"], "token-coingecko")
async def token_coingecko(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    data = await _get_json(f"{COINGECKO}/coins/solana/contract/{mint}",
                           params={"localization": "false", "tickers": "false",
                                   "community_data": "false", "developer_data": "false"},
                           ttl=60)
    if _is_error(data):
        return data
    md = data.get("market_data") or {}
    return {
        "mint": mint,
        "coingecko_id": data.get("id"),
        "name": data.get("name"),
        "symbol": (data.get("symbol") or "").upper(),
        "market_cap_rank": data.get("market_cap_rank"),
        "price_usd": (md.get("current_price") or {}).get("usd"),
        "market_cap_usd": (md.get("market_cap") or {}).get("usd"),
        "total_volume_usd": (md.get("total_volume") or {}).get("usd"),
        "high_24h_usd": (md.get("high_24h") or {}).get("usd"),
        "low_24h_usd": (md.get("low_24h") or {}).get("usd"),
        "price_change_24h_percent": md.get("price_change_percentage_24h"),
        "network": "solana",
    }


@endpoint("/tokens/{mint}/ath", "$0.01",
          "All-time high and low for one Solana token from CoinGecko (by contract address). Use when comparing a current price with an asset’s historical extremes. $0.01 USDC per call.",
          "token", ["token", "ath", "coingecko"], "token-ath")
async def token_ath(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    data = await _get_json(f"{COINGECKO}/coins/solana/contract/{mint}",
                           params={"localization": "false", "tickers": "false",
                                   "community_data": "false", "developer_data": "false"},
                           ttl=60)
    if _is_error(data):
        return data
    md = data.get("market_data") or {}
    return {
        "mint": mint,
        "name": data.get("name"),
        "ath_usd": (md.get("ath") or {}).get("usd"),
        "ath_date": (md.get("ath_date") or {}).get("usd"),
        "ath_change_percent": (md.get("ath_change_percentage") or {}).get("usd"),
        "atl_usd": (md.get("atl") or {}).get("usd"),
        "atl_date": (md.get("atl_date") or {}).get("usd"),
        "current_price_usd": (md.get("current_price") or {}).get("usd"),
        "network": "solana",
    }


@endpoint("/tokens/{mint}/sentiment", "$0.01",
          "CoinGecko community sentiment for one Solana token: watchlist count and up/down vote split. Use when checking reported market sentiment for a token alongside price and volume data. $0.01 USDC per call.",
          "token", ["token", "sentiment", "coingecko"], "token-sentiment")
async def token_sentiment(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    data = await _get_json(f"{COINGECKO}/coins/solana/contract/{mint}",
                           params={"localization": "false", "tickers": "false",
                                   "market_data": "false", "developer_data": "false"},
                           ttl=60)
    if _is_error(data):
        return data
    return {
        "mint": mint,
        "name": data.get("name"),
        "watchlist_portfolio_users": data.get("watchlist_portfolio_users"),
        "sentiment_votes_up_percent": data.get("sentiment_votes_up_percentage"),
        "sentiment_votes_down_percent": data.get("sentiment_votes_down_percentage"),
        "market_cap_rank": data.get("market_cap_rank"),
        "coingecko_score": data.get("coingecko_score"),
        "network": "solana",
    }


@endpoint("/tokens/{mint}/ohlcv/{timeframe}", "$0.01",
          "OHLCV candles for a Solana token's top GeckoTerminal pool (timeframe: day, hour or minute). Use when reviewing price candles over the stated window to assess trend and volatility rather than relying on a spot price. $0.01 USDC per call.",
          "token", ["token", "ohlcv", "geckoterminal"], "token-ohlcv")
async def token_ohlcv(mint: str, timeframe: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    if timeframe not in ("day", "hour", "minute"):
        return {"error": "timeframe must be day, hour or minute"}
    pools = await _gt(f"/networks/solana/tokens/{mint}/pools?page=1")
    if _is_error(pools):
        return pools
    data_list = pools.get("data") or []
    if not data_list:
        return {"error": "no GeckoTerminal pools for token", "mint": mint}
    pool_addr = (data_list[0].get("attributes") or {}).get("address")
    data = await _gt(f"/networks/solana/pools/{pool_addr}/ohlcv/{timeframe}?limit=48")
    if _is_error(data):
        return data
    candles = (((data.get("data") or {}).get("attributes") or {}).get("ohlcv_list")) or []
    return {
        "mint": mint,
        "pool": pool_addr,
        "timeframe": timeframe,
        "candles": [{"t": c[0], "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": c[5]}
                    for c in candles if isinstance(c, list) and len(c) == 6],
        "network": "solana",
    }


@endpoint("/tokens/{mint}/top-pool/trades", "$0.01",
          "Recent trades in a Solana token's top GeckoTerminal pool (latest 20). Use when gauging buying and selling activity around an asset or pool over the stated windows. $0.01 USDC per call.",
          "token", ["token", "trades", "geckoterminal"], "token-top-pool-trades")
async def token_top_pool_trades(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pools = await _gt(f"/networks/solana/tokens/{mint}/pools?page=1")
    if _is_error(pools):
        return pools
    data_list = pools.get("data") or []
    if not data_list:
        return {"error": "no GeckoTerminal pools for token", "mint": mint}
    pool_addr = (data_list[0].get("attributes") or {}).get("address")
    data = await _gt(f"/networks/solana/pools/{pool_addr}/trades")
    if _is_error(data):
        return data
    trades = []
    for t in (data.get("data") or [])[:20]:
        a = t.get("attributes") or {}
        trades.append({
            "kind": a.get("kind"),
            "block_number": a.get("block_number"),
            "tx_hash": a.get("tx_hash_from") or a.get("tx_hash"),
            "from": a.get("from_address"),
            "to": a.get("to_address"),
            "volume_usd": _round(_fnum(a.get("volume_in_usd")), 2),
            "price_from_usd": _fnum(a.get("price_from_in_currency_token")),
            "price_to_usd": _fnum(a.get("price_to_in_currency_token")),
            "timestamp": a.get("block_timestamp"),
        })
    return {"mint": mint, "pool": pool_addr, "trades": trades, "network": "solana"}


@endpoint("/tokens/prices/{mints}", "$0.01",
          "Batch USD prices for up to 30 Solana mints in one Jupiter call (comma-separated mint list). Use when pricing several tokens in one call for a portfolio or market comparison. $0.01 USDC per call.",
          "token", ["token", "price", "batch"], "token-prices-batch")
async def token_prices_batch(mints: str):
    mint_list = [m.strip() for m in mints.split(",") if m.strip()][:30]
    if not mint_list or not all(_is_sol_address(m) for m in mint_list):
        return {"error": "expected a comma-separated list of Solana mint addresses"}
    data = await _jupiter_prices(mint_list)
    if _is_error(data):
        return data
    out = {}
    for m in mint_list:
        entry = data.get(m) or {}
        row = {
            "price_usd": _round(_fnum(entry.get("usdPrice")), 10),
            "price_change_24h_percent": _round(_fnum(entry.get("priceChange24h")), 4),
        }
        rej = entry.get("stablecoin_sanity_rejected")
        if rej:
            row["price_sanity"] = "rejected_out_of_band"
            row["rejected_price_usd"] = rej["rejected_price_usd"]
            row["sanity_band_usd"] = rej["sanity_band_usd"]
        out[m] = row
    return {"prices": out, "count": len(out), "source": "jupiter", "network": "solana"}


@endpoint("/tokens/majors/prices", "$0.01",
          "USD prices and 24h changes for the Solana majors: SOL, USDC, USDT, JUP, JTO, PYTH, WIF, BONK, RAY (Jupiter). Use when a current price is needed for valuation, comparison, or display. $0.01 USDC per call.",
          "token", ["token", "price", "majors"], "token-majors-prices")
async def token_majors_prices():
    data = await _jupiter_prices(list(MAJOR_MINTS.values()))
    if _is_error(data):
        return data
    out = {}
    for symbol, mint in MAJOR_MINTS.items():
        entry = data.get(mint) or {}
        row = {
            "mint": mint,
            "price_usd": _round(_fnum(entry.get("usdPrice")), 8),
            "price_change_24h_percent": _round(_fnum(entry.get("priceChange24h")), 4),
            "liquidity_usd": _round(_fnum(entry.get("liquidity")), 2),
        }
        rej = entry.get("stablecoin_sanity_rejected")
        if rej:
            row["price_sanity"] = "rejected_out_of_band"
            row["rejected_price_usd"] = rej["rejected_price_usd"]
            row["sanity_band_usd"] = rej["sanity_band_usd"]
        out[symbol] = row
    return {"tokens": out, "source": "jupiter", "network": "solana"}


@endpoint("/tokens/search/{query}", "$0.01",
          "Search Solana DEX pairs by token name or symbol (Dexscreener, Solana only, top 10 by liquidity). Use when you have a name, symbol, or partial identifier and need to find matching tokens before a detailed lookup. $0.01 USDC per call.",
          "token", ["token", "search", "dex"], "token-search")
async def token_search(query: str):
    pairs = await _ds_search(query)
    if _is_error(pairs):
        return pairs
    pairs = sorted(pairs, key=lambda p: -(_fnum((p.get("liquidity") or {}).get("usd")) or 0))
    return {"query": query, "pairs": [_trim_pair(p) for p in pairs[:10]],
            "count": len(pairs), "network": "solana"}


@endpoint("/tokens/search/jupiter/{query}", "$0.01",
          "Search Jupiter's Solana token index by name, symbol or mint: metadata, tags, holder counts, scores. Use when you have a name, symbol, or partial identifier and need to find matching tokens before a detailed lookup. $0.01 USDC per call.",
          "token", ["token", "search", "jupiter"], "token-search-jupiter")
async def token_search_jupiter(query: str):
    results = await _jupiter_search(query)
    if _is_error(results):
        return results
    return {"query": query,
            "tokens": [_jupiter_token_trim(t) for t in results[:10]],
            "count": len(results), "network": "solana"}


@endpoint("/tokens/top/volume", "$0.01",
          "Solana tokens with the highest 24h volume right now, from GeckoTerminal's top pools. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.",
          "token", ["token", "volume", "top"], "token-top-volume")
async def token_top_volume():
    data = await _gt("/networks/solana/pools?page=1")
    if _is_error(data):
        return data
    pools = data.get("data") or []
    rows = []
    for p in pools:
        a = p.get("attributes") or {}
        rel = p.get("relationships") or {}
        rows.append({
            "token": ((rel.get("base_token") or {}).get("data") or {}).get("id"),
            "pool_name": a.get("name"),
            "volume_24h_usd": _round(_fnum((a.get("volume_usd") or {}).get("h24")), 2),
            "reserve_usd": _round(_fnum(a.get("reserve_in_usd")), 2),
            "price_usd": _fnum(a.get("base_token_price_usd")),
        })
    rows.sort(key=lambda r: -(r["volume_24h_usd"] or 0))
    return {"tokens": rows[:10], "network": "solana"}


# ===== WALLETS =====

async def _wallet_token_accounts(owner):
    """All SPL token accounts (both token programs) for an owner."""
    out = []
    for program in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
        entries = await _token_accounts_by_owner(owner, program=program)
        if _is_error(entries):
            return entries
        out.extend(_trim_token_account(e, program=program) for e in entries)
    return out


@endpoint("/wallets/{address}/balance", "$0.01",
          "SOL balance of one Solana wallet (lamports and SOL). Use when verifying the amount held by a wallet before preparing a balance-dependent report or workflow. $0.01 USDC per call.",
          "wallet", ["wallet", "balance", "sol"], "wallet-balance")
async def wallet_balance(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    res = await _rpc("getBalance", [address])
    if _is_error(res):
        return res
    lamports = (res or {}).get("value")
    return {"address": address, "lamports": lamports,
            "sol": _round(_sol(lamports), 9), "network": "solana"}


@endpoint("/wallets/{address}/balance/usd", "$0.01",
          "SOL balance of one wallet with its current USD value. Use when verifying the amount held by a wallet before preparing a balance-dependent report or workflow. $0.01 USDC per call.",
          "wallet", ["wallet", "balance", "usd"], "wallet-balance-usd")
async def wallet_balance_usd(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    res = await _rpc("getBalance", [address])
    if _is_error(res):
        return res
    lamports = (res or {}).get("value")
    sol = _sol(lamports)
    price = await _sol_price_usd()
    return {
        "address": address,
        "sol": _round(sol, 9),
        "sol_price_usd": _round(price, 4),
        "value_usd": _round(sol * price, 2) if sol is not None and price else None,
        "network": "solana",
    }


@endpoint("/wallets/{address}/account", "$0.01",
          "Raw account info for one Solana address: lamports, owner program, executable flag, data size. Use when inspecting the raw account state behind an address before choosing a more specific lookup. $0.01 USDC per call.",
          "wallet", ["wallet", "account", "info"], "wallet-account")
async def wallet_account(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    res = await _rpc("getAccountInfo", [address, {"encoding": "base64"}])
    if _is_error(res):
        return res
    value = (res or {}).get("value")
    if not value:
        return {"address": address, "exists": False, "network": "solana",
                "note": "account does not exist on-chain (never funded)"}
    data = value.get("data") or ["", ""]
    import base64 as _b64
    try:
        data_len = len(_b64.b64decode(data[0])) if data and data[0] else 0
    except Exception:
        data_len = None
    return {
        "address": address,
        "exists": True,
        "lamports": value.get("lamports"),
        "sol": _round(_sol(value.get("lamports")), 9),
        "owner_program": value.get("owner"),
        "executable": value.get("executable"),
        "rent_epoch": value.get("rentEpoch"),
        "data_bytes": data_len,
        "network": "solana",
    }


@endpoint("/wallets/{address}/tokens", "$0.01",
          "All SPL token accounts of one wallet (both token programs): mint, balance, decimals, state — sorted by balance. Use when inventorying the token balances held by a wallet before valuing or analysing them. $0.01 USDC per call.",
          "wallet", ["wallet", "tokens", "spl"], "wallet-tokens")
async def wallet_tokens(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    accounts = await _wallet_token_accounts(address)
    if _is_error(accounts):
        return accounts
    accounts.sort(key=lambda a: -(a.get("amount") or 0))
    return {"address": address, "token_accounts": accounts,
            "count": len(accounts), "network": "solana"}


@endpoint("/wallets/{address}/tokens/count", "$0.01",
          "Token account counts for one wallet: total accounts, non-zero balances, split by token program. Use when counting how many tracked tokens a wallet holds before a fuller portfolio lookup. $0.01 USDC per call.",
          "wallet", ["wallet", "tokens", "count"], "wallet-tokens-count")
async def wallet_tokens_count(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    accounts = await _wallet_token_accounts(address)
    if _is_error(accounts):
        return accounts
    return {
        "address": address,
        "total_token_accounts": len(accounts),
        "nonzero_balances": sum(1 for a in accounts if (a.get("amount") or 0) > 0),
        "token_program_accounts": sum(1 for a in accounts if a.get("program") == TOKEN_PROGRAM),
        "token_2022_accounts": sum(1 for a in accounts if a.get("program") == TOKEN_2022_PROGRAM),
        "network": "solana",
    }


@endpoint("/wallets/{address}/token/{mint}", "$0.01",
          "One wallet's balance of one SPL token, summed across all its token accounts for that mint. Use when verifying the amount held by a wallet before preparing a balance-dependent report or workflow. $0.01 USDC per call.",
          "wallet", ["wallet", "token", "balance"], "wallet-token-balance")
async def wallet_token_balance(address: str, mint: str):
    if not _is_sol_address(address):
        return _err_addr()
    if not _is_sol_address(mint):
        return _err_addr("mint")
    total_raw = 0
    decimals = None
    accounts = []
    for program in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
        entries = await _token_accounts_by_owner(address, mint=mint, program=program)
        if _is_error(entries):
            return entries
        for e in entries:
            t = _trim_token_account(e, program=program)
            accounts.append(t)
            try:
                total_raw += int(t.get("amount_raw") or 0)
            except (TypeError, ValueError):
                pass
            if decimals is None:
                decimals = t.get("decimals")
    balance = total_raw / (10 ** decimals) if decimals is not None else None
    return {
        "address": address,
        "mint": mint,
        "balance": balance,
        "balance_raw": str(total_raw),
        "decimals": decimals,
        "accounts": accounts,
        "network": "solana",
    }


@endpoint("/wallets/{address}/token/{mint}/accounts", "$0.01",
          "Every token account one wallet holds for one mint (usually one — more means fragmented holdings). Use when checking one token position inside a wallet before valuing or reporting it. $0.01 USDC per call.",
          "wallet", ["wallet", "token", "accounts"], "wallet-token-accounts")
async def wallet_token_accounts(address: str, mint: str):
    if not _is_sol_address(address):
        return _err_addr()
    if not _is_sol_address(mint):
        return _err_addr("mint")
    out = []
    for program in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
        entries = await _token_accounts_by_owner(address, mint=mint, program=program)
        if _is_error(entries):
            return entries
        out.extend(_trim_token_account(e, program=program) for e in entries)
    return {"address": address, "mint": mint, "accounts": out,
            "count": len(out), "network": "solana"}


@endpoint("/wallets/{address}/token/{mint}/usd", "$0.01",
          "One wallet's balance of one token with its USD value at the Jupiter price. Use when verifying the amount held by a wallet before preparing a balance-dependent report or workflow. $0.01 USDC per call.",
          "wallet", ["wallet", "token", "usd"], "wallet-token-usd")
async def wallet_token_usd(address: str, mint: str):
    base = await wallet_token_balance(address, mint)
    if _is_error(base):
        return base
    prices = await _jupiter_prices([mint])
    entry = prices.get(mint) if isinstance(prices, dict) else None
    price = _fnum(entry.get("usdPrice")) if isinstance(entry, dict) else None
    bal = base.get("balance")
    return {
        "address": address,
        "mint": mint,
        "balance": bal,
        "price_usd": _round(price, 10),
        "value_usd": _round(bal * price, 2) if bal is not None and price else None,
        "network": "solana",
    }


@endpoint("/wallets/{address}/portfolio", "$0.02",
          "Full wallet portfolio: SOL plus every SPL holding priced in USD via Jupiter, with total portfolio value. Use when building a current wallet or account profile before analysing its holdings or activity. $0.02 USDC per call.",
          "wallet", ["wallet", "portfolio", "usd"], "wallet-portfolio")
async def wallet_portfolio(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    bal_res = await _rpc("getBalance", [address])
    if _is_error(bal_res):
        return bal_res
    sol_lamports = (bal_res or {}).get("value")
    sol_amount = _sol(sol_lamports)
    accounts = await _wallet_token_accounts(address)
    if _is_error(accounts):
        return accounts
    nonzero = [a for a in accounts if (a.get("amount") or 0) > 0]
    mints = sorted({a["mint"] for a in nonzero if a.get("mint")})
    prices = {}
    for i in range(0, len(mints), 30):
        chunk = await _jupiter_prices(mints[i:i + 30])
        if isinstance(chunk, dict) and not _is_error(chunk):
            prices.update(chunk)
    sol_price = await _sol_price_usd()
    holdings = []
    total_tokens_usd = 0.0
    for a in nonzero:
        entry = prices.get(a["mint"]) or {}
        price = _fnum(entry.get("usdPrice"))
        value = a["amount"] * price if price is not None else None
        if value is not None:
            total_tokens_usd += value
        holdings.append({
            "mint": a["mint"],
            "amount": a["amount"],
            "decimals": a["decimals"],
            "price_usd": _round(price, 10),
            "value_usd": _round(value, 2),
            "program": a["program"],
        })
    holdings.sort(key=lambda h: -(h["value_usd"] or 0))
    sol_value = sol_amount * sol_price if sol_amount is not None and sol_price else None
    return {
        "address": address,
        "sol_balance": _round(sol_amount, 9),
        "sol_price_usd": _round(sol_price, 4),
        "sol_value_usd": _round(sol_value, 2),
        "holdings": holdings,
        "priced_holdings": sum(1 for h in holdings if h["value_usd"] is not None),
        "unpriced_holdings": sum(1 for h in holdings if h["value_usd"] is None),
        "tokens_value_usd": _round(total_tokens_usd, 2),
        "total_value_usd": _round((sol_value or 0) + total_tokens_usd, 2),
        "network": "solana",
    }


@endpoint("/wallets/{address}/nfts", "$0.01",
          "NFT-style holdings of one wallet: token accounts with 0 decimals and a balance of at least 1 (the on-chain NFT shape). Use when verifying how many NFTs from a collection a wallet holds. $0.01 USDC per call.",
          "wallet", ["wallet", "nfts", "spl"], "wallet-nfts")
async def wallet_nfts(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    accounts = await _wallet_token_accounts(address)
    if _is_error(accounts):
        return accounts
    nfts = [a for a in accounts if a.get("decimals") == 0 and (a.get("amount") or 0) >= 1]
    return {
        "address": address,
        "nfts": [{"mint": a["mint"], "amount": a["amount"], "account": a["account"],
                  "program": a["program"]} for a in nfts],
        "count": len(nfts),
        "note": "identified by token shape (0 decimals); metadata lives off-chain",
        "network": "solana",
    }


@endpoint("/wallets/{address}/signatures", "$0.01",
          "Latest 25 transaction signatures for one address: slot, time, status, memo. Use when tracing an account’s recent activity or locating a transaction involving it. $0.01 USDC per call.",
          "wallet", ["wallet", "signatures", "history"], "wallet-signatures")
async def wallet_signatures(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    sigs = await _rpc("getSignaturesForAddress", [address, {"limit": 25}])
    if _is_error(sigs):
        return sigs
    return {"address": address, "signatures": sigs, "count": len(sigs or []),
            "network": "solana"}


@endpoint("/wallets/{address}/signatures/{limit}", "$0.01",
          "Recent transaction signatures for one address with a custom limit (capped at 100). Use when tracing an account’s recent activity or locating a transaction involving it. $0.01 USDC per call.",
          "wallet", ["wallet", "signatures", "history"], "wallet-signatures-limit")
async def wallet_signatures_limit(address: str, limit: int):
    if not _is_sol_address(address):
        return _err_addr()
    limit = max(1, min(limit, 100))
    sigs = await _rpc("getSignaturesForAddress", [address, {"limit": limit}])
    if _is_error(sigs):
        return sigs
    return {"address": address, "signatures": sigs, "count": len(sigs or []),
            "network": "solana"}


@endpoint("/wallets/{address}/signatures/failed", "$0.01",
          "Failed transactions among an address's latest 100 signatures, with error summaries. Use when finding a wallet’s failed transactions before diagnosing why they did not execute. $0.01 USDC per call.",
          "wallet", ["wallet", "signatures", "failed"], "wallet-signatures-failed")
async def wallet_signatures_failed(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    sigs = await _rpc("getSignaturesForAddress", [address, {"limit": 100}])
    if _is_error(sigs):
        return sigs
    failed = [s for s in (sigs or []) if s.get("err")]
    return {
        "address": address,
        "sampled": len(sigs or []),
        "failed_count": len(failed),
        "failed": [{"signature": s.get("signature"), "slot": s.get("slot"),
                    "block_time": s.get("blockTime"), "err": s.get("err")} for s in failed[:25]],
        "network": "solana",
    }


@endpoint("/wallets/{address}/activity", "$0.01",
          "Activity profile of one address from its latest 100 signatures: success rate, first/last activity in window, busiest day. Use when tracing an account’s recent activity or locating a transaction involving it. $0.01 USDC per call.",
          "wallet", ["wallet", "activity", "analytics"], "wallet-activity")
async def wallet_activity(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    sigs = await _rpc("getSignaturesForAddress", [address, {"limit": 100}])
    if _is_error(sigs):
        return sigs
    sigs = sigs or []
    times = [s.get("blockTime") for s in sigs if s.get("blockTime")]
    per_day = {}
    for t in times:
        day = time.strftime("%Y-%m-%d", time.gmtime(t))
        per_day[day] = per_day.get(day, 0) + 1
    busiest = max(per_day.items(), key=lambda kv: kv[1]) if per_day else None
    failed = sum(1 for s in sigs if s.get("err"))
    return {
        "address": address,
        "sampled_transactions": len(sigs),
        "successful": len(sigs) - failed,
        "failed": failed,
        "success_rate_percent": round(100.0 * (len(sigs) - failed) / len(sigs), 2) if sigs else None,
        "first_in_window_unix": min(times) if times else None,
        "last_in_window_unix": max(times) if times else None,
        "busiest_day": {"date": busiest[0], "transactions": busiest[1]} if busiest else None,
        "network": "solana",
    }


async def _stake_accounts_for(owner):
    """Stake accounts where the address is staker or withdrawer."""
    found = {}
    for offset in (12, 44):  # authorized.staker, authorized.withdrawer
        res = await _rpc("getProgramAccounts", [
            STAKE_PROGRAM,
            {"encoding": "jsonParsed",
             "filters": [{"dataSize": 200},
                         {"memcmp": {"offset": offset, "bytes": owner}}]},
        ])
        if _is_error(res):
            return res
        for entry in res or []:
            found[entry.get("pubkey")] = entry
    rows = []
    for pubkey, entry in found.items():
        acct = entry.get("account") or {}
        parsed = ((acct.get("data") or {}).get("parsed") or {})
        info = parsed.get("info") or {}
        stake = (info.get("stake") or {})
        delegation = stake.get("delegation") or {}
        meta = info.get("meta") or {}
        rows.append({
            "stake_account": pubkey,
            "lamports": acct.get("lamports"),
            "sol": _round(_sol(acct.get("lamports")), 6),
            "state": parsed.get("type"),
            "staker": ((meta.get("authorized") or {}).get("staker")),
            "withdrawer": ((meta.get("authorized") or {}).get("withdrawer")),
            "delegated_stake_sol": _round(_sol(delegation.get("stake")), 6),
            "voter_pubkey": delegation.get("voterPubkey"),
            "activation_epoch": delegation.get("activationEpoch"),
            "deactivation_epoch": None if delegation.get("deactivationEpoch") == U64_MAX else delegation.get("deactivationEpoch"),
        })
    return rows


@endpoint("/wallets/{address}/stake-accounts", "$0.01",
          "Stake accounts controlled by one wallet (as staker or withdrawer): delegation, voter, epochs, balances. Use when reviewing an address’s staking positions or delegated stake before summarising them. $0.01 USDC per call.",
          "wallet", ["wallet", "stake", "validators"], "wallet-stake-accounts")
async def wallet_stake_accounts(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    rows = await _stake_accounts_for(address)
    if _is_error(rows):
        return rows
    return {"address": address, "stake_accounts": rows, "count": len(rows),
            "network": "solana"}


@endpoint("/wallets/{address}/stake/total", "$0.01",
          "Total SOL one wallet has delegated across all its stake accounts. Use when reviewing an address’s staking positions or delegated stake before summarising them. $0.01 USDC per call.",
          "wallet", ["wallet", "stake", "total"], "wallet-stake-total")
async def wallet_stake_total(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    rows = await _stake_accounts_for(address)
    if _is_error(rows):
        return rows
    total = sum(r.get("delegated_stake_sol") or 0 for r in rows)
    balance_total = sum(_sol(r.get("lamports")) or 0 for r in rows)
    return {
        "address": address,
        "stake_accounts": len(rows),
        "total_delegated_sol": _round(total, 6),
        "total_account_balance_sol": _round(balance_total, 6),
        "network": "solana",
    }


@endpoint("/wallets/{address}/validator", "$0.01",
          "Validator lookup for one address: matches it as a vote account or node identity in the live validator set. Use when checking whether a wallet is associated with a validator and which one it is. $0.01 USDC per call.",
          "wallet", ["wallet", "validator", "stake"], "wallet-validator")
async def wallet_validator(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    res = await _rpc("getVoteAccounts", [])
    if _is_error(res):
        return res
    for kind in ("current", "delinquent"):
        for v in (res or {}).get(kind) or []:
            if v.get("votePubkey") == address or v.get("nodePubkey") == address:
                return {
                    "address": address,
                    "is_validator": True,
                    "delinquent": kind == "delinquent",
                    "vote_pubkey": v.get("votePubkey"),
                    "node_pubkey": v.get("nodePubkey"),
                    "stake_sol": _round(_sol(v.get("activatedStake")), 4),
                    "commission": v.get("commission"),
                    "last_vote": v.get("lastVote"),
                    "root_slot": v.get("rootSlot"),
                    "network": "solana",
                }
    return {"address": address, "is_validator": False, "network": "solana"}


@endpoint("/wallets/{address}/inflation-rewards", "$0.01",
          "Inflation reward earned by one address in the most recent completed epoch (null reward means none). Use when reviewing rewards earned by a stake account before summarising its staking history. $0.01 USDC per call.",
          "wallet", ["wallet", "rewards", "inflation"], "wallet-inflation-rewards")
async def wallet_inflation_rewards(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    info = await _rpc("getEpochInfo", [])
    if _is_error(info):
        return info
    epoch = (info.get("epoch") or 1) - 1
    res = await _rpc("getInflationReward", [[address], {"epoch": epoch}])
    if _is_error(res):
        return res
    reward = res[0] if isinstance(res, list) and res else None
    if not reward:
        return {"address": address, "epoch": epoch, "reward_lamports": 0,
                "reward_sol": 0, "note": "no inflation reward for this epoch",
                "network": "solana"}
    return {
        "address": address,
        "epoch": reward.get("epoch", epoch),
        "reward_lamports": reward.get("amount"),
        "reward_sol": _round(_sol(reward.get("amount")), 9),
        "post_balance_lamports": reward.get("postBalance"),
        "commission": reward.get("commission"),
        "network": "solana",
    }


@endpoint("/wallets/{address}/largest-token", "$0.01",
          "A wallet's largest token holding by USD value (Jupiter-priced), with its share of the portfolio. Use when building a current account or address profile before analysing its holdings, state, or activity. $0.01 USDC per call.",
          "wallet", ["wallet", "token", "largest"], "wallet-largest-token")
async def wallet_largest_token(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    accounts = await _wallet_token_accounts(address)
    if _is_error(accounts):
        return accounts
    nonzero = [a for a in accounts if (a.get("amount") or 0) > 0]
    if not nonzero:
        return {"address": address, "largest_token": None,
                "note": "wallet holds no SPL tokens", "network": "solana"}
    mints = sorted({a["mint"] for a in nonzero if a.get("mint")})
    prices = {}
    for i in range(0, len(mints), 30):
        chunk = await _jupiter_prices(mints[i:i + 30])
        if isinstance(chunk, dict) and not _is_error(chunk):
            prices.update(chunk)
    best = None
    total = 0.0
    for a in nonzero:
        entry = prices.get(a["mint"]) or {}
        price = _fnum(entry.get("usdPrice"))
        if price is None:
            continue
        value = a["amount"] * price
        total += value
        if best is None or value > best["value_usd"]:
            best = {"mint": a["mint"], "amount": a["amount"],
                    "price_usd": _round(price, 10), "value_usd": _round(value, 2)}
    if best is None:
        return {"address": address, "largest_token": None,
                "note": "no holding has a Jupiter price", "network": "solana"}
    best["portfolio_share_percent"] = round(100.0 * best["value_usd"] / total, 2) if total else None
    return {"address": address, "largest_token": best,
            "priced_portfolio_usd": _round(total, 2), "network": "solana"}


@endpoint("/wallets/{address}/token-rent", "$0.01",
          "SOL locked as rent inside a wallet's token accounts (sum of token-account lamports). Use when building a current account or address profile before analysing its holdings, state, or activity. $0.01 USDC per call.",
          "wallet", ["wallet", "rent", "tokens"], "wallet-token-rent")
async def wallet_token_rent(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    accounts = await _wallet_token_accounts(address)
    if _is_error(accounts):
        return accounts
    total = sum(a.get("lamports") or 0 for a in accounts)
    return {
        "address": address,
        "token_accounts": len(accounts),
        "rent_lamports": total,
        "rent_sol": _round(_sol(total), 9),
        "network": "solana",
    }


@endpoint("/wallets/{address}/associated-token-account/{mint}", "$0.01",
          "The associated token account (ATA) address for a wallet + mint: derived PDA, whether it exists, and its balance. Use when locating the associated token account for a wallet and mint before checking its balance. $0.01 USDC per call.",
          "wallet", ["wallet", "ata", "token"], "wallet-ata")
async def wallet_ata(address: str, mint: str):
    if not _is_sol_address(address):
        return _err_addr()
    if not _is_sol_address(mint):
        return _err_addr("mint")
    from solders.pubkey import Pubkey
    owner = Pubkey.from_string(address)
    mint_pk = Pubkey.from_string(mint)
    ata = None
    program_used = None
    for program in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
        candidate, _bump = Pubkey.find_program_address(
            [bytes(owner), bytes(Pubkey.from_string(program)), bytes(mint_pk)],
            Pubkey.from_string(ATA_PROGRAM),
        )
        res = await _rpc("getAccountInfo", [str(candidate), {"encoding": "jsonParsed"}])
        if _is_error(res):
            return res
        if (res or {}).get("value"):
            ata = str(candidate)
            program_used = program
            parsed = (((res["value"].get("data") or {}).get("parsed") or {}).get("info") or {})
            amt = parsed.get("tokenAmount") or {}
            return {
                "address": address, "mint": mint, "ata": ata,
                "token_program": program_used, "exists": True,
                "balance": amt.get("uiAmount"), "balance_raw": amt.get("amount"),
                "decimals": amt.get("decimals"), "network": "solana",
            }
        if ata is None:
            ata = str(candidate)
            program_used = program
    return {"address": address, "mint": mint, "ata": ata,
            "token_program": program_used, "exists": False,
            "note": "derived for the legacy token program; account not created yet",
            "network": "solana"}


@endpoint("/wallets/{address}/summary", "$0.01",
          "One-call wallet summary: SOL balance, token and NFT counts, delegated stake, last activity, validator flag. Use when building a current wallet or account profile before analysing its holdings or activity. $0.01 USDC per call.",
          "wallet", ["wallet", "summary", "profile"], "wallet-summary")
async def wallet_summary(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    bal_res = await _rpc("getBalance", [address])
    if _is_error(bal_res):
        return bal_res
    accounts = await _wallet_token_accounts(address)
    if _is_error(accounts):
        return accounts
    sigs = await _rpc("getSignaturesForAddress", [address, {"limit": 1}])
    last_activity = None
    if not _is_error(sigs) and sigs:
        last_activity = sigs[0].get("blockTime")
    return {
        "address": address,
        "sol_balance": _round(_sol((bal_res or {}).get("value")), 9),
        "token_accounts": len(accounts),
        "nonzero_tokens": sum(1 for a in accounts if (a.get("amount") or 0) > 0),
        "nft_shaped_holdings": sum(1 for a in accounts if a.get("decimals") == 0 and (a.get("amount") or 0) >= 1),
        "last_activity_unix": last_activity,
        "network": "solana",
    }


# ===== TRANSACTIONS =====

@endpoint("/transactions/{signature}", "$0.01",
          "One Solana transaction: slot, time, fee, status, compute units, programs involved and SOL balance changes. Use when tracing what a known transaction did after its hash or signature is available. $0.01 USDC per call.",
          "transaction", ["transaction", "detail"], "transaction-detail")
async def transaction_detail(signature: str):
    tx = await _rpc("getTransaction", [signature, {"encoding": "jsonParsed",
                                                    "maxSupportedTransactionVersion": 0}])
    if _is_error(tx):
        return tx
    if not tx:
        return {"error": "transaction not found", "signature": signature}
    meta = tx.get("meta") or {}
    message = ((tx.get("transaction") or {}).get("message")) or {}
    account_keys = [k.get("pubkey") if isinstance(k, dict) else k
                    for k in message.get("accountKeys") or []]
    pre = meta.get("preBalances") or []
    post = meta.get("postBalances") or []
    changes = []
    for i, key in enumerate(account_keys):
        if i < len(pre) and i < len(post) and pre[i] != post[i]:
            changes.append({"account": key, "change_sol": _round(_sol(post[i] - pre[i]), 9)})
    programs = []
    for ix in message.get("instructions") or []:
        pid = ix.get("programId") if isinstance(ix, dict) else None
        if pid and pid not in programs:
            programs.append(pid)
    return {
        "signature": signature,
        "slot": tx.get("slot"),
        "block_time": tx.get("blockTime"),
        "version": tx.get("version"),
        "fee_lamports": meta.get("fee"),
        "fee_sol": _round(_sol(meta.get("fee")), 9),
        "status": "failed" if meta.get("err") else "success",
        "err": meta.get("err"),
        "compute_units_consumed": meta.get("computeUnitsConsumed"),
        "programs": programs,
        "account_count": len(account_keys),
        "balance_changes": changes[:20],
        "log_messages": len(meta.get("logMessages") or []),
        "network": "solana",
    }


@endpoint("/transactions/{signature}/status", "$0.01",
          "Confirmation status of one Solana transaction: finalized/confirmed status, slot, error. Use when verifying whether a known transaction has confirmed or finalised. $0.01 USDC per call.",
          "transaction", ["transaction", "status"], "transaction-status")
async def transaction_status(signature: str):
    res = await _rpc("getSignatureStatuses", [[signature], {"searchTransactionHistory": True}])
    if _is_error(res):
        return res
    value = (res or {}).get("value") or []
    status = value[0] if value else None
    if not status:
        return {"signature": signature, "found": False, "network": "solana"}
    return {
        "signature": signature,
        "found": True,
        "slot": status.get("slot"),
        "confirmation_status": status.get("confirmationStatus"),
        "confirmations": status.get("confirmations"),
        "err": status.get("err"),
        "network": "solana",
    }


@endpoint("/transactions/{signature}/balances", "$0.01",
          "Pre/post balances for one transaction: SOL changes per account and SPL token balance changes. Use when verifying the amount held by a wallet before preparing a balance-dependent report or workflow. $0.01 USDC per call.",
          "transaction", ["transaction", "balances"], "transaction-balances")
async def transaction_balances(signature: str):
    tx = await _rpc("getTransaction", [signature, {"encoding": "jsonParsed",
                                                    "maxSupportedTransactionVersion": 0}])
    if _is_error(tx):
        return tx
    if not tx:
        return {"error": "transaction not found", "signature": signature}
    meta = tx.get("meta") or {}
    message = ((tx.get("transaction") or {}).get("message")) or {}
    account_keys = [k.get("pubkey") if isinstance(k, dict) else k
                    for k in message.get("accountKeys") or []]
    pre = meta.get("preBalances") or []
    post = meta.get("postBalances") or []
    sol_changes = []
    for i, key in enumerate(account_keys):
        if i < len(pre) and i < len(post):
            sol_changes.append({"account": key,
                                "pre_sol": _round(_sol(pre[i]), 9),
                                "post_sol": _round(_sol(post[i]), 9),
                                "change_sol": _round(_sol(post[i] - pre[i]), 9)})
    def token_rows(rows):
        out = []
        for r in rows or []:
            amt = r.get("uiTokenAmount") or {}
            out.append({"account_index": r.get("accountIndex"),
                        "mint": r.get("mint"), "owner": r.get("owner"),
                        "amount": amt.get("uiAmount"), "decimals": amt.get("decimals")})
        return out
    return {
        "signature": signature,
        "sol_balances": sol_changes,
        "pre_token_balances": token_rows(meta.get("preTokenBalances")),
        "post_token_balances": token_rows(meta.get("postTokenBalances")),
        "network": "solana",
    }


@endpoint("/transactions/{signature}/fee", "$0.01",
          "Fee breakdown of one Solana transaction: fee in lamports/SOL/USD, compute units consumed and cost units. Use when reconciling the actual network or transaction cost after a transaction has executed. $0.01 USDC per call.",
          "transaction", ["transaction", "fee"], "transaction-fee")
async def transaction_fee(signature: str):
    tx = await _rpc("getTransaction", [signature, {"encoding": "json",
                                                    "maxSupportedTransactionVersion": 0}])
    if _is_error(tx):
        return tx
    if not tx:
        return {"error": "transaction not found", "signature": signature}
    meta = tx.get("meta") or {}
    fee = meta.get("fee")
    price = await _sol_price_usd()
    return {
        "signature": signature,
        "fee_lamports": fee,
        "fee_sol": _round(_sol(fee), 9),
        "fee_usd": _round(_sol(fee) * price, 6) if fee is not None and price else None,
        "compute_units_consumed": meta.get("computeUnitsConsumed"),
        "cost_units": meta.get("costUnits"),
        "network": "solana",
    }


@endpoint("/transactions/{signature}/programs", "$0.01",
          "Programs invoked by one Solana transaction: program ids, instruction counts and log size. Use when identifying which programs a transaction invoked during debugging or analysis. $0.01 USDC per call.",
          "transaction", ["transaction", "programs"], "transaction-programs")
async def transaction_programs(signature: str):
    tx = await _rpc("getTransaction", [signature, {"encoding": "jsonParsed",
                                                    "maxSupportedTransactionVersion": 0}])
    if _is_error(tx):
        return tx
    if not tx:
        return {"error": "transaction not found", "signature": signature}
    meta = tx.get("meta") or {}
    message = ((tx.get("transaction") or {}).get("message")) or {}
    counts = {}
    for ix in message.get("instructions") or []:
        if isinstance(ix, dict):
            pid = ix.get("programId")
            if pid:
                counts[pid] = counts.get(pid, 0) + 1
    inner = meta.get("innerInstructions") or []
    inner_count = sum(len(g.get("instructions") or []) for g in inner)
    return {
        "signature": signature,
        "programs": [{"program": k, "instructions": v} for k, v in
                     sorted(counts.items(), key=lambda kv: -kv[1])],
        "top_level_instructions": sum(counts.values()),
        "inner_instructions": inner_count,
        "log_messages": len(meta.get("logMessages") or []),
        "network": "solana",
    }


@endpoint("/transactions/block/{slot}", "$0.01",
          "All transaction signatures in one Solana block (first 100 plus total count). Use when tracing what a known transaction did after its hash or signature is available. $0.01 USDC per call.",
          "transaction", ["transaction", "block"], "transactions-block")
async def transactions_block(slot: int):
    block = await _rpc("getBlock", [slot, {"encoding": "json",
                                           "transactionDetails": "signatures",
                                           "rewards": False,
                                           "maxSupportedTransactionVersion": 0}])
    if _is_error(block):
        return block
    if not block:
        return {"error": "block not available (pruned or skipped slot)", "slot": slot}
    sigs = block.get("signatures") or []
    return {"slot": slot, "count": len(sigs), "signatures": sigs[:100],
            "network": "solana"}


# ===== DEX (Dexscreener pairs + GeckoTerminal pools) =====

@endpoint("/dex/pair/{pair_address}", "$0.01",
          "One Solana DEX pair by address (Dexscreener): tokens, price, liquidity, volume, market cap. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "dex", ["dex", "pair", "dexscreener"], "dex-pair")
async def dex_pair(pair_address: str):
    if not _is_sol_address(pair_address):
        return _err_addr("pair address")
    data = await _get_json(f"{DEXSCREENER}/latest/dex/pairs/solana/{pair_address}")
    if _is_error(data):
        return data
    pairs = data.get("pairs") if isinstance(data, dict) else None
    if not pairs:
        return {"error": "pair not found on Solana", "pair": pair_address}
    out = _trim_pair(pairs[0])
    out["network"] = "solana"
    return out


@endpoint("/dex/pair/{pair_address}/info", "$0.01",
          "Profile info of one Solana pair: websites, socials and image from Dexscreener. Use when checking a Solana pair’s public profile — websites, socials, and image — before presenting it. $0.01 USDC per call.",
          "dex", ["dex", "pair", "info"], "dex-pair-info")
async def dex_pair_info(pair_address: str):
    if not _is_sol_address(pair_address):
        return _err_addr("pair address")
    data = await _get_json(f"{DEXSCREENER}/latest/dex/pairs/solana/{pair_address}")
    if _is_error(data):
        return data
    pairs = data.get("pairs") if isinstance(data, dict) else None
    if not pairs:
        return {"error": "pair not found on Solana", "pair": pair_address}
    p = pairs[0]
    info = p.get("info") or {}
    return {
        "pair": pair_address,
        "base_token": (p.get("baseToken") or {}).get("symbol"),
        "websites": info.get("websites"),
        "socials": info.get("socials"),
        "image_url": info.get("imageUrl"),
        "header": info.get("header"),
        "network": "solana",
    }


@endpoint("/dex/pair/{pair_address}/age", "$0.01",
          "Age of one Solana DEX pair: creation timestamp and seconds since it opened. Use when checking how long a Solana DEX pair has existed before treating its history as established. $0.01 USDC per call.",
          "dex", ["dex", "pair", "age"], "dex-pair-age")
async def dex_pair_age(pair_address: str):
    if not _is_sol_address(pair_address):
        return _err_addr("pair address")
    data = await _get_json(f"{DEXSCREENER}/latest/dex/pairs/solana/{pair_address}")
    if _is_error(data):
        return data
    pairs = data.get("pairs") if isinstance(data, dict) else None
    if not pairs:
        return {"error": "pair not found on Solana", "pair": pair_address}
    created = pairs[0].get("pairCreatedAt")
    age = None
    if created:
        age = int(time.time()) - int(created / 1000)
    return {"pair": pair_address, "created_at_ms": created,
            "age_seconds": age, "network": "solana"}


@endpoint("/dex/trending", "$0.01",
          "Trending Solana pools on GeckoTerminal right now (top 10). Use when screening currently promoted or active DEX listings before a detailed review. $0.01 USDC per call.",
          "dex", ["dex", "trending", "geckoterminal"], "dex-trending")
async def dex_trending():
    data = await _gt("/networks/solana/trending_pools?page=1")
    if _is_error(data):
        return data
    pools = data.get("data") or []
    return {"pools": [_gt_pool_trim(p) for p in pools[:10]],
            "count": len(pools), "network": "solana"}


@endpoint("/dex/new-pools", "$0.01",
          "Newest Solana pools on GeckoTerminal (top 10 by creation). Use when screening new DEX pools or pairs before selecting one for a detailed review. $0.01 USDC per call.",
          "dex", ["dex", "new", "pools"], "dex-new-pools")
async def dex_new_pools():
    data = await _gt("/networks/solana/new_pools?page=1")
    if _is_error(data):
        return data
    pools = data.get("data") or []
    return {"pools": [_gt_pool_trim(p) for p in pools[:10]],
            "count": len(pools), "network": "solana"}


@endpoint("/dex/pools/top", "$0.01",
          "Top Solana pools on GeckoTerminal (top 10 by their ranking: reserves and activity). Use when screening pools by reported activity before selecting one for a detailed review. $0.01 USDC per call.",
          "dex", ["dex", "pools", "top"], "dex-pools-top")
async def dex_pools_top():
    data = await _gt("/networks/solana/pools?page=1")
    if _is_error(data):
        return data
    pools = data.get("data") or []
    return {"pools": [_gt_pool_trim(p) for p in pools[:10]],
            "count": len(pools), "network": "solana"}


@endpoint("/dex/pools/{pool_address}", "$0.01",
          "One Solana pool on GeckoTerminal: prices, reserves, volume and transaction windows. Use when inspecting one Solana pool’s detail before relying on its price, liquidity, or volume figures. $0.01 USDC per call.",
          "dex", ["dex", "pool", "geckoterminal"], "dex-pool")
async def dex_pool(pool_address: str):
    if not _is_sol_address(pool_address):
        return _err_addr("pool address")
    data = await _gt(f"/networks/solana/pools/{pool_address}")
    if _is_error(data):
        return data
    pool = data.get("data")
    if not pool:
        return {"error": "pool not found", "pool": pool_address}
    out = _gt_pool_trim(pool)
    out["network"] = "solana"
    return out


@endpoint("/dex/pools/{pool_address}/trades", "$0.01",
          "Recent trades in one Solana pool (GeckoTerminal, latest 20): kind, size in USD, price, maker. Use when gauging buying and selling activity around an asset or pool over the stated windows. $0.01 USDC per call.",
          "dex", ["dex", "pool", "trades"], "dex-pool-trades")
async def dex_pool_trades(pool_address: str):
    if not _is_sol_address(pool_address):
        return _err_addr("pool address")
    data = await _gt(f"/networks/solana/pools/{pool_address}/trades", ttl=10)
    if _is_error(data):
        return data
    trades = []
    for t in (data.get("data") or [])[:20]:
        a = t.get("attributes") or {}
        trades.append({
            "kind": a.get("kind"),
            "block_number": a.get("block_number"),
            "timestamp": a.get("block_timestamp"),
            "from": a.get("from_address"),
            "volume_usd": _round(_fnum(a.get("volume_in_usd")), 2),
            "price_from_usd": _fnum(a.get("price_from_in_currency_token")),
            "price_to_usd": _fnum(a.get("price_to_in_currency_token")),
        })
    return {"pool": pool_address, "trades": trades, "network": "solana"}


@endpoint("/dex/pools/{pool_address}/ohlcv/{timeframe}", "$0.01",
          "OHLCV candles for one Solana pool (GeckoTerminal; timeframe: day, hour or minute; latest 48). Use when reviewing price candles over the stated window to assess trend and volatility rather than relying on a spot price. $0.01 USDC per call.",
          "dex", ["dex", "pool", "ohlcv"], "dex-pool-ohlcv")
async def dex_pool_ohlcv(pool_address: str, timeframe: str):
    if not _is_sol_address(pool_address):
        return _err_addr("pool address")
    if timeframe not in ("day", "hour", "minute"):
        return {"error": "timeframe must be day, hour or minute"}
    data = await _gt(f"/networks/solana/pools/{pool_address}/ohlcv/{timeframe}?limit=48")
    if _is_error(data):
        return data
    candles = (((data.get("data") or {}).get("attributes") or {}).get("ohlcv_list")) or []
    return {
        "pool": pool_address,
        "timeframe": timeframe,
        "candles": [{"t": c[0], "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": c[5]}
                    for c in candles if isinstance(c, list) and len(c) == 6],
        "network": "solana",
    }


@endpoint("/dex/pools/{pool_address}/tokens", "$0.01",
          "The two tokens of one Solana pool with their GeckoTerminal token data (price, FDV, supply). Use when identifying the two assets in a pool before analysing the pool itself. $0.01 USDC per call.",
          "dex", ["dex", "pool", "tokens"], "dex-pool-tokens")
async def dex_pool_tokens(pool_address: str):
    if not _is_sol_address(pool_address):
        return _err_addr("pool address")
    data = await _gt(f"/networks/solana/pools/{pool_address}")
    if _is_error(data):
        return data
    pool = data.get("data")
    if not pool:
        return {"error": "pool not found", "pool": pool_address}
    rel = pool.get("relationships") or {}
    out = {"pool": pool_address, "network": "solana"}
    for side in ("base_token", "quote_token"):
        token_id = ((rel.get(side) or {}).get("data") or {}).get("id") or ""
        mint = token_id.replace("solana_", "")
        if not mint:
            out[side] = None
            continue
        tdata = await _gt(f"/networks/solana/tokens/{mint}")
        if _is_error(tdata):
            out[side] = {"mint": mint}
            continue
        a = ((tdata.get("data") or {}).get("attributes")) or {}
        out[side] = {
            "mint": mint, "name": a.get("name"), "symbol": a.get("symbol"),
            "decimals": a.get("decimals"), "price_usd": _fnum(a.get("price_usd")),
            "fdv_usd": _round(_fnum(a.get("fdv_usd")), 2),
            "total_supply": a.get("total_supply"),
        }
    return out


@endpoint("/dex/{dex_id}/pools", "$0.01",
          "Top pools of one Solana DEX on GeckoTerminal (dex id e.g. raydium, orca, meteora, pump-fun). Use when screening the top pools on one Solana DEX before selecting one for a detailed review. $0.01 USDC per call.",
          "dex", ["dex", "pools", "geckoterminal"], "dex-pools-by-dex")
async def dex_pools_by_dex(dex_id: str):
    data = await _gt(f"/networks/solana/dexes/{dex_id}/pools?page=1")
    if _is_error(data):
        return data
    pools = data.get("data") or []
    return {"dex": dex_id, "pools": [_gt_pool_trim(p) for p in pools[:10]],
            "count": len(pools), "network": "solana"}


@endpoint("/dex/{dex_id}/new-pools", "$0.01",
          "Newest pools of one Solana DEX on GeckoTerminal. Use when screening new DEX pools or pairs before selecting one for a detailed review. $0.01 USDC per call.",
          "dex", ["dex", "new", "pools"], "dex-new-pools-by-dex")
async def dex_new_pools_by_dex(dex_id: str):
    # GeckoTerminal has no per-dex new_pools route (it 404s) and its
    # per-dex pools route only sorts by 24h volume/tx count — so take
    # the global new-pools feed (creation-ordered) and filter by dex.
    matched = []
    scanned = 0
    for page in (1, 2, 3):
        data = await _gt(f"/networks/solana/new_pools?page={page}", ttl=20)
        if _is_error(data):
            if page == 1:
                return data
            break
        pools = data.get("data") or []
        scanned += len(pools)
        for p in pools:
            t = _gt_pool_trim(p)
            if t.get("dex") == dex_id:
                matched.append(t)
        if len(matched) >= 10:
            break
    return {"dex": dex_id, "pools": matched[:10], "count": len(matched),
            "scanned_newest_pools": scanned, "network": "solana"}


@endpoint("/dex/list", "$0.01",
          "All DEXes trading on Solana according to GeckoTerminal. Use when discovering which DEX venues are covered before selecting one for a detailed review. $0.01 USDC per call.",
          "dex", ["dex", "list", "geckoterminal"], "dex-list")
async def dex_list():
    data = await _gt("/networks/solana/dexes?page=1", ttl=300)
    if _is_error(data):
        return data
    dexes = [{"id": d.get("id"), "name": (d.get("attributes") or {}).get("name")}
             for d in (data.get("data") or [])]
    return {"dexes": dexes, "count": len(dexes), "network": "solana"}


@endpoint("/dex/search/{query}", "$0.01",
          "Search Solana DEX pairs by name or symbol (Dexscreener, Solana only, top 10). Use when you have a name, symbol, or partial identifier and need to find matching DEX pairs before a detailed lookup. $0.01 USDC per call.",
          "dex", ["dex", "search", "dexscreener"], "dex-search")
async def dex_search(query: str):
    pairs = await _ds_search(query)
    if _is_error(pairs):
        return pairs
    pairs = sorted(pairs, key=lambda p: -(_fnum((p.get("liquidity") or {}).get("usd")) or 0))
    return {"query": query, "pairs": [_trim_pair(p) for p in pairs[:10]],
            "count": len(pairs), "network": "solana"}


@endpoint("/dex/boosts/top", "$0.01",
          "Top boosted tokens on Dexscreener right now, Solana only. Use when screening promoted tokens or pairs before selecting one for a detailed review. $0.01 USDC per call.",
          "dex", ["dex", "boosts", "trending"], "dex-boosts-top")
async def dex_boosts_top():
    items = await _ds_boosts("top")
    if _is_error(items):
        return items
    return {"boosts": [_trim_boost(b) for b in items[:15]],
            "count": len(items), "network": "solana"}


@endpoint("/dex/boosts/latest", "$0.01",
          "Most recently boosted tokens on Dexscreener, Solana only. Use when screening promoted tokens or pairs before selecting one for a detailed review. $0.01 USDC per call.",
          "dex", ["dex", "boosts", "latest"], "dex-boosts-latest")
async def dex_boosts_latest():
    items = await _ds_boosts("latest")
    if _is_error(items):
        return items
    return {"boosts": [_trim_boost(b) for b in items[:15]],
            "count": len(items), "network": "solana"}


@endpoint("/dex/profiles/latest", "$0.01",
          "Newest token profiles created on Dexscreener, Solana only. Use when discovering newly listed token profiles before selecting one for a detailed review. $0.01 USDC per call.",
          "dex", ["dex", "profiles", "new"], "dex-profiles-latest")
async def dex_profiles_latest():
    data = await _get_json(f"{DEXSCREENER}/token-profiles/latest/v1", ttl=30)
    if _is_error(data):
        return data
    items = data if isinstance(data, list) else []
    sol_items = [i for i in items if i.get("chainId") == "solana"]
    return {
        "profiles": [{
            "token": i.get("tokenAddress"),
            "url": i.get("url"),
            "description": (i.get("description") or "")[:200] or None,
            "links": i.get("links"),
        } for i in sol_items[:15]],
        "count": len(sol_items),
        "network": "solana",
    }


@endpoint("/dex/volume/top-pools", "$0.01",
          "Aggregate 24h volume and reserves across GeckoTerminal's top Solana pools. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.",
          "dex", ["dex", "volume", "aggregate"], "dex-volume-top-pools")
async def dex_volume_top_pools():
    data = await _gt("/networks/solana/pools?page=1")
    if _is_error(data):
        return data
    pools = data.get("data") or []
    vol = sum(_fnum((p.get("attributes") or {}).get("volume_usd", {}).get("h24")) or 0
              for p in pools)
    reserve = sum(_fnum((p.get("attributes") or {}).get("reserve_in_usd")) or 0
                  for p in pools)
    return {
        "pools_counted": len(pools),
        "total_volume_24h_usd": _round(vol, 2),
        "total_reserve_usd": _round(reserve, 2),
        "network": "solana",
    }


# ===== DEFI (DeFiLlama, Solana-filtered) =====

@endpoint("/defi/tvl", "$0.01",
          "Total value locked on Solana right now (DeFiLlama), with Solana's rank among all chains. Use when comparing protocol or chain traction using total value locked rather than price alone. $0.01 USDC per call.",
          "defi", ["defi", "tvl", "solana"], "defi-tvl")
async def defi_tvl():
    chains = await _llama_chains()
    if _is_error(chains):
        return chains
    ranked = sorted([c for c in chains if _fnum(c.get("tvl"))],
                    key=lambda c: -c["tvl"])
    solana = next((c for c in ranked if c.get("name") == "Solana"), None)
    if not solana:
        return {"error": "Solana not found in DeFiLlama chains"}
    return {
        "chain": "Solana",
        "tvl_usd": _round(_fnum(solana.get("tvl")), 2),
        "rank": ranked.index(solana) + 1,
        "chains_ranked": len(ranked),
        "token_symbol": solana.get("tokenSymbol"),
        "network": "solana",
    }


@endpoint("/defi/tvl/history", "$0.01",
          "Solana TVL history summary: latest value, 7d/30d-ago values, all-time high and its date. Use when comparing a current price with an asset’s historical extremes. $0.01 USDC per call.",
          "defi", ["defi", "tvl", "history"], "defi-tvl-history")
async def defi_tvl_history():
    data = await _get_json(f"{LLAMA}/v2/historicalChainTvl/Solana", ttl=300)
    if _is_error(data):
        return data
    if not data:
        return {"error": "no TVL history returned"}
    latest = data[-1]
    def ago(days):
        target = latest["date"] - days * 86400
        best = None
        for row in data:
            if row["date"] <= target:
                best = row
            else:
                break
        return best
    ath = max(data, key=lambda r: r.get("tvl") or 0)
    v7 = ago(7)
    v30 = ago(30)
    return {
        "chain": "Solana",
        "latest_tvl_usd": latest.get("tvl"),
        "latest_date": latest.get("date"),
        "tvl_7d_ago_usd": v7.get("tvl") if v7 else None,
        "tvl_30d_ago_usd": v30.get("tvl") if v30 else None,
        "change_7d_percent": round(100.0 * (latest["tvl"] - v7["tvl"]) / v7["tvl"], 3) if v7 and v7.get("tvl") else None,
        "change_30d_percent": round(100.0 * (latest["tvl"] - v30["tvl"]) / v30["tvl"], 3) if v30 and v30.get("tvl") else None,
        "ath_tvl_usd": ath.get("tvl"),
        "ath_date": ath.get("date"),
        "network": "solana",
    }


@endpoint("/defi/tvl/change", "$0.01",
          "Solana TVL percent changes over 1, 7 and 30 days (DeFiLlama history). Use when reviewing how Solana TVL percent changes over 1, 7 and 30 days (DeFiLlama history) changed over time rather than relying on a current snapshot. $0.01 USDC per call.",
          "defi", ["defi", "tvl", "change"], "defi-tvl-change")
async def defi_tvl_change():
    data = await _get_json(f"{LLAMA}/v2/historicalChainTvl/Solana", ttl=300)
    if _is_error(data):
        return data
    if not data:
        return {"error": "no TVL history returned"}
    latest = data[-1]
    def change(days):
        target = latest["date"] - days * 86400
        best = None
        for row in data:
            if row["date"] <= target:
                best = row
            else:
                break
        if not best or not best.get("tvl"):
            return None
        return round(100.0 * (latest["tvl"] - best["tvl"]) / best["tvl"], 3)
    return {
        "chain": "Solana",
        "tvl_usd": latest.get("tvl"),
        "change_1d_percent": change(1),
        "change_7d_percent": change(7),
        "change_30d_percent": change(30),
        "network": "solana",
    }


@endpoint("/defi/tvl/dominance", "$0.01",
          "Solana's share of total cross-chain DeFi TVL and its rank (DeFiLlama). Use when comparing protocol or chain traction using total value locked rather than price alone. $0.01 USDC per call.",
          "defi", ["defi", "tvl", "dominance"], "defi-tvl-dominance")
async def defi_tvl_dominance():
    chains = await _llama_chains()
    if _is_error(chains):
        return chains
    total = sum(_fnum(c.get("tvl")) or 0 for c in chains)
    ranked = sorted([c for c in chains if _fnum(c.get("tvl"))],
                    key=lambda c: -c["tvl"])
    solana = next((c for c in ranked if c.get("name") == "Solana"), None)
    if not solana or not total:
        return {"error": "Solana not found in DeFiLlama chains"}
    return {
        "chain": "Solana",
        "tvl_usd": _round(_fnum(solana.get("tvl")), 2),
        "all_chains_tvl_usd": _round(total, 2),
        "share_percent": round(100.0 * (_fnum(solana.get("tvl")) or 0) / total, 3),
        "rank": ranked.index(solana) + 1,
        "network": "solana",
    }


@endpoint("/defi/protocols", "$0.01",
          "Top 25 protocols on Solana by TVL (DeFiLlama), with category and 1d/7d change. Use when inspecting one DeFi protocol’s value, chains, or methodology before comparing it with peers. $0.01 USDC per call.",
          "defi", ["defi", "protocols", "tvl"], "defi-protocols")
async def defi_protocols():
    protocols = await _llama_protocols()
    if _is_error(protocols):
        return protocols
    sol = _solana_protocols(protocols)
    return {"protocols": [_trim_protocol(p) for p in sol[:25]],
            "count": len(sol), "network": "solana"}


@endpoint("/defi/protocols/count", "$0.01",
          "How many DeFiLlama protocols hold TVL on Solana, and their combined Solana TVL. Use when inspecting one DeFi protocol’s value, chains, or methodology before comparing it with peers. $0.01 USDC per call.",
          "defi", ["defi", "protocols", "count"], "defi-protocols-count")
async def defi_protocols_count():
    protocols = await _llama_protocols()
    if _is_error(protocols):
        return protocols
    sol = _solana_protocols(protocols)
    total = sum((p.get("chainTvls") or {}).get("Solana") or 0 for p in sol)
    return {"protocol_count": len(sol), "combined_solana_tvl_usd": _round(total, 2),
            "network": "solana"}


@endpoint("/defi/protocol/{slug}", "$0.01",
          "One DeFiLlama protocol (by slug): category, chains, and its Solana TVL position. Use when inspecting one DeFi protocol’s value, chains, or methodology before comparing it with peers. $0.01 USDC per call.",
          "defi", ["defi", "protocol", "tvl"], "defi-protocol")
async def defi_protocol(slug: str):
    data = await _get_json(f"{LLAMA}/protocol/{slug}", ttl=300)
    if _is_error(data):
        return data
    current = data.get("currentChainTvls") or {}
    return {
        "name": data.get("name"),
        "slug": slug,
        "symbol": data.get("symbol"),
        "category": data.get("category"),
        "url": data.get("url"),
        "chains": data.get("chains"),
        "solana_tvl_usd": _round(_fnum(current.get("Solana")), 2),
        "total_tvl_usd": _round(_fnum(current.get("total")), 2) if current.get("total") else None,
        "network": "solana",
    }


@endpoint("/defi/protocol/{slug}/tvl", "$0.01",
          "One protocol's Solana TVL over time: current value plus 7d and 30d changes from its chain history. Use when reviewing how protocol's Solana TVL over time changed over time rather than relying on a current snapshot. $0.01 USDC per call.",
          "defi", ["defi", "protocol", "tvl"], "defi-protocol-tvl")
async def defi_protocol_tvl(slug: str):
    data = await _get_json(f"{LLAMA}/protocol/{slug}", ttl=300)
    if _is_error(data):
        return data
    chain_tvls = (data.get("chainTvls") or {}).get("Solana") or {}
    history = chain_tvls.get("tvl") or []
    if not history:
        return {"slug": slug, "error": "protocol has no Solana TVL history"}
    latest = history[-1]
    def ago(days):
        target = latest["date"] - days * 86400
        best = None
        for row in history:
            if row["date"] <= target:
                best = row
            else:
                break
        return best
    v7, v30 = ago(7), ago(30)
    def pct(old):
        if not old or not old.get("totalLiquidityUSD"):
            return None
        return round(100.0 * (latest["totalLiquidityUSD"] - old["totalLiquidityUSD"]) / old["totalLiquidityUSD"], 3)
    return {
        "slug": slug,
        "name": data.get("name"),
        "solana_tvl_usd": latest.get("totalLiquidityUSD"),
        "change_7d_percent": pct(v7),
        "change_30d_percent": pct(v30),
        "network": "solana",
    }


@endpoint("/defi/categories", "$0.01",
          "Solana DeFi TVL by protocol category (lending, DEX, liquid staking, ...), top 15. Use when discovering which DeFi categories are represented before narrowing to a protocol. $0.01 USDC per call.",
          "defi", ["defi", "categories", "tvl"], "defi-categories")
async def defi_categories():
    protocols = await _llama_protocols()
    if _is_error(protocols):
        return protocols
    sol = _solana_protocols(protocols)
    by_cat = {}
    counts = {}
    for p in sol:
        cat = p.get("category") or "Other"
        by_cat[cat] = by_cat.get(cat, 0.0) + ((p.get("chainTvls") or {}).get("Solana") or 0)
        counts[cat] = counts.get(cat, 0) + 1
    rows = [{"category": k, "solana_tvl_usd": _round(v, 2), "protocols": counts[k]}
            for k, v in by_cat.items()]
    rows.sort(key=lambda r: -r["solana_tvl_usd"])
    return {"categories": rows[:15], "network": "solana"}


@endpoint("/defi/liquid-staking", "$0.01",
          "Liquid staking protocols on Solana by TVL (DeFiLlama category filter): Sanctum, Jito, Marinade and peers. Use when screening liquid-staking protocols and their reported value or yields. $0.01 USDC per call.",
          "defi", ["defi", "liquid-staking", "lst"], "defi-liquid-staking")
async def defi_liquid_staking():
    protocols = await _llama_protocols()
    if _is_error(protocols):
        return protocols
    sol = [p for p in _solana_protocols(protocols)
           if (p.get("category") or "") == "Liquid Staking"]
    return {"protocols": [_trim_protocol(p) for p in sol[:15]],
            "count": len(sol), "network": "solana"}


@endpoint("/defi/dex/volume", "$0.01",
          "Solana DEX volume totals (DeFiLlama): 24h, 7d, 30d volumes and day/week/month changes. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.",
          "defi", ["defi", "dex", "volume"], "defi-dex-volume")
async def defi_dex_volume():
    data = await _get_json(f"{LLAMA}/overview/dexs/Solana", ttl=120)
    if _is_error(data):
        return data
    return {
        "chain": "Solana",
        "total_24h_usd": _round(_fnum(data.get("total24h")), 2),
        "total_7d_usd": _round(_fnum(data.get("total7d")), 2),
        "total_30d_usd": _round(_fnum(data.get("total30d")), 2),
        "change_1d_percent": _round(_fnum(data.get("change_1d")), 3),
        "change_7d_percent": _round(_fnum(data.get("change_7d")), 3),
        "change_1m_percent": _round(_fnum(data.get("change_1m")), 3),
        "network": "solana",
    }


@endpoint("/defi/dex/volume/top", "$0.01",
          "Top Solana DEXes by 24h volume (DeFiLlama overview breakdown). Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.",
          "defi", ["defi", "dex", "volume"], "defi-dex-volume-top")
async def defi_dex_volume_top():
    data = await _get_json(f"{LLAMA}/overview/dexs/Solana", ttl=120)
    if _is_error(data):
        return data
    return {"chain": "Solana", "dexes": _overview_top_protocols(data, 10),
            "network": "solana"}


@endpoint("/defi/dex/volume/history", "$0.01",
          "Solana DEX volume for the last 14 days (DeFiLlama daily totals). Use when reviewing how Solana DEX volume for the last 14 days (DeFiLlama daily totals) changed over time rather than relying on a current snapshot. $0.01 USDC per call.",
          "defi", ["defi", "dex", "volume"], "defi-dex-volume-history")
async def defi_dex_volume_history():
    data = await _get_json(f"{LLAMA}/overview/dexs/Solana",
                           params={"excludeTotalDataChartBreakdown": "true"}, ttl=120)
    if _is_error(data):
        return data
    chart = data.get("totalDataChart") or []
    rows = [{"date": r[0], "volume_usd": _round(_fnum(r[1]), 2)}
            for r in chart[-14:] if isinstance(r, list) and len(r) == 2]
    return {"chain": "Solana", "days": rows, "network": "solana"}


@endpoint("/defi/fees", "$0.01",
          "Solana protocol fees totals (DeFiLlama): 24h, 7d, 30d fees and changes. Use when comparing protocols by fees or revenue rather than by locked value. $0.01 USDC per call.",
          "defi", ["defi", "fees", "solana"], "defi-fees")
async def defi_fees():
    data = await _get_json(f"{LLAMA}/overview/fees/Solana", ttl=120)
    if _is_error(data):
        return data
    return {
        "chain": "Solana",
        "total_24h_usd": _round(_fnum(data.get("total24h")), 2),
        "total_7d_usd": _round(_fnum(data.get("total7d")), 2),
        "total_30d_usd": _round(_fnum(data.get("total30d")), 2),
        "change_1d_percent": _round(_fnum(data.get("change_1d")), 3),
        "change_7d_percent": _round(_fnum(data.get("change_7d")), 3),
        "network": "solana",
    }


@endpoint("/defi/fees/top", "$0.01",
          "Top fee-earning protocols on Solana in the last 24h (DeFiLlama overview breakdown). Use when comparing protocols by fees or revenue rather than by locked value. $0.01 USDC per call.",
          "defi", ["defi", "fees", "top"], "defi-fees-top")
async def defi_fees_top():
    data = await _get_json(f"{LLAMA}/overview/fees/Solana", ttl=120)
    if _is_error(data):
        return data
    return {"chain": "Solana", "protocols": _overview_top_protocols(data, 10),
            "network": "solana"}


@endpoint("/defi/fees/history", "$0.01",
          "Solana protocol fees for the last 14 days (DeFiLlama daily totals). Use when reviewing how Solana protocol fees for the last 14 days (DeFiLlama daily totals) changed over time rather than relying on a current snapshot. $0.01 USDC per call.",
          "defi", ["defi", "fees", "history"], "defi-fees-history")
async def defi_fees_history():
    data = await _get_json(f"{LLAMA}/overview/fees/Solana",
                           params={"excludeTotalDataChartBreakdown": "true"}, ttl=120)
    if _is_error(data):
        return data
    chart = data.get("totalDataChart") or []
    rows = [{"date": r[0], "fees_usd": _round(_fnum(r[1]), 2)}
            for r in chart[-14:] if isinstance(r, list) and len(r) == 2]
    return {"chain": "Solana", "days": rows, "network": "solana"}


async def _solana_yield_pools():
    pools = await _llama_yield_pools()
    if _is_error(pools):
        return pools
    return [p for p in pools if p.get("chain") == "Solana"]


@endpoint("/defi/yields", "$0.01",
          "Highest-APY yield pools on Solana right now (DeFiLlama yields, minimum $100k TVL, top 15). Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review. $0.01 USDC per call.",
          "defi", ["defi", "yields", "apy"], "defi-yields")
async def defi_yields():
    pools = await _solana_yield_pools()
    if _is_error(pools):
        return pools
    rows = [p for p in pools if (_fnum(p.get("tvlUsd")) or 0) >= 100000
            and _fnum(p.get("apy")) is not None]
    rows.sort(key=lambda p: -(p.get("apy") or 0))
    return {"pools": [_trim_yield_pool(p) for p in rows[:15]],
            "count": len(rows), "network": "solana"}


@endpoint("/defi/yields/top-tvl", "$0.01",
          "Largest yield pools on Solana by TVL (DeFiLlama yields, top 15) with their APYs. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review. $0.01 USDC per call.",
          "defi", ["defi", "yields", "tvl"], "defi-yields-top-tvl")
async def defi_yields_top_tvl():
    pools = await _solana_yield_pools()
    if _is_error(pools):
        return pools
    rows = sorted(pools, key=lambda p: -(p.get("tvlUsd") or 0))
    return {"pools": [_trim_yield_pool(p) for p in rows[:15]],
            "count": len(rows), "network": "solana"}


@endpoint("/defi/yields/stablecoins", "$0.01",
          "Best stablecoin yields on Solana (DeFiLlama yields, stablecoin pools, minimum $100k TVL). Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review. $0.01 USDC per call.",
          "defi", ["defi", "yields", "stablecoins"], "defi-yields-stablecoins")
async def defi_yields_stablecoins():
    pools = await _solana_yield_pools()
    if _is_error(pools):
        return pools
    rows = [p for p in pools if p.get("stablecoin")
            and (_fnum(p.get("tvlUsd")) or 0) >= 100000
            and _fnum(p.get("apy")) is not None]
    rows.sort(key=lambda p: -(p.get("apy") or 0))
    return {"pools": [_trim_yield_pool(p) for p in rows[:15]],
            "count": len(rows), "network": "solana"}


@endpoint("/defi/yields/sol", "$0.01",
          "Best yields for SOL and liquid-staked SOL pools on Solana (symbol contains SOL). Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review. $0.01 USDC per call.",
          "defi", ["defi", "yields", "sol"], "defi-yields-sol")
async def defi_yields_sol():
    pools = await _solana_yield_pools()
    if _is_error(pools):
        return pools
    rows = [p for p in pools if "SOL" in (p.get("symbol") or "").upper()
            and (_fnum(p.get("tvlUsd")) or 0) >= 50000
            and _fnum(p.get("apy")) is not None]
    rows.sort(key=lambda p: -(p.get("apy") or 0))
    return {"pools": [_trim_yield_pool(p) for p in rows[:15]],
            "count": len(rows), "network": "solana"}


@endpoint("/defi/yields/usdc", "$0.01",
          "Best USDC yields on Solana (DeFiLlama yields, symbol contains USDC, minimum $50k TVL). Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review. $0.01 USDC per call.",
          "defi", ["defi", "yields", "usdc"], "defi-yields-usdc")
async def defi_yields_usdc():
    pools = await _solana_yield_pools()
    if _is_error(pools):
        return pools
    rows = [p for p in pools if "USDC" in (p.get("symbol") or "").upper()
            and (_fnum(p.get("tvlUsd")) or 0) >= 50000
            and _fnum(p.get("apy")) is not None]
    rows.sort(key=lambda p: -(p.get("apy") or 0))
    return {"pools": [_trim_yield_pool(p) for p in rows[:15]],
            "count": len(rows), "network": "solana"}


@endpoint("/defi/yields/project/{project}", "$0.01",
          "Yield pools of one project on Solana (DeFiLlama project id, e.g. kamino, jito-liquid-staking): pools, TVL, best APY. Use when screening yield pools by APY, asset, project, or chain before selecting one for a detailed review. $0.01 USDC per call.",
          "defi", ["defi", "yields", "project"], "defi-yields-project")
async def defi_yields_project(project: str):
    pools = await _solana_yield_pools()
    if _is_error(pools):
        return pools
    rows = [p for p in pools if p.get("project") == project]
    if not rows:
        return {"error": "no Solana pools for project", "project": project}
    rows.sort(key=lambda p: -(p.get("tvlUsd") or 0))
    apys = [p["apy"] for p in rows if _fnum(p.get("apy")) is not None]
    return {
        "project": project,
        "pools": [_trim_yield_pool(p) for p in rows[:15]],
        "pool_count": len(rows),
        "total_tvl_usd": _round(sum(p.get("tvlUsd") or 0 for p in rows), 2),
        "best_apy": _round(max(apys), 4) if apys else None,
        "network": "solana",
    }


@endpoint("/defi/yields/pool/{pool_id}", "$0.01",
          "One DeFiLlama yield pool's recent history: latest APY/TVL and 30-day average APY. Use when reviewing how DeFiLlama yield pool's recent history changed over time rather than relying on a current snapshot. $0.01 USDC per call.",
          "defi", ["defi", "yields", "pool"], "defi-yields-pool")
async def defi_yields_pool(pool_id: str):
    data = await _get_json(f"{YIELDS}/chart/{pool_id}", ttl=300)
    if _is_error(data):
        return data
    rows = data.get("data") if isinstance(data, dict) else None
    if not rows:
        return {"error": "no chart data for pool", "pool": pool_id}
    latest = rows[-1]
    last30 = rows[-30:]
    apys = [r["apy"] for r in last30 if _fnum(r.get("apy")) is not None]
    return {
        "pool": pool_id,
        "latest_timestamp": latest.get("timestamp"),
        "latest_apy": latest.get("apy"),
        "latest_tvl_usd": latest.get("tvlUsd"),
        "avg_apy_30d": _round(sum(apys) / len(apys), 4) if apys else None,
        "network": "solana",
    }


@endpoint("/defi/solana/summary", "$0.02",
          "Solana DeFi in one call: TVL, DEX volume, protocol fees, stablecoin value on Solana, protocol count and median yield. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.02 USDC per call.",
          "defi", ["defi", "summary", "solana"], "defi-solana-summary")
async def defi_solana_summary():
    chains = await _llama_chains()
    if _is_error(chains):
        return chains
    solana = next((c for c in chains if c.get("name") == "Solana"), None)
    dex = await _get_json(f"{LLAMA}/overview/dexs/Solana",
                          params={"excludeTotalDataChart": "true",
                                  "excludeTotalDataChartBreakdown": "true"}, ttl=120)
    fees = await _get_json(f"{LLAMA}/overview/fees/Solana",
                           params={"excludeTotalDataChart": "true",
                                   "excludeTotalDataChartBreakdown": "true"}, ttl=120)
    stable_chains = await _get_json(f"{STABLECOINS_API}/stablecoinchains", ttl=300)
    stable_solana = None
    if not _is_error(stable_chains) and isinstance(stable_chains, list):
        entry = next((c for c in stable_chains if c.get("name") == "Solana"), None)
        if entry:
            stable_solana = ((entry.get("totalCirculatingUSD") or {}).get("peggedUSD"))
    pools = await _solana_yield_pools()
    median_apy = None
    protocol_count = None
    if not _is_error(pools):
        apys = sorted(p["apy"] for p in pools
                      if _fnum(p.get("apy")) is not None and (_fnum(p.get("tvlUsd")) or 0) >= 10000)
        if apys:
            median_apy = _round(apys[len(apys) // 2], 4)
    protocols = await _llama_protocols()
    if not _is_error(protocols):
        protocol_count = len(_solana_protocols(protocols))
    return {
        "chain": "Solana",
        "tvl_usd": _round(_fnum(solana.get("tvl")), 2) if solana else None,
        "dex_volume_24h_usd": _round(_fnum(dex.get("total24h")), 2) if not _is_error(dex) else None,
        "protocol_fees_24h_usd": _round(_fnum(fees.get("total24h")), 2) if not _is_error(fees) else None,
        "stablecoin_value_on_solana_usd": _round(_fnum(stable_solana), 2),
        "protocol_count": protocol_count,
        "median_yield_apy": median_apy,
        "network": "solana",
    }


# ===== ORACLES (Pyth feed directory + cross-source price checks) =====
# Pyth's Hermes price-update endpoints now answer 401 without an API
# key (verified 2026-11-23), so no endpoint here pretends to serve
# Pyth prices. The Pyth endpoints serve the real, public feed
# directory; the price endpoints cross-check Jupiter, Dexscreener and
# CoinGecko — the sources that do answer for free.

@endpoint("/oracles/pyth/feeds", "$0.01",
          "Pyth price-feed directory (crypto): total feed count and the first 50 feeds with ids and symbols. Use when discovering which oracle feeds are available before requesting a specific feed. $0.01 USDC per call.",
          "oracle", ["oracle", "pyth", "feeds"], "oracle-pyth-feeds")
async def oracle_pyth_feeds():
    feeds = await _pyth_feeds()
    if _is_error(feeds):
        return feeds
    feeds = feeds if isinstance(feeds, list) else []
    return {"feeds": [_trim_pyth_feed(f) for f in feeds[:50]],
            "count": len(feeds), "network": "solana",
            "note": "Pyth is Solana's native oracle network; live price updates require a Pyth API key, so this service cross-checks Jupiter/Dexscreener/CoinGecko for prices"}


@endpoint("/oracles/pyth/feeds/search/{query}", "$0.01",
          "Search the Pyth feed directory (e.g. SOL, BTC/USD, JUP): matching feeds with their feed ids. Use when you have a name, symbol, or partial identifier and need to find oracle price feeds before a detailed lookup. $0.01 USDC per call.",
          "oracle", ["oracle", "pyth", "search"], "oracle-pyth-feeds-search")
async def oracle_pyth_feeds_search(query: str):
    feeds = await _pyth_feeds(query=query)
    if _is_error(feeds):
        return feeds
    feeds = feeds if isinstance(feeds, list) else []
    return {"query": query, "feeds": [_trim_pyth_feed(f) for f in feeds[:25]],
            "count": len(feeds), "network": "solana"}


@endpoint("/oracles/pyth/feed/{symbol}", "$0.01",
          "One Pyth feed by symbol (e.g. SOL/USD): feed id, base, quote, display symbol, market hours. Use when identifying the oracle feed for a symbol before requesting its price data. $0.01 USDC per call.",
          "oracle", ["oracle", "pyth", "feed"], "oracle-pyth-feed")
async def oracle_pyth_feed(symbol: str):
    feeds = await _pyth_feeds(query=symbol)
    if _is_error(feeds):
        return feeds
    feeds = feeds if isinstance(feeds, list) else []
    want = ("Crypto." + symbol).lower()
    exact = next((f for f in feeds
                  if ((f.get("attributes") or {}).get("symbol") or "").lower() == want), None)
    chosen = exact or (feeds[0] if feeds else None)
    if not chosen:
        return {"error": "no Pyth feed matches symbol", "symbol": symbol}
    out = _trim_pyth_feed(chosen)
    out["network"] = "solana"
    return out


async def _cross_source_price(mint, coingecko_id=None):
    """Jupiter vs Dexscreener (vs CoinGecko) price cross-check."""
    rejected = []
    prices = await _jupiter_prices([mint])
    jup = None
    if isinstance(prices, dict) and not _is_error(prices):
        entry = prices.get(mint) or {}
        jup = _fnum(entry.get("usdPrice"))
        if entry.get("stablecoin_sanity_rejected"):
            rejected.append({"source": "jupiter",
                             **entry["stablecoin_sanity_rejected"]})
    ds_price = None
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs) and pairs.get("error_code") == "stablecoin_price_sanity":
        rejected.append({"source": "dexscreener",
                         "symbol": pairs.get("symbol"),
                         "rejected_price_usd": pairs.get("rejected_price_usd"),
                         "sanity_band_usd": pairs.get("sanity_band_usd")})
    elif not _is_error(pairs):
        best = _best_pair(pairs)
        if best:
            ds_price = _fnum(best.get("priceUsd"))
    cg_price = None
    if coingecko_id:
        cg = await _get_json(f"{COINGECKO}/simple/price",
                             params={"ids": coingecko_id, "vs_currencies": "usd"},
                             ttl=60)
        if not _is_error(cg):
            cg_price = _fnum((cg.get(coingecko_id) or {}).get("usd"))
            rej = _stablecoin_sanity(mint, cg_price)
            if rej:
                rejected.append({"source": "coingecko", **rej})
                cg_price = None
    values = [v for v in (jup, ds_price, cg_price) if v]
    median = None
    max_dev = None
    if values:
        ordered = sorted(values)
        median = ordered[len(ordered) // 2]
        if median:
            max_dev = round(100.0 * max(abs(v - median) for v in values) / median, 4)
    return {
        "mint": mint,
        "jupiter_usd": _round(jup, 8),
        "dexscreener_usd": _round(ds_price, 8),
        "coingecko_usd": _round(cg_price, 8),
        "median_usd": _round(median, 8),
        "max_deviation_percent": max_dev,
        "sources_reporting": len(values),
        "stablecoin_sanity_rejected": rejected or None,
        "network": "solana",
    }


@endpoint("/oracles/price/{mint}", "$0.01",
          "Cross-source USD price check for one Solana mint: Jupiter vs Dexscreener, median and max deviation. Use when checking whether independent price sources agree before using a price in a report or calculation. $0.01 USDC per call.",
          "oracle", ["oracle", "price", "cross-source"], "oracle-price")
async def oracle_price(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    return await _cross_source_price(mint)


@endpoint("/oracles/sol", "$0.02",
          "Cross-source SOL price check: Jupiter, Dexscreener and CoinGecko compared, with median and max deviation. Use when checking whether independent price sources agree before using a price in a report or calculation. $0.02 USDC per call.",
          "oracle", ["oracle", "sol", "price"], "oracle-sol")
async def oracle_sol():
    out = await _cross_source_price(WSOL, coingecko_id="solana")
    out["asset"] = "SOL"
    return out


@endpoint("/oracles/btc", "$0.01",
          "Cross-source BTC price check on Solana (cbBTC mint): Jupiter vs Dexscreener vs CoinGecko bitcoin. Use when checking whether independent price sources agree before using a price in a report or calculation. $0.01 USDC per call.",
          "oracle", ["oracle", "btc", "price"], "oracle-btc")
async def oracle_btc():
    results = await _jupiter_search("cbBTC")
    mint = None
    if not _is_error(results):
        exact = next((t for t in results if (t.get("symbol") or "") == "cbBTC"), None)
        if exact:
            mint = exact.get("id")
    if not mint:
        return {"error": "could not resolve the cbBTC mint via Jupiter"}
    out = await _cross_source_price(mint, coingecko_id="bitcoin")
    out["asset"] = "BTC (cbBTC on Solana)"
    return out


@endpoint("/oracles/eth", "$0.01",
          "Cross-source ETH price check on Solana (bridged ETH mint): Jupiter vs Dexscreener vs CoinGecko ethereum. Use when checking whether independent price sources agree before using a price in a report or calculation. $0.01 USDC per call.",
          "oracle", ["oracle", "eth", "price"], "oracle-eth")
async def oracle_eth():
    mint = "7vfCXTUXx5WJV5JADk17DUJ4ksgau7utNKj4b963voxs"  # Wormhole-wrapped ETH
    out = await _cross_source_price(mint, coingecko_id="ethereum")
    out["asset"] = "ETH (bridged to Solana)"
    return out


@endpoint("/oracles/usdc", "$0.01",
          "USDC peg check on Solana: Jupiter, Dexscreener and CoinGecko prices compared against the $1 peg. Use when checking whether independent price sources agree before using a price in a report or calculation. $0.01 USDC per call.",
          "oracle", ["oracle", "usdc", "peg"], "oracle-usdc")
async def oracle_usdc():
    out = await _cross_source_price(SOLANA_USDC, coingecko_id="usd-coin")
    median = out.get("median_usd")
    out["asset"] = "USDC"
    out["peg_deviation_percent"] = round(100.0 * abs(median - 1.0), 4) if median else None
    return out


@endpoint("/oracles/deviation/{mint}", "$0.01",
          "Price deviation between Jupiter and Dexscreener for one Solana mint (percent, with both prices). Use when checking whether independent price sources agree before using a price in a report or calculation. $0.01 USDC per call.",
          "oracle", ["oracle", "deviation", "price"], "oracle-deviation")
async def oracle_deviation(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    out = await _cross_source_price(mint)
    return {
        "mint": mint,
        "jupiter_usd": out["jupiter_usd"],
        "dexscreener_usd": out["dexscreener_usd"],
        "deviation_percent": out["max_deviation_percent"],
        "network": "solana",
    }


@endpoint("/oracles/jupiter/{mint}", "$0.01",
          "Jupiter's oracle-grade price detail for one mint: price, 24h change, liquidity, last-update block. Use when an oracle or reference price is needed for valuation, comparison, or a protocol check. $0.01 USDC per call.",
          "oracle", ["oracle", "jupiter", "price"], "oracle-jupiter")
async def oracle_jupiter(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    data = await _jupiter_prices([mint])
    if _is_error(data):
        return data
    entry = data.get(mint)
    if not entry:
        return {"error": "Jupiter has no price for this mint", "mint": mint}
    guard = _jupiter_guard_error(mint, entry)
    if guard:
        return guard
    return {
        "mint": mint,
        "price_usd": _round(_fnum(entry.get("usdPrice")), 10),
        "price_change_24h_percent": _round(_fnum(entry.get("priceChange24h")), 4),
        "liquidity_usd": _round(_fnum(entry.get("liquidity")), 2),
        "decimals": entry.get("decimals"),
        "block_id": entry.get("blockId"),
        "source": "jupiter price v3",
        "network": "solana",
    }


@endpoint("/oracles/dexscreener/{mint}", "$0.01",
          "Dexscreener's price view of one Solana mint from its deepest base-asset pair. Use when an oracle or reference price is needed for valuation, comparison, or a protocol check. $0.01 USDC per call.",
          "oracle", ["oracle", "dexscreener", "price"], "oracle-dexscreener")
async def oracle_dexscreener(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs):
        return pairs
    best = _best_pair(pairs)
    if not best:
        return {"error": "token is not the base asset of any Solana pair", "mint": mint}
    return {
        "mint": mint,
        "price_usd": best.get("priceUsd"),
        "liquidity_usd": (best.get("liquidity") or {}).get("usd"),
        "volume_24h_usd": (best.get("volume") or {}).get("h24"),
        "pair": best.get("pairAddress"),
        "source": "dexscreener",
        "network": "solana",
    }


@endpoint("/oracles/coingecko/{mint}", "$0.01",
          "CoinGecko's price view of one Solana mint by contract address. Use when an oracle or reference price is needed for valuation, comparison, or a protocol check. $0.01 USDC per call.",
          "oracle", ["oracle", "coingecko", "price"], "oracle-coingecko")
async def oracle_coingecko(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    data = await _get_json(f"{COINGECKO}/coins/solana/contract/{mint}",
                           params={"localization": "false", "tickers": "false",
                                   "market_data": "true", "community_data": "false",
                                   "developer_data": "false"}, ttl=60)
    if _is_error(data):
        return data
    md = data.get("market_data") or {}
    guard = _stablecoin_guard_error(
        mint, (md.get("current_price") or {}).get("usd"))
    if guard:
        return guard
    return {
        "mint": mint,
        "name": data.get("name"),
        "price_usd": (md.get("current_price") or {}).get("usd"),
        "price_change_24h_percent": md.get("price_change_percentage_24h"),
        "market_cap_usd": (md.get("market_cap") or {}).get("usd"),
        "source": "coingecko",
        "network": "solana",
    }


# ===== MEMECOINS (pump.fun + Dexscreener + GeckoTerminal) =====

def _trim_pump_coin(c):
    return {
        "mint": c.get("mint"),
        "name": c.get("name"),
        "symbol": c.get("symbol"),
        "description": (c.get("description") or "")[:200] or None,
        "image": c.get("image_uri"),
        "creator": c.get("creator"),
        "created_timestamp": c.get("created_timestamp"),
        "market_cap_sol": _round(_fnum(c.get("market_cap")), 4),
        "usd_market_cap": _round(_fnum(c.get("usd_market_cap")), 2),
        "virtual_sol_reserves": c.get("virtual_sol_reserves"),
        "virtual_token_reserves": c.get("virtual_token_reserves"),
        "total_supply": c.get("total_supply"),
        "complete": c.get("complete"),
        "raydium_pool": c.get("raydium_pool"),
        "website": c.get("website"),
        "twitter": c.get("twitter"),
        "telegram": c.get("telegram"),
    }


async def _pump_coins(params, ttl=20):
    return await _get_json(f"{PUMPFUN}/coins", params=params, ttl=ttl)


@endpoint("/memecoins/new", "$0.01",
          "Newest memecoins launched on pump.fun (latest 25): mint, name, market cap, creator, bonding state. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "memecoin", ["memecoins", "pumpfun", "new"], "memecoins-new")
async def memecoins_new():
    data = await _pump_coins({"offset": 0, "limit": 25, "sort": "created_timestamp",
                              "order": "DESC", "includeNsfw": "false"})
    if _is_error(data):
        return data
    coins = data if isinstance(data, list) else []
    return {"coins": [_trim_pump_coin(c) for c in coins],
            "count": len(coins), "network": "solana"}


@endpoint("/memecoins/trending", "$0.01",
          "Biggest memecoins on pump.fun by market cap (top 25): the trending board. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "memecoin", ["memecoins", "pumpfun", "trending"], "memecoins-trending")
async def memecoins_trending():
    data = await _pump_coins({"offset": 0, "limit": 25, "sort": "market_cap",
                              "order": "DESC", "includeNsfw": "false"})
    if _is_error(data):
        return data
    coins = data if isinstance(data, list) else []
    return {"coins": [_trim_pump_coin(c) for c in coins],
            "count": len(coins), "network": "solana"}


@endpoint("/memecoins/graduating", "$0.02",
          "pump.fun coins closest to graduation: still on the bonding curve (not complete), ranked by market cap. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.02 USDC per call.",
          "memecoin", ["memecoins", "pumpfun", "graduating"], "memecoins-graduating")
async def memecoins_graduating():
    data = await _pump_coins({"offset": 0, "limit": 50, "sort": "market_cap",
                              "order": "DESC", "includeNsfw": "false"})
    if _is_error(data):
        return data
    coins = [c for c in (data if isinstance(data, list) else [])
             if not c.get("complete")]
    return {
        "coins": [_trim_pump_coin(c) for c in coins[:25]],
        "count": len(coins),
        "note": "graduation = bonding curve completes and the token migrates to a DEX pool; these are the largest still-bonding coins",
        "network": "solana",
    }


@endpoint("/memecoins/{mint}", "$0.01",
          "Memecoin profile for one mint: deepest pair data, price, liquidity, links (Dexscreener). Use when checking how much liquidity supports an asset or pair before relying on its quoted price. $0.01 USDC per call.",
          "memecoin", ["memecoins", "profile", "dex"], "memecoin-profile")
async def memecoin_profile(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if _is_error(pairs):
        return pairs
    best = _best_pair(pairs)
    if not best:
        return {"error": "no Solana DEX pair for this mint yet (may still be on the bonding curve)",
                "mint": mint}
    info = best.get("info") or {}
    out = _trim_pair(best)
    out.update({
        "mint": mint,
        "websites": info.get("websites"),
        "socials": info.get("socials"),
        "price_change": best.get("priceChange"),
        "txns": best.get("txns"),
        "network": "solana",
    })
    return out


@endpoint("/memecoins/{mint}/price", "$0.01",
          "Price of one memecoin: Dexscreener best pair first, GeckoTerminal top pool as fallback. Use when a current price is needed for valuation, comparison, or display. $0.01 USDC per call.",
          "memecoin", ["memecoins", "price"], "memecoin-price")
async def memecoin_price(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pairs = await _ds_base_pairs(mint)
    if not _is_error(pairs):
        best = _best_pair(pairs)
        if best:
            return {"mint": mint, "price_usd": best.get("priceUsd"),
                    "source": "dexscreener", "pair": best.get("pairAddress"),
                    "network": "solana"}
    data = await _gt(f"/networks/solana/tokens/{mint}/pools?page=1")
    if _is_error(data):
        return data
    pools = data.get("data") or []
    if not pools:
        return {"error": "no trading pool found for this mint", "mint": mint}
    a = pools[0].get("attributes") or {}
    guard = _stablecoin_guard_error(mint, a.get("base_token_price_usd"))
    if guard:
        return guard
    return {"mint": mint, "price_usd": _fnum(a.get("base_token_price_usd")),
            "source": "geckoterminal", "pool": a.get("address"), "network": "solana"}


@endpoint("/memecoins/{mint}/holders", "$0.01",
          "Largest holders of one memecoin mint (getTokenLargestAccounts, top 20 with supply shares). Use when reviewing a token’s holder base before assessing distribution or concentration. $0.01 USDC per call.",
          "memecoin", ["memecoins", "holders"], "memecoin-holders")
async def memecoin_holders(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    res = await _rpc("getTokenLargestAccounts", [mint])
    if _is_error(res):
        return res
    value = (res or {}).get("value") or []
    supply_res = await _rpc("getTokenSupply", [mint])
    supply_raw = None
    if not _is_error(supply_res):
        supply_raw = _fnum(((supply_res or {}).get("value") or {}).get("amount"))
    rows = []
    for a in value:
        raw = _fnum(a.get("amount"))
        rows.append({
            "account": a.get("address"),
            "amount": a.get("uiAmount"),
            "share_percent": round(100.0 * raw / supply_raw, 4) if raw is not None and supply_raw else None,
        })
    return {"mint": mint, "holders": rows, "count": len(rows), "network": "solana"}


@endpoint("/memecoins/{mint}/trades", "$0.01",
          "Recent trades of one memecoin in its top GeckoTerminal pool (latest 20). Use when gauging buying and selling activity around an asset or pool over the stated windows. $0.01 USDC per call.",
          "memecoin", ["memecoins", "trades"], "memecoin-trades")
async def memecoin_trades(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    pools = await _gt(f"/networks/solana/tokens/{mint}/pools?page=1")
    if _is_error(pools):
        return pools
    data_list = pools.get("data") or []
    if not data_list:
        return {"error": "no GeckoTerminal pools for token", "mint": mint}
    pool_addr = (data_list[0].get("attributes") or {}).get("address")
    data = await _gt(f"/networks/solana/pools/{pool_addr}/trades", ttl=10)
    if _is_error(data):
        return data
    trades = []
    for t in (data.get("data") or [])[:20]:
        a = t.get("attributes") or {}
        trades.append({
            "kind": a.get("kind"),
            "timestamp": a.get("block_timestamp"),
            "from": a.get("from_address"),
            "volume_usd": _round(_fnum(a.get("volume_in_usd")), 2),
        })
    return {"mint": mint, "pool": pool_addr, "trades": trades, "network": "solana"}


TOKEN_SAFETY_CHECKER_VERSION = "1.0"
MEMECOIN_RISK_CHECKS = [
    "mint_authority_status", "freeze_authority_status",
    "top_10_holder_concentration", "deepest_pair_liquidity",
    "risk_flag_evaluation",
]


async def _token_safety_stamp(slot=None):
    """Freshness stamp for token safety responses: the Solana slot
    the check's mint read was served at (or the current slot when no
    mint read succeeded), the checker version, and the UTC time of
    the check — so a buyer can verify freshness from the response
    alone."""
    if slot is None:
        res = await _rpc("getSlot")
        if not _is_error(res):
            slot = res
    return {
        "chain": "solana",
        "block_height": slot,
        "checker_version": TOKEN_SAFETY_CHECKER_VERSION,
        "as_of": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


@endpoint("/memecoins/{mint}/risk", "$0.01",
          "Memecoin risk snapshot for one mint: mint/freeze authority status, top-10 holder share, deepest-pair liquidity. Use when checking how much liquidity supports an asset or pair before relying on its quoted price. $0.01 USDC per call.",
          "memecoin", ["memecoins", "risk", "safety"], "memecoin-risk")
async def memecoin_risk(mint: str):
    if not _is_sol_address(mint):
        out = _err_addr("mint")
        out["checks_performed"] = MEMECOIN_RISK_CHECKS
        out["freshness"] = await _token_safety_stamp()
        return out
    out = {"mint": mint, "network": "solana"}
    info_res = await _mint_info(mint)
    slot = None
    if not _is_error(info_res):
        slot = info_res.get("slot")
        info = info_res["info"]
        out["mint_authority_active"] = info.get("mintAuthority") is not None
        out["freeze_authority_active"] = info.get("freezeAuthority") is not None
    else:
        out["checks_performed"] = MEMECOIN_RISK_CHECKS
    largest = await _rpc("getTokenLargestAccounts", [mint])
    if not _is_error(largest):
        value = (largest or {}).get("value") or []
        supply_res = await _rpc("getTokenSupply", [mint])
        supply_raw = None
        if not _is_error(supply_res):
            supply_raw = _fnum(((supply_res or {}).get("value") or {}).get("amount"))
        if supply_raw:
            top10 = sum(_fnum(a.get("amount")) or 0 for a in value[:10])
            out["top_10_holder_share_percent"] = round(100.0 * top10 / supply_raw, 4)
    pairs = await _ds_base_pairs(mint)
    if not _is_error(pairs):
        best = _best_pair(pairs)
        out["deepest_pair_liquidity_usd"] = (best.get("liquidity") or {}).get("usd") if best else None
        out["pair_count"] = len(pairs)
    flags = []
    if out.get("mint_authority_active"):
        flags.append("MINT_AUTHORITY_ACTIVE (supply can be inflated)")
    if out.get("freeze_authority_active"):
        flags.append("FREEZE_AUTHORITY_ACTIVE (balances can be frozen)")
    if (out.get("top_10_holder_share_percent") or 0) > 50:
        flags.append("TOP10_HOLDERS_OVER_50_PERCENT")
    if (out.get("deepest_pair_liquidity_usd") or 0) < 10000:
        flags.append("THIN_LIQUIDITY_UNDER_10K")
    out["risk_flags"] = flags
    out["freshness"] = await _token_safety_stamp(slot)
    return out


@endpoint("/memecoins/search/{query}", "$0.01",
          "Search Solana memecoin pairs by name or symbol (Dexscreener, top 10 by liquidity). Use when you have a name, symbol, or partial identifier and need to find matching tokens before a detailed lookup. $0.01 USDC per call.",
          "memecoin", ["memecoins", "search"], "memecoin-search")
async def memecoin_search(query: str):
    pairs = await _ds_search(query)
    if _is_error(pairs):
        return pairs
    pairs = sorted(pairs, key=lambda p: -(_fnum((p.get("liquidity") or {}).get("usd")) or 0))
    return {"query": query, "pairs": [_trim_pair(p) for p in pairs[:10]],
            "count": len(pairs), "network": "solana"}


@endpoint("/memecoins/pools", "$0.01",
          "Top pump.fun AMM pools on GeckoTerminal (graduated memecoins trade here). Use when screening the top AMM pools for graduated memecoins before a detailed review. $0.01 USDC per call.",
          "memecoin", ["memecoins", "pools", "pumpfun"], "memecoin-pools")
async def memecoin_pools():
    data = await _gt("/networks/solana/dexes/pump-fun/pools?page=1")
    if _is_error(data):
        return data
    pools = data.get("data") or []
    return {"pools": [_gt_pool_trim(p) for p in pools[:10]],
            "count": len(pools), "network": "solana"}


@endpoint("/memecoins/trending/pools", "$0.01",
          "Trending Solana pools (GeckoTerminal) — the memecoin-heavy board, top 10 with 24h changes. Use when screening pools by reported activity before selecting one for a detailed review. $0.01 USDC per call.",
          "memecoin", ["memecoins", "trending", "pools"], "memecoin-trending-pools")
async def memecoin_trending_pools():
    data = await _gt("/networks/solana/trending_pools?page=1")
    if _is_error(data):
        return data
    pools = data.get("data") or []
    return {"pools": [_gt_pool_trim(p) for p in pools[:10]],
            "count": len(pools), "network": "solana"}


@endpoint("/memecoins/movers", "$0.01",
          "Biggest memecoin movers among trending Solana pools, ranked by absolute 24h price change. Use when checking how a price moved across the stated time windows before describing its momentum. $0.01 USDC per call.",
          "memecoin", ["memecoins", "movers", "gainers"], "memecoin-movers")
async def memecoin_movers():
    rows = []
    for page in (1, 2):
        data = await _gt(f"/networks/solana/trending_pools?page={page}")
        if _is_error(data):
            if page == 1:
                return data
            break
        for p in data.get("data") or []:
            t = _gt_pool_trim(p)
            if t["price_change_24h_pct"] is not None:
                rows.append(t)
    rows.sort(key=lambda r: -abs(r["price_change_24h_pct"]))
    return {"movers": rows[:10], "count": len(rows), "network": "solana"}


@endpoint("/memecoins/stats", "$0.01",
          "pump.fun launchpad snapshot: launches in the newest 50, graduated share of the top 50, combined top-50 market cap. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "memecoin", ["memecoins", "stats", "pumpfun"], "memecoin-stats")
async def memecoin_stats():
    newest = await _pump_coins({"offset": 0, "limit": 50, "sort": "created_timestamp",
                                "order": "DESC", "includeNsfw": "false"})
    if _is_error(newest):
        return newest
    top = await _pump_coins({"offset": 0, "limit": 50, "sort": "market_cap",
                             "order": "DESC", "includeNsfw": "false"})
    if _is_error(top):
        return top
    newest = newest if isinstance(newest, list) else []
    top = top if isinstance(top, list) else []
    now_ms = int(time.time() * 1000)
    last_hour = sum(1 for c in newest
                    if (c.get("created_timestamp") or 0) > now_ms - 3600_000)
    graduated = sum(1 for c in top if c.get("complete"))
    total_mcap = sum(_fnum(c.get("usd_market_cap")) or 0 for c in top)
    return {
        "launches_in_newest_50": len(newest),
        "launches_last_hour_in_sample": last_hour,
        "top_50_graduated": graduated,
        "top_50_still_bonding": len(top) - graduated,
        "top_50_combined_market_cap_usd": _round(total_mcap, 2),
        "network": "solana",
    }


# ===== STABLECOINS (DeFiLlama stablecoins, Solana-aware) =====

def _find_stablecoin(assets, key):
    key = key.lower()
    for a in assets or []:
        if (a.get("symbol") or "").lower() == key or (a.get("id") or "").lower() == key \
                or (a.get("name") or "").lower() == key:
            return a
    return None


def _trim_stablecoin(a):
    circ = a.get("circulating") or {}
    return {
        "id": a.get("id"),
        "name": a.get("name"),
        "symbol": a.get("symbol"),
        "peg_type": a.get("pegType"),
        "peg_mechanism": a.get("pegMechanism"),
        "price_usd": _round(_fnum(a.get("price")), 6),
        "circulating_usd": _round(_fnum(circ.get("peggedUSD")), 2),
        "chains": len(a.get("chainCirculating") or {}),
    }


def _stablecoin_chain_amount(asset, chain="Solana"):
    entry = ((asset.get("chainCirculating") or {}).get(chain)) or {}
    current = entry.get("current") or {}
    return _fnum(current.get("peggedUSD"))


@endpoint("/stablecoins/top", "$0.01",
          "Top 12 stablecoins by market cap with prices and peg types (DeFiLlama). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "stablecoin", ["stablecoins", "top"], "stablecoins-top")
async def stablecoins_top():
    assets = await _llama_stablecoins()
    if assets is None:
        return {"error": "stablecoin data unavailable"}
    ranked = sorted(assets,
                    key=lambda a: -(_fnum((a.get("circulating") or {}).get("peggedUSD")) or 0))
    return {"stablecoins": [_trim_stablecoin(a) for a in ranked[:12]],
            "network": "solana"}


@endpoint("/stablecoins/{asset}", "$0.01",
          "One stablecoin in detail (by symbol or DeFiLlama id): supply, price, peg mechanism, and its Solana-chain amount. Use when monitoring a stablecoin’s supply, price, peg mechanism, or chain distribution. $0.01 USDC per call.",
          "stablecoin", ["stablecoins", "detail"], "stablecoin-detail")
async def stablecoin_detail(asset: str):
    assets = await _llama_stablecoins()
    if assets is None:
        return {"error": "stablecoin data unavailable"}
    found = _find_stablecoin(assets, asset)
    if not found:
        return {"error": "stablecoin not found", "asset": asset}
    out = _trim_stablecoin(found)
    out["solana_circulating_usd"] = _round(_stablecoin_chain_amount(found), 2)
    out["network"] = "solana"
    return out


@endpoint("/stablecoins/usdc", "$0.01",
          "USDC in detail: global supply, price, and how much USDC circulates on Solana. Use when monitoring a stablecoin’s supply, price, peg mechanism, or chain distribution. $0.01 USDC per call.",
          "stablecoin", ["stablecoins", "usdc"], "stablecoin-usdc")
async def stablecoin_usdc():
    assets = await _llama_stablecoins()
    if assets is None:
        return {"error": "stablecoin data unavailable"}
    found = _find_stablecoin(assets, "USDC")
    if not found:
        return {"error": "USDC not found in stablecoin data"}
    out = _trim_stablecoin(found)
    solana_amt = _stablecoin_chain_amount(found)
    total = _fnum((found.get("circulating") or {}).get("peggedUSD"))
    out["solana_circulating_usd"] = _round(solana_amt, 2)
    out["solana_share_percent"] = round(100.0 * solana_amt / total, 3) if solana_amt and total else None
    out["network"] = "solana"
    return out


@endpoint("/stablecoins/usdt", "$0.01",
          "USDT in detail: global supply, price, and how much USDT circulates on Solana. Use when monitoring a stablecoin’s supply, price, peg mechanism, or chain distribution. $0.01 USDC per call.",
          "stablecoin", ["stablecoins", "usdt"], "stablecoin-usdt")
async def stablecoin_usdt():
    assets = await _llama_stablecoins()
    if assets is None:
        return {"error": "stablecoin data unavailable"}
    found = _find_stablecoin(assets, "USDT")
    if not found:
        return {"error": "USDT not found in stablecoin data"}
    out = _trim_stablecoin(found)
    solana_amt = _stablecoin_chain_amount(found)
    total = _fnum((found.get("circulating") or {}).get("peggedUSD"))
    out["solana_circulating_usd"] = _round(solana_amt, 2)
    out["solana_share_percent"] = round(100.0 * solana_amt / total, 3) if solana_amt and total else None
    out["network"] = "solana"
    return out


@endpoint("/stablecoins/pyusd", "$0.01",
          "PYUSD (PayPal USD) in detail: global supply and its Solana-chain amount. Use when monitoring a stablecoin’s supply, price, peg mechanism, or chain distribution. $0.01 USDC per call.",
          "stablecoin", ["stablecoins", "pyusd"], "stablecoin-pyusd")
async def stablecoin_pyusd():
    assets = await _llama_stablecoins()
    if assets is None:
        return {"error": "stablecoin data unavailable"}
    found = _find_stablecoin(assets, "PYUSD")
    if not found:
        return {"error": "PYUSD not found in stablecoin data"}
    out = _trim_stablecoin(found)
    out["solana_circulating_usd"] = _round(_stablecoin_chain_amount(found), 2)
    out["network"] = "solana"
    return out


@endpoint("/stablecoins/solana", "$0.01",
          "Stablecoin value circulating on Solana: chain total plus the top stablecoins' Solana amounts. Use when monitoring a stablecoin’s supply, price, peg mechanism, or chain distribution. $0.01 USDC per call.",
          "stablecoin", ["stablecoins", "solana", "chain"], "stablecoins-solana")
async def stablecoins_solana():
    chains = await _get_json(f"{STABLECOINS_API}/stablecoinchains", ttl=300)
    if _is_error(chains):
        return chains
    entry = next((c for c in chains if c.get("name") == "Solana"), None)
    total = None
    if entry:
        total = ((entry.get("totalCirculatingUSD") or {}).get("peggedUSD"))
    assets = await _llama_stablecoins()
    top_assets = []
    if assets:
        rows = []
        for a in assets:
            amt = _stablecoin_chain_amount(a)
            if amt:
                rows.append({"symbol": a.get("symbol"), "name": a.get("name"),
                             "solana_circulating_usd": _round(amt, 2)})
        rows.sort(key=lambda r: -r["solana_circulating_usd"])
        top_assets = rows[:10]
    return {
        "chain": "Solana",
        "total_stablecoin_value_usd": _round(_fnum(total), 2),
        "top_assets_on_solana": top_assets,
        "network": "solana",
    }


@endpoint("/stablecoins/chains", "$0.01",
          "Stablecoin value by chain (DeFiLlama stablecoinchains), top 15 — Solana highlighted by rank. Use when comparing stablecoin supply across chains or within one chain. $0.01 USDC per call.",
          "stablecoin", ["stablecoins", "chains"], "stablecoins-chains")
async def stablecoins_chains():
    chains = await _get_json(f"{STABLECOINS_API}/stablecoinchains", ttl=300)
    if _is_error(chains):
        return chains
    rows = []
    for c in chains or []:
        total = ((c.get("totalCirculatingUSD") or {}).get("peggedUSD"))
        if total:
            rows.append({"chain": c.get("name"), "total_usd": _round(_fnum(total), 2)})
    rows.sort(key=lambda r: -r["total_usd"])
    solana_rank = next((i + 1 for i, r in enumerate(rows) if r["chain"] == "Solana"), None)
    return {"chains": rows[:15], "solana_rank": solana_rank, "network": "solana"}


@endpoint("/stablecoins/pegs", "$0.01",
          "Stablecoins trading furthest from their peg right now (DeFiLlama prices, top 10 by absolute deviation). Use when finding stablecoins trading away from their peg before investigating one in detail. $0.01 USDC per call.",
          "stablecoin", ["stablecoins", "pegs", "deviation"], "stablecoins-pegs")
async def stablecoins_pegs():
    assets = await _llama_stablecoins()
    if assets is None:
        return {"error": "stablecoin data unavailable"}
    rows = []
    for a in assets:
        price = _fnum(a.get("price"))
        circ = _fnum((a.get("circulating") or {}).get("peggedUSD"))
        if price is None or not circ or circ < 1_000_000:
            continue
        rows.append({
            "symbol": a.get("symbol"), "name": a.get("name"),
            "price_usd": _round(price, 6),
            "deviation_percent": round(100.0 * (price - 1.0), 4),
            "circulating_usd": _round(circ, 2),
        })
    rows.sort(key=lambda r: -abs(r["deviation_percent"]))
    return {"stablecoins": rows[:10], "network": "solana",
            "note": "only assets with at least $1M circulating are ranked"}


# ===== MARKETS (CoinGecko, Solana-focused + global context) =====

@endpoint("/markets/global", "$0.01",
          "Global crypto market snapshot (CoinGecko): total market cap, volume, BTC/ETH dominance, active coins. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "market", ["markets", "global", "coingecko"], "markets-global")
async def markets_global():
    data = await _get_json(f"{COINGECKO}/global", ttl=60)
    if _is_error(data):
        return data
    g = data.get("data") or {}
    return {
        "total_market_cap_usd": (g.get("total_market_cap") or {}).get("usd"),
        "total_volume_usd": (g.get("total_volume") or {}).get("usd"),
        "market_cap_change_24h_percent": g.get("market_cap_change_percentage_24h_usd"),
        "btc_dominance": (g.get("market_cap_percentage") or {}).get("btc"),
        "eth_dominance": (g.get("market_cap_percentage") or {}).get("eth"),
        "sol_dominance": (g.get("market_cap_percentage") or {}).get("sol"),
        "active_cryptocurrencies": g.get("active_cryptocurrencies"),
        "network": "solana",
    }


@endpoint("/markets/sol", "$0.01",
          "SOL market data (CoinGecko): price, market cap and rank, volume, ATH, 24h/7d/30d changes. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "market", ["markets", "sol", "coingecko"], "markets-sol")
async def markets_sol():
    data = await _get_json(f"{COINGECKO}/coins/solana",
                           params={"localization": "false", "tickers": "false",
                                   "community_data": "false", "developer_data": "false"},
                           ttl=60)
    if _is_error(data):
        return data
    md = data.get("market_data") or {}
    return {
        "id": "solana",
        "symbol": "SOL",
        "market_cap_rank": data.get("market_cap_rank"),
        "price_usd": (md.get("current_price") or {}).get("usd"),
        "market_cap_usd": (md.get("market_cap") or {}).get("usd"),
        "total_volume_usd": (md.get("total_volume") or {}).get("usd"),
        "ath_usd": (md.get("ath") or {}).get("usd"),
        "ath_date": (md.get("ath_date") or {}).get("usd"),
        "change_24h_percent": md.get("price_change_percentage_24h"),
        "change_7d_percent": md.get("price_change_percentage_7d"),
        "change_30d_percent": md.get("price_change_percentage_30d"),
        "circulating_supply": md.get("circulating_supply"),
        "total_supply": md.get("total_supply"),
        "network": "solana",
    }


@endpoint("/markets/sol/price", "$0.01",
          "SOL simple price (CoinGecko): USD price, market cap, 24h volume and 24h change in one light call. Use when a current price is needed for valuation, comparison, or display. $0.01 USDC per call.",
          "market", ["markets", "sol", "price"], "markets-sol-price")
async def markets_sol_price():
    data = await _get_json(f"{COINGECKO}/simple/price",
                           params={"ids": "solana", "vs_currencies": "usd",
                                   "include_market_cap": "true",
                                   "include_24hr_vol": "true",
                                   "include_24hr_change": "true"}, ttl=60)
    if _is_error(data):
        return data
    s = data.get("solana") or {}
    return {
        "symbol": "SOL",
        "price_usd": s.get("usd"),
        "market_cap_usd": s.get("usd_market_cap"),
        "volume_24h_usd": s.get("usd_24h_vol"),
        "change_24h_percent": _round(_fnum(s.get("usd_24h_change")), 4),
        "network": "solana",
    }


@endpoint("/markets/sol/history/{days}", "$0.01",
          "SOL price history summary for N days (CoinGecko market chart): start/end, high, low, change. Use when reviewing how SOL price history summary for N days (CoinGecko market chart) changed over time rather than relying on a current snapshot. $0.01 USDC per call.",
          "market", ["markets", "sol", "history"], "markets-sol-history")
async def markets_sol_history(days: int):
    days = max(1, min(days, 365))
    data = await _get_json(f"{COINGECKO}/coins/solana/market_chart",
                           params={"vs_currency": "usd", "days": days}, ttl=120)
    if _is_error(data):
        return data
    prices = data.get("prices") or []
    if not prices:
        return {"error": "no price history returned"}
    values = [p[1] for p in prices]
    return {
        "symbol": "SOL",
        "days": days,
        "points": len(values),
        "start_price_usd": _round(values[0], 4),
        "end_price_usd": _round(values[-1], 4),
        "high_usd": _round(max(values), 4),
        "low_usd": _round(min(values), 4),
        "change_percent": round(100.0 * (values[-1] - values[0]) / values[0], 3) if values[0] else None,
        "network": "solana",
    }


@endpoint("/markets/sol/ohlc/{days}", "$0.01",
          "SOL OHLC candles from CoinGecko (days: 1, 7, 14, 30, 90, 180 or 365; latest 40 candles). Use when reviewing price candles over the stated window to assess trend and volatility rather than relying on a spot price. $0.01 USDC per call.",
          "market", ["markets", "sol", "ohlc"], "markets-sol-ohlc")
async def markets_sol_ohlc(days: int):
    if days not in (1, 7, 14, 30, 90, 180, 365):
        return {"error": "days must be one of 1, 7, 14, 30, 90, 180, 365"}
    data = await _get_json(f"{COINGECKO}/coins/solana/ohlc",
                           params={"vs_currency": "usd", "days": days}, ttl=120)
    if _is_error(data):
        return data
    candles = data if isinstance(data, list) else []
    return {
        "symbol": "SOL",
        "days": days,
        "candles": [{"t": c[0], "o": c[1], "h": c[2], "l": c[3], "c": c[4]}
                    for c in candles[-40:] if isinstance(c, list) and len(c) == 5],
        "network": "solana",
    }


async def _cg_ecosystem_markets(ttl=120):
    return await _get_json(f"{COINGECKO}/coins/markets",
                           params={"vs_currency": "usd", "category": "solana-ecosystem",
                                   "order": "market_cap_desc", "per_page": 100,
                                   "page": 1, "price_change_percentage": "24h"},
                           ttl=ttl)


def _trim_cg_market(c):
    return {
        "id": c.get("id"),
        "symbol": (c.get("symbol") or "").upper(),
        "name": c.get("name"),
        "price_usd": c.get("current_price"),
        "market_cap_usd": c.get("market_cap"),
        "market_cap_rank": c.get("market_cap_rank"),
        "volume_24h_usd": c.get("total_volume"),
        "change_24h_percent": _round(_fnum(c.get("price_change_percentage_24h")), 3),
    }


@endpoint("/markets/ecosystem", "$0.01",
          "Top Solana-ecosystem tokens by market cap (CoinGecko category): price, volume, 24h change. Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "market", ["markets", "ecosystem", "solana"], "markets-ecosystem")
async def markets_ecosystem():
    data = await _cg_ecosystem_markets()
    if _is_error(data):
        return data
    coins = data if isinstance(data, list) else []
    return {"coins": [_trim_cg_market(c) for c in coins[:15]],
            "count": len(coins), "network": "solana"}


@endpoint("/markets/ecosystem/gainers", "$0.01",
          "Biggest 24h gainers in the Solana ecosystem category (CoinGecko, top 10). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "market", ["markets", "ecosystem", "gainers"], "markets-ecosystem-gainers")
async def markets_ecosystem_gainers():
    data = await _cg_ecosystem_markets()
    if _is_error(data):
        return data
    coins = [c for c in (data if isinstance(data, list) else [])
             if _fnum(c.get("price_change_percentage_24h")) is not None]
    coins.sort(key=lambda c: -c["price_change_percentage_24h"])
    return {"coins": [_trim_cg_market(c) for c in coins[:10]], "network": "solana"}


@endpoint("/markets/ecosystem/losers", "$0.01",
          "Biggest 24h losers in the Solana ecosystem category (CoinGecko, top 10). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "market", ["markets", "ecosystem", "losers"], "markets-ecosystem-losers")
async def markets_ecosystem_losers():
    data = await _cg_ecosystem_markets()
    if _is_error(data):
        return data
    coins = [c for c in (data if isinstance(data, list) else [])
             if _fnum(c.get("price_change_percentage_24h")) is not None]
    coins.sort(key=lambda c: c["price_change_percentage_24h"])
    return {"coins": [_trim_cg_market(c) for c in coins[:10]], "network": "solana"}


@endpoint("/markets/trending", "$0.01",
          "Trending coins on CoinGecko search right now (global list, Solana names included when trending). Use when you have a name, symbol, or partial identifier and need to find matching markets before a detailed lookup. $0.01 USDC per call.",
          "market", ["markets", "trending", "coingecko"], "markets-trending")
async def markets_trending():
    data = await _get_json(f"{COINGECKO}/search/trending", ttl=120)
    if _is_error(data):
        return data
    coins = []
    for entry in (data.get("coins") or [])[:10]:
        item = entry.get("item") or {}
        coins.append({
            "id": item.get("id"),
            "name": item.get("name"),
            "symbol": (item.get("symbol") or "").upper(),
            "market_cap_rank": item.get("market_cap_rank"),
            "price_btc": item.get("price_btc"),
        })
    return {"coins": coins, "network": "solana",
            "note": "global CoinGecko trending list"}


@endpoint("/markets/fear-greed", "$0.01",
          "Crypto Fear & Greed index: current value, classification and timestamp (Alternative.me). Use when comparing an asset’s market size, trading activity, and liquidity before a narrower review. $0.01 USDC per call.",
          "market", ["markets", "fear-greed", "sentiment"], "markets-fear-greed")
async def markets_fear_greed():
    data = await _get_json(f"{FNG}/fng/", params={"limit": 1}, ttl=120)
    if _is_error(data):
        return data
    rows = data.get("data") or []
    if not rows:
        return {"error": "no fear & greed data returned"}
    r = rows[0]
    return {"value": int(r["value"]), "classification": r.get("value_classification"),
            "timestamp": int(r["timestamp"]), "network": "solana"}


@endpoint("/markets/fear-greed/history", "$0.01",
          "Fear & Greed index for the last 7 days with the weekly average (Alternative.me). Use when reviewing how the Crypto Fear and Greed Index has moved over the stated period instead of relying on a current snapshot. $0.01 USDC per call.",
          "market", ["markets", "fear-greed", "history"], "markets-fear-greed-history")
async def markets_fear_greed_history():
    data = await _get_json(f"{FNG}/fng/", params={"limit": 7}, ttl=120)
    if _is_error(data):
        return data
    rows = [{"value": int(r["value"]), "classification": r.get("value_classification"),
             "timestamp": int(r["timestamp"])} for r in (data.get("data") or [])]
    avg = round(sum(r["value"] for r in rows) / len(rows), 1) if rows else None
    return {"days": rows, "average": avg, "network": "solana"}


# ===== NFTS (Magic Eden public API + RPC) =====
# Magic Eden is the only free NFT source that answers reliably from
# this network (verified 2026-11-23); its stats endpoint occasionally
# drops a connection, in which case the handler returns the upstream
# error rather than invented data.

@endpoint("/nfts/collections", "$0.01",
          "Solana NFT collections on Magic Eden (first page of 20): symbol, name, image, description. Use when reviewing an NFT collection’s profile or statistics before selecting an item for a detailed lookup. $0.01 USDC per call.",
          "nft", ["nfts", "collections", "magiceden"], "nft-collections")
async def nft_collections():
    data = await _get_json(f"{MAGICEDEN}/collections",
                           params={"offset": 0, "limit": 20}, ttl=120)
    if _is_error(data):
        return data
    items = data if isinstance(data, list) else []
    return {
        "collections": [{
            "symbol": c.get("symbol"),
            "name": c.get("name"),
            "image": c.get("image"),
            "description": (c.get("description") or "")[:160] or None,
            "website": c.get("website"),
            "twitter": c.get("twitter"),
            "discord": c.get("discord"),
        } for c in items],
        "count": len(items),
        "network": "solana",
    }


@endpoint("/nfts/collections/{symbol}/stats", "$0.01",
          "Magic Eden stats for one Solana NFT collection: floor price, listed count, average sale prices, volumes. Use when comparing trading activity for an asset, pool, protocol, or chain over the stated period. $0.01 USDC per call.",
          "nft", ["nfts", "collections", "stats"], "nft-collection-stats")
async def nft_collection_stats(symbol: str):
    data = await _get_json(f"{MAGICEDEN}/collections/{symbol}/stats", ttl=60)
    if _is_error(data):
        return data
    return {
        "symbol": data.get("symbol", symbol),
        "floor_price_sol": _round(_sol(data.get("floorPrice")), 4),
        "listed_count": data.get("listedCount"),
        "avg_price_24h_sol": _round(_sol(_fnum(data.get("avgPrice24hr"))), 4),
        "volume_24h_sol": _round(_sol(_fnum(data.get("vol24hr"))), 2),
        "volume_7d_sol": _round(_sol(_fnum(data.get("volume7d"))), 2),
        "volume_30d_sol": _round(_sol(_fnum(data.get("vol30d"))), 2),
        "volume_all_sol": _round(_sol(_fnum(data.get("volumeAll"))), 2),
        "network": "solana",
    }


@endpoint("/nfts/collections/{symbol}", "$0.01",
          "One Solana NFT collection's Magic Eden profile: name, description, image and social links. Use when reviewing an NFT collection’s profile or statistics before selecting an item for a detailed lookup. $0.01 USDC per call.",
          "nft", ["nfts", "collections", "magiceden"], "nft-collection")
async def nft_collection(symbol: str):
    data = await _get_json(f"{MAGICEDEN}/collections/{symbol}", ttl=120)
    if _is_error(data):
        return data
    c = data if isinstance(data, dict) else {}
    return {
        "symbol": c.get("symbol", symbol),
        "name": c.get("name"),
        "description": (c.get("description") or "")[:400] or None,
        "image": c.get("image"),
        "website": c.get("website"),
        "twitter": c.get("twitter"),
        "discord": c.get("discord"),
        "network": "solana",
    }


@endpoint("/nfts/{mint}/owner", "$0.01",
          "Current holder of one NFT mint: the largest token account and its owner (an NFT has exactly one holder of 1 unit). Use when reviewing a token’s holder base before assessing distribution or concentration. $0.01 USDC per call.",
          "nft", ["nfts", "owner", "rpc"], "nft-owner")
async def nft_owner(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    res = await _rpc("getTokenLargestAccounts", [mint])
    if _is_error(res):
        return res
    value = (res or {}).get("value") or []
    holders = [a for a in value if (_fnum(a.get("amount")) or 0) > 0]
    if not holders:
        return {"mint": mint, "owner": None, "note": "no token accounts with a balance",
                "network": "solana"}
    top = holders[0]
    owner = None
    acct = await _rpc("getAccountInfo", [top.get("address"), {"encoding": "jsonParsed"}])
    if not _is_error(acct):
        raw_data = ((acct or {}).get("value") or {}).get("data")
        parsed = (raw_data.get("parsed") or {}) if isinstance(raw_data, dict) else {}
        owner = (parsed.get("info") or {}).get("owner")
    return {
        "mint": mint,
        "token_account": top.get("address"),
        "owner": owner,
        "amount": top.get("uiAmount"),
        "network": "solana",
    }


@endpoint("/nfts/{mint}/accounts", "$0.01",
          "All token accounts holding a balance of one mint (for an NFT this is the single holder account). Use when reviewing a token’s holder base before assessing distribution or concentration. $0.01 USDC per call.",
          "nft", ["nfts", "accounts", "rpc"], "nft-accounts")
async def nft_accounts(mint: str):
    if not _is_sol_address(mint):
        return _err_addr("mint")
    res = await _rpc("getTokenLargestAccounts", [mint])
    if _is_error(res):
        return res
    value = (res or {}).get("value") or []
    rows = [{"account": a.get("address"), "amount": a.get("uiAmount"),
             "amount_raw": a.get("amount")} for a in value
            if (_fnum(a.get("amount")) or 0) > 0]
    return {"mint": mint, "accounts": rows, "count": len(rows), "network": "solana"}


# ===== UTILITIES (pure/local + light RPC) =====

@endpoint("/utils/convert/lamports/{amount}", "$0.01",
          "Convert lamports to SOL (and USD at the live price). Use when a value is in lamports and a workflow needs it expressed in SOL (and USD. $0.01 USDC per call.",
          "utils", ["utils", "convert", "lamports"], "utils-convert-lamports")
async def utils_convert_lamports(amount: int):
    sol = _sol(amount)
    price = await _sol_price_usd()
    return {"lamports": amount, "sol": sol,
            "usd": _round(sol * price, 4) if price else None, "network": "solana"}


@endpoint("/utils/convert/sol/{amount}", "$0.01",
          "Convert a SOL amount to lamports and USD at the live price. Use when a value is in a SOL amount and a workflow needs it expressed in lamports and USD. $0.01 USDC per call.",
          "utils", ["utils", "convert", "sol"], "utils-convert-sol")
async def utils_convert_sol(amount: float):
    price = await _sol_price_usd()
    return {"sol": amount, "lamports": int(amount * LAMPORTS_PER_SOL),
            "usd": _round(amount * price, 4) if price else None, "network": "solana"}


@endpoint("/utils/convert/usd-sol/{amount}", "$0.01",
          "Convert a USD amount to SOL at the live Jupiter price. Use when a value is in a USD amount and a workflow needs it expressed in SOL. $0.01 USDC per call.",
          "utils", ["utils", "convert", "usd"], "utils-convert-usd-sol")
async def utils_convert_usd_sol(amount: float):
    price = await _sol_price_usd()
    if not price:
        return {"error": "SOL price unavailable"}
    return {"usd": amount, "sol_price_usd": _round(price, 4),
            "sol": _round(amount / price, 8), "network": "solana"}


@endpoint("/utils/convert/sol-usd/{amount}", "$0.01",
          "Convert a SOL amount to USD at the live Jupiter price. Use when a value is in a SOL amount and a workflow needs it expressed in uSD. $0.01 USDC per call.",
          "utils", ["utils", "convert", "usd"], "utils-convert-sol-usd")
async def utils_convert_sol_usd(amount: float):
    price = await _sol_price_usd()
    if not price:
        return {"error": "SOL price unavailable"}
    return {"sol": amount, "sol_price_usd": _round(price, 4),
            "usd": _round(amount * price, 4), "network": "solana"}


@endpoint("/utils/address/{address}/validate", "$0.01",
          "Validate a Solana address: base58 format, 32-byte length, and whether it is on the ed25519 curve (off-curve means a PDA). Use when checking an address or identifier’s format before using it in a lookup or workflow. $0.01 USDC per call.",
          "utils", ["utils", "address", "validate"], "utils-address-validate")
async def utils_address_validate(address: str):
    valid = _is_sol_address(address)
    on_curve = _on_curve(address) if valid else None
    return {
        "address": address,
        "valid": valid,
        "on_curve": on_curve,
        "is_program_derived_address": (on_curve is False) if valid else None,
        "network": "solana",
    }


@endpoint("/utils/address/{address}/type", "$0.01",
          "Classify one Solana address by its owner program: wallet, mint, token account, stake account, vote account, program or unknown. Use when identifying what kind of account an address represents before choosing a follow-up lookup. $0.01 USDC per call.",
          "utils", ["utils", "address", "type"], "utils-address-type")
async def utils_address_type(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    res = await _rpc("getAccountInfo", [address, {"encoding": "jsonParsed"}])
    if _is_error(res):
        return res
    value = (res or {}).get("value")
    if not value:
        return {"address": address, "exists": False, "type": "unfunded wallet (no account)",
                "network": "solana"}
    owner = value.get("owner")
    data = value.get("data")
    # jsonParsed falls back to the [data, "base64"] list form for
    # accounts it cannot parse (e.g. empty system accounts).
    parsed = (data.get("parsed") or {}) if isinstance(data, dict) else {}
    ptype = parsed.get("type")
    if value.get("executable"):
        kind = "program"
    elif owner == SYSTEM_PROGRAM:
        kind = "wallet (system account)"
    elif owner in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM) and ptype == "mint":
        kind = "token mint"
    elif owner in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM) and ptype == "account":
        kind = "token account"
    elif owner == STAKE_PROGRAM:
        kind = "stake account"
    elif owner == VOTE_PROGRAM:
        kind = "vote account"
    else:
        kind = "program-owned account"
    return {
        "address": address,
        "exists": True,
        "type": kind,
        "parsed_type": ptype,
        "owner_program": owner,
        "executable": value.get("executable"),
        "lamports": value.get("lamports"),
        "network": "solana",
    }


@endpoint("/utils/slot/time/{slot}", "$0.01",
          "Estimated wall-clock time of one slot: exact getBlockTime when the node has it, otherwise an estimate from average slot duration. Use when translating between a slot and its estimated wall-clock time for reporting or scheduling. $0.01 USDC per call.",
          "utils", ["utils", "slot", "time"], "utils-slot-time")
async def utils_slot_time(slot: int):
    t = await _rpc("getBlockTime", [slot])
    if not _is_error(t) and t is not None:
        return {"slot": slot, "unix_time": t, "estimated": False, "network": "solana"}
    current = await _rpc("getSlot", [{"commitment": "finalized"}])
    if _is_error(current):
        return current
    samples = await _rpc("getRecentPerformanceSamples", [12])
    slot_secs = 0.4
    if not _is_error(samples) and samples:
        tot_slots = sum(s.get("numSlots") or 0 for s in samples)
        tot_secs = sum(s.get("samplePeriodSecs") or 0 for s in samples)
        if tot_slots and tot_secs:
            slot_secs = tot_secs / tot_slots
    est = int(time.time() + (slot - current) * slot_secs)
    return {"slot": slot, "unix_time": est, "estimated": True,
            "avg_slot_seconds": _round(slot_secs, 4), "network": "solana"}


@endpoint("/utils/time/slot/{timestamp}", "$0.01",
          "Estimated slot at a given Unix timestamp, extrapolated from the current slot and average slot duration. Use when translating between a slot and its estimated wall-clock time for reporting or scheduling. $0.01 USDC per call.",
          "utils", ["utils", "time", "slot"], "utils-time-slot")
async def utils_time_slot(timestamp: int):
    current = await _rpc("getSlot", [{"commitment": "finalized"}])
    if _is_error(current):
        return current
    samples = await _rpc("getRecentPerformanceSamples", [12])
    slot_secs = 0.4
    if not _is_error(samples) and samples:
        tot_slots = sum(s.get("numSlots") or 0 for s in samples)
        tot_secs = sum(s.get("samplePeriodSecs") or 0 for s in samples)
        if tot_slots and tot_secs:
            slot_secs = tot_secs / tot_slots
    est_slot = int(current + (timestamp - time.time()) / slot_secs)
    return {"timestamp": timestamp, "estimated_slot": est_slot,
            "current_slot": current, "avg_slot_seconds": _round(slot_secs, 4),
            "network": "solana"}


@endpoint("/utils/epoch/{epoch}/slots", "$0.01",
          "Slot range of one Solana epoch from the epoch schedule: first slot, last slot, and estimated start/end times. Use when finding the slot range and estimated timing of a specific epoch. $0.01 USDC per call.",
          "utils", ["utils", "epoch", "slots"], "utils-epoch-slots")
async def utils_epoch_slots(epoch: int):
    sched = await _rpc("getEpochSchedule", [])
    if _is_error(sched):
        return sched
    slots_per_epoch = sched.get("slotsPerEpoch") or 432000
    first_normal_slot = sched.get("firstNormalSlot") or 0
    first_normal_epoch = sched.get("firstNormalEpoch") or 0
    if epoch < first_normal_epoch:
        return {"error": "epoch is in the warmup period; schedule math differs",
                "epoch": epoch, "first_normal_epoch": first_normal_epoch}
    first_slot = first_normal_slot + (epoch - first_normal_epoch) * slots_per_epoch
    last_slot = first_slot + slots_per_epoch - 1
    info = await _rpc("getEpochInfo", [])
    est_start = est_end = None
    if not _is_error(info):
        samples = await _rpc("getRecentPerformanceSamples", [12])
        slot_secs = 0.4
        if not _is_error(samples) and samples:
            tot_slots = sum(s.get("numSlots") or 0 for s in samples)
            tot_secs = sum(s.get("samplePeriodSecs") or 0 for s in samples)
            if tot_slots and tot_secs:
                slot_secs = tot_secs / tot_slots
        now = time.time()
        current_slot = info.get("absoluteSlot")
        if current_slot:
            est_start = int(now + (first_slot - current_slot) * slot_secs)
            est_end = int(now + (last_slot - current_slot) * slot_secs)
    return {
        "epoch": epoch,
        "first_slot": first_slot,
        "last_slot": last_slot,
        "slots_in_epoch": slots_per_epoch,
        "estimated_start_unix": est_start,
        "estimated_end_unix": est_end,
        "network": "solana",
    }


@endpoint("/utils/fees/priority", "$0.01",
          "Current priority-fee estimate for a simple Solana transfer: median network prioritization fee plus the 5,000-lamport base fee. Use when budgeting the current network cost of a transfer before preparing it. $0.01 USDC per call.",
          "utils", ["utils", "fees", "estimate"], "utils-fees-priority")
async def utils_fees_priority():
    fees = await _rpc("getRecentPrioritizationFees", [])
    if _is_error(fees):
        return fees
    vals = sorted(f.get("prioritizationFee") or 0 for f in (fees or []))
    if not vals:
        return {"error": "no prioritization fee data returned"}
    median = vals[len(vals) // 2]
    # A simple transfer uses ~200k compute-unit limit in most wallets;
    # priority fee total = median micro-lamports/CU * CU / 1e6 lamports.
    assumed_cu = 200_000
    priority_lamports = median * assumed_cu / 1_000_000
    base_fee = 5000
    total = base_fee + priority_lamports
    price = await _sol_price_usd()
    return {
        "median_priority_micro_lamports_per_cu": median,
        "assumed_compute_units": assumed_cu,
        "base_fee_lamports": base_fee,
        "priority_fee_lamports": _round(priority_lamports, 2),
        "estimated_total_lamports": _round(total, 2),
        "estimated_total_sol": _round(_sol(total), 9),
        "estimated_total_usd": _round(_sol(total) * price, 6) if price else None,
        "network": "solana",
    }



# ===== PREMIUM (deep-dive composites, $0.10-$0.25) =====
# Added Dec 5, 2026: the 10-endpoint premium tier mirroring the Base
# service's premium set, rebuilt Solana-native. Each route composes
# several of the sources the standard endpoints use (Solana RPC,
# Jupiter, Dexscreener, GeckoTerminal, DeFiLlama, CoinGecko,
# Alternative.me) into one deep answer — full exact values, never the
# rounded summaries the free MCP tools serve. All amounts/prices are
# the live upstream values at call time; nothing here is stubbed.

def _pair_windows(p):
    """Buy/sell counts and buy share per window from one Dexscreener
    pair's txns table, with the pair's total volume per window."""
    txns = p.get("txns") or {}
    vol = p.get("volume") or {}
    out = {}
    for w in ("m5", "h1", "h6", "h24"):
        t = txns.get(w) or {}
        buys = t.get("buys") or 0
        sells = t.get("sells") or 0
        total = buys + sells
        out[w] = {
            "buys": buys,
            "sells": sells,
            "buy_share_percent": round(100.0 * buys / total, 2) if total else None,
            "volume_usd": _round(_fnum(vol.get(w)), 2),
        }
    return out


def _age_seconds(iso_ts):
    """Seconds between an ISO-8601 timestamp and now (None-safe)."""
    if not iso_ts:
        return None
    from datetime import datetime
    try:
        dt = datetime.fromisoformat(str(iso_ts).replace("Z", "+00:00"))
        return int(time.time() - dt.timestamp())
    except Exception:
        return None


async def _token_market_profile(mint):
    """Compact exact market profile of one mint, for premium
    composites: Jupiter price, on-chain supply, computed market cap,
    and base-asset DEX aggregates. Missing sources degrade to None
    fields rather than failing the whole profile."""
    prices = await _jupiter_prices([mint])
    entry = None
    if isinstance(prices, dict) and not _is_error(prices):
        entry = prices.get(mint)
    price = _fnum(entry.get("usdPrice")) if isinstance(entry, dict) else None
    supply = None
    decimals = None
    supply_res = await _rpc("getTokenSupply", [mint])
    if not _is_error(supply_res):
        sv = (supply_res or {}).get("value") or {}
        supply = sv.get("uiAmount")
        decimals = sv.get("decimals")
    pairs = await _ds_base_pairs(mint)
    pair_count = 0
    total_liq = total_vol = None
    best = None
    fdv = None
    symbol = None
    if not _is_error(pairs):
        pair_count = len(pairs)
        total_liq = _round(
            sum(_fnum((p.get("liquidity") or {}).get("usd")) or 0 for p in pairs), 2)
        total_vol = _round(
            sum(_fnum((p.get("volume") or {}).get("h24")) or 0 for p in pairs), 2)
        best = _best_pair(pairs)
        if best:
            fdv = _round(_fnum(best.get("fdv")), 2)
            symbol = (best.get("baseToken") or {}).get("symbol")
    return {
        "mint": mint,
        "symbol": symbol,
        "decimals": decimals,
        "supply": supply,
        "price_usd": _round(price, 10),
        "price_change_24h_percent": _round(
            _fnum(entry.get("priceChange24h")), 4) if isinstance(entry, dict) else None,
        "market_cap_usd": _round(price * supply, 2) if price and supply else None,
        "fdv_usd": fdv,
        "dex_pair_count": pair_count,
        "dex_total_liquidity_usd": total_liq,
        "dex_volume_24h_usd": total_vol,
        "best_pair": best.get("pairAddress") if best else None,
        "best_pair_dex": best.get("dexId") if best else None,
    }


@endpoint("/premium/token-deep-dive/{token}", "$0.25",
          "Premium deep dive on one Solana token: mint metadata and supply, Jupiter price, DEX pair liquidity/volume/flow, holder concentration and risk flags in one call. Use when a complete token deep dive is needed in one response instead of assembling the component data from separate endpoints. $0.25 USDC per call.",
          "premium", ["premium", "token", "deep-dive", "risk"], "premium-token-deep-dive")
async def premium_token_deep_dive(token: str):
    if not _is_sol_address(token):
        return _err_addr("token")
    mint_res = await _mint_info(token)
    if _is_error(mint_res):
        return mint_res
    info = mint_res["info"]
    decimals = info.get("decimals")
    supply_raw = _fnum(info.get("supply"))
    supply = (supply_raw / (10 ** decimals)
              if supply_raw is not None and decimals is not None else None)
    prices = await _jupiter_prices([token])
    entry = None
    if isinstance(prices, dict) and not _is_error(prices):
        entry = prices.get(token)
    price = _fnum(entry.get("usdPrice")) if isinstance(entry, dict) else None
    meta = None
    results = await _jupiter_search(token)
    if isinstance(results, list):
        exact = next((t for t in results if t.get("id") == token), None)
        if exact:
            meta = _jupiter_token_trim(exact)
    pairs = await _ds_base_pairs(token)
    if _is_error(pairs):
        pairs = []
    total_liq = sum(_fnum((p.get("liquidity") or {}).get("usd")) or 0 for p in pairs)
    total_vol = sum(_fnum((p.get("volume") or {}).get("h24")) or 0 for p in pairs)
    best = _best_pair(pairs)
    best_out = None
    if best:
        best_out = _trim_pair(best)
        best_out["txns"] = best.get("txns")
        best_out["volume"] = best.get("volume")
        best_out["price_change"] = best.get("priceChange")
    holders = None
    top1 = top10 = None
    largest = await _rpc("getTokenLargestAccounts", [token])
    if not _is_error(largest):
        value = (largest or {}).get("value") or []
        amounts = [_fnum(a.get("amount")) or 0 for a in value]
        def share(n):
            if not supply_raw:
                return None
            return round(100.0 * sum(amounts[:n]) / supply_raw, 4)
        top1, top10 = share(1), share(10)
        holders = {
            "accounts_sampled": len(amounts),
            "top_1_share_percent": top1,
            "top_5_share_percent": share(5),
            "top_10_share_percent": top10,
            "top_20_share_percent": share(20),
            "largest_accounts": [
                {"account": a.get("address"), "amount": a.get("uiAmount"),
                 "share_percent": round(100.0 * (_fnum(a.get("amount")) or 0) / supply_raw, 4)
                 if supply_raw else None}
                for a in value[:10]
            ],
        }
    flags = []
    if info.get("mintAuthority"):
        flags.append("mint_authority_active")
    if info.get("freezeAuthority"):
        flags.append("freeze_authority_active")
    if top1 is not None and top1 > 25:
        flags.append("top_holder_over_25_percent")
    if top10 is not None and top10 > 60:
        flags.append("top_10_holders_over_60_percent")
    if not pairs:
        flags.append("no_dex_pairs")
    else:
        if total_liq < 10000:
            flags.append("low_dex_liquidity_under_10k_usd")
        if total_vol < 1000:
            flags.append("thin_24h_volume_under_1k_usd")
    if meta is None:
        flags.append("no_jupiter_metadata")
    elif not meta.get("is_verified"):
        flags.append("not_verified_on_jupiter")
    return {
        "mint": token,
        "name": meta.get("name") if meta else None,
        "symbol": meta.get("symbol") if meta else (
            (best.get("baseToken") or {}).get("symbol") if best else None),
        "decimals": decimals,
        "supply": supply,
        "supply_raw": info.get("supply"),
        "mint_authority": info.get("mintAuthority"),
        "freeze_authority": info.get("freezeAuthority"),
        "is_initialized": info.get("isInitialized"),
        "token_program": mint_res.get("owner_program"),
        "price_usd": _round(price, 10),
        "price_change_24h_percent": _round(
            _fnum(entry.get("priceChange24h")), 4) if isinstance(entry, dict) else None,
        "jupiter_liquidity_usd": _round(
            _fnum(entry.get("liquidity")), 2) if isinstance(entry, dict) else None,
        "market_cap_usd": _round(price * supply, 2) if price and supply else None,
        "fdv_usd": meta.get("fdv") if meta else (
            _round(_fnum(best.get("fdv")), 2) if best else None),
        "holder_count": meta.get("holder_count") if meta else None,
        "organic_score": meta.get("organic_score") if meta else None,
        "is_verified": meta.get("is_verified") if meta else None,
        "dex": {
            "pair_count": len(pairs),
            "total_liquidity_usd": _round(total_liq, 2),
            "total_volume_24h_usd": _round(total_vol, 2),
            "best_pair": best_out,
        },
        "holders": holders,
        "risk_flags": flags,
        "network": "solana",
    }


@endpoint("/premium/wallet-intelligence/{address}", "$0.25",
          "Premium intelligence on one Solana wallet: full portfolio in exact USD, signature-history activity stats, stake position and on-chain account state in one call. Use when a complete wallet intelligence is needed in one response instead of assembling the component data from separate endpoints. $0.25 USDC per call.",
          "premium", ["premium", "wallet", "intelligence", "portfolio"], "premium-wallet-intelligence")
async def premium_wallet_intelligence(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    acct_res = await _rpc("getAccountInfo", [address, {"encoding": "base64"}])
    if _is_error(acct_res):
        return acct_res
    value = (acct_res or {}).get("value")
    account = {"exists": bool(value)}
    if value:
        data = value.get("data") or ["", ""]
        try:
            data_len = len(base64.b64decode(data[0])) if data and data[0] else 0
        except Exception:
            data_len = None
        account.update({
            "lamports": value.get("lamports"),
            "sol": _round(_sol(value.get("lamports")), 9),
            "owner_program": value.get("owner"),
            "executable": value.get("executable"),
            "rent_epoch": value.get("rentEpoch"),
            "data_bytes": data_len,
        })
    portfolio = await wallet_portfolio(address)
    if _is_error(portfolio):
        return portfolio
    holdings = portfolio.get("holdings") or []
    portfolio_out = {
        "sol_balance": portfolio.get("sol_balance"),
        "sol_price_usd": portfolio.get("sol_price_usd"),
        "sol_value_usd": portfolio.get("sol_value_usd"),
        "tokens_value_usd": portfolio.get("tokens_value_usd"),
        "total_value_usd": portfolio.get("total_value_usd"),
        "priced_holdings": portfolio.get("priced_holdings"),
        "unpriced_holdings": portfolio.get("unpriced_holdings"),
        "largest_holding": holdings[0] if holdings else None,
        "holdings": holdings[:15],
    }
    sigs = await _rpc("getSignaturesForAddress", [address, {"limit": 100}])
    activity = None
    if not _is_error(sigs):
        sigs = sigs or []
        times = [s.get("blockTime") for s in sigs if s.get("blockTime")]
        per_day = {}
        for t in times:
            day = time.strftime("%Y-%m-%d", time.gmtime(t))
            per_day[day] = per_day.get(day, 0) + 1
        busiest = max(per_day.items(), key=lambda kv: kv[1]) if per_day else None
        failed = sum(1 for s in sigs if s.get("err"))
        activity = {
            "sampled_transactions": len(sigs),
            "successful": len(sigs) - failed,
            "failed": failed,
            "success_rate_percent": round(
                100.0 * (len(sigs) - failed) / len(sigs), 2) if sigs else None,
            "first_in_window_unix": min(times) if times else None,
            "last_in_window_unix": max(times) if times else None,
            "active_days_in_window": len(per_day),
            "busiest_day": {"date": busiest[0], "transactions": busiest[1]} if busiest else None,
        }
    stake_rows = await _stake_accounts_for(address)
    stake = None
    if not _is_error(stake_rows):
        total_delegated = sum(r.get("delegated_stake_sol") or 0 for r in stake_rows)
        sol_price = portfolio.get("sol_price_usd")
        stake = {
            "accounts": len(stake_rows),
            "total_delegated_sol": _round(total_delegated, 6),
            "total_delegated_usd": _round(total_delegated * sol_price, 2) if sol_price else None,
            "total_account_balance_sol": _round(
                sum(_sol(r.get("lamports")) or 0 for r in stake_rows), 6),
            "accounts_detail": stake_rows[:10],
        }
    return {
        "address": address,
        "account": account,
        "portfolio": portfolio_out,
        "activity": activity,
        "stake": stake,
        "network": "solana",
    }


@endpoint("/premium/wallet-token-audit/{address}", "$0.20",
          "Premium audit of one wallet's token holdings: every holding crossed with its mint's DEX liquidity and mint/freeze authority flags. Use when a complete wallet token audit is needed in one response instead of assembling the component data from separate endpoints. $0.20 USDC per call.",
          "premium", ["premium", "wallet", "audit", "risk"], "premium-wallet-token-audit")
async def premium_wallet_token_audit(address: str):
    if not _is_sol_address(address):
        return _err_addr()
    accounts = await _wallet_token_accounts(address)
    if _is_error(accounts):
        return accounts
    nonzero = [a for a in accounts if (a.get("amount") or 0) > 0]
    nonzero.sort(key=lambda a: -(a.get("amount") or 0))
    by_mint = {}
    for a in nonzero:
        mint = a.get("mint")
        if not mint:
            continue
        slot = by_mint.setdefault(mint, {"amount": 0.0, "decimals": a.get("decimals"),
                                        "accounts": 0})
        slot["amount"] += a.get("amount") or 0
        slot["accounts"] += 1
    mints = list(by_mint)[:20]
    truncated = len(by_mint) - len(mints)
    prices = {}
    for i in range(0, len(mints), 30):
        chunk = await _jupiter_prices(mints[i:i + 30])
        if isinstance(chunk, dict) and not _is_error(chunk):
            prices.update(chunk)
    authorities = {}
    if mints:
        multi = await _rpc("getMultipleAccounts", [mints, {"encoding": "jsonParsed"}])
        if not _is_error(multi):
            values = (multi or {}).get("value") or []
            for mint, val in zip(mints, values):
                parsed = ((val or {}).get("data") or {}).get("parsed") or {}
                if parsed.get("type") == "mint":
                    minfo = parsed.get("info") or {}
                    authorities[mint] = {
                        "mint_authority": minfo.get("mintAuthority"),
                        "freeze_authority": minfo.get("freezeAuthority"),
                    }
    holdings = []
    total_value = 0.0
    flagged_authority = 0
    illiquid = 0
    for mint in mints:
        slot = by_mint[mint]
        entry = prices.get(mint) or {}
        price = _fnum(entry.get("usdPrice")) if isinstance(entry, dict) else None
        value = slot["amount"] * price if price is not None else None
        if value is not None:
            total_value += value
        pairs = await _ds_base_pairs(mint)
        if _is_error(pairs):
            pair_count, dex_liq = None, None
        else:
            pair_count = len(pairs)
            dex_liq = _round(
                sum(_fnum((p.get("liquidity") or {}).get("usd")) or 0 for p in pairs), 2)
        auth = authorities.get(mint) or {}
        mint_auth = auth.get("mint_authority")
        freeze_auth = auth.get("freeze_authority")
        flags = []
        if mint_auth:
            flags.append("mint_authority_active")
            flagged_authority += 1
        if freeze_auth:
            flags.append("freeze_authority_active")
        if dex_liq is not None:
            if dex_liq == 0:
                flags.append("no_dex_liquidity")
                illiquid += 1
            elif dex_liq < 1000:
                flags.append("low_dex_liquidity_under_1k_usd")
                illiquid += 1
        holdings.append({
            "mint": mint,
            "amount": slot["amount"],
            "decimals": slot["decimals"],
            "token_accounts": slot["accounts"],
            "price_usd": _round(price, 10),
            "value_usd": _round(value, 2),
            "dex_pair_count": pair_count,
            "dex_liquidity_usd": dex_liq,
            "mint_authority_active": bool(mint_auth),
            "freeze_authority_active": bool(freeze_auth),
            "risk_flags": flags,
        })
    holdings.sort(key=lambda h: -(h["value_usd"] or 0))
    return {
        "address": address,
        "holdings": holdings,
        "holdings_count": len(holdings),
        "holdings_truncated": truncated if truncated > 0 else 0,
        "total_value_usd": _round(total_value, 2),
        "holdings_with_active_mint_authority": flagged_authority,
        "illiquid_holdings": illiquid,
        "network": "solana",
    }


@endpoint("/premium/new-token-radar", "$0.20",
          "Premium radar of the newest Solana pools (GeckoTerminal, two pages): age, liquidity, volume and FDV for every fresh pool. Use when a complete new token radar is needed in one response instead of assembling the component data from separate endpoints. $0.20 USDC per call.",
          "premium", ["premium", "dex", "new", "radar"], "premium-new-token-radar")
async def premium_new_token_radar():
    pools = []
    for page in (1, 2):
        data = await _gt(f"/networks/solana/new_pools?page={page}")
        if _is_error(data):
            if page == 1:
                return data
            break
        pools.extend(data.get("data") or [])
    rows = []
    for p in pools:
        row = _gt_pool_trim(p)
        row["age_seconds"] = _age_seconds(row.get("created_at"))
        rows.append(row)
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return {"pools": rows[:20], "count": len(rows), "network": "solana"}


@endpoint("/premium/token-flow/{token}", "$0.15",
          "Premium order flow for one Solana token: exact buy/sell counts and buy-share percent across ALL its base-asset pairs in the 5m, 1h, 6h and 24h windows. Use when a complete token flow report is needed in one response instead of assembling the component data from separate endpoints. $0.15 USDC per call.",
          "premium", ["premium", "token", "flow", "order-flow"], "premium-token-flow")
async def premium_token_flow(token: str):
    if not _is_sol_address(token):
        return _err_addr("token")
    pairs = await _ds_base_pairs(token)
    if _is_error(pairs):
        return pairs
    if not pairs:
        return {"error": "token is not the base asset of any Solana pair", "mint": token}
    windows = {}
    for w in ("m5", "h1", "h6", "h24"):
        buys = sells = 0
        volume = 0.0
        for p in pairs:
            t = (p.get("txns") or {}).get(w) or {}
            buys += t.get("buys") or 0
            sells += t.get("sells") or 0
            volume += _fnum((p.get("volume") or {}).get(w)) or 0
        total = buys + sells
        windows[w] = {
            "buys": buys,
            "sells": sells,
            "buy_share_percent": round(100.0 * buys / total, 2) if total else None,
            "volume_usd": _round(volume, 2),
        }
    ranked = sorted(pairs, key=lambda p: -(_fnum((p.get("liquidity") or {}).get("usd")) or 0))
    top = []
    for p in ranked[:5]:
        row = _trim_pair(p)
        row["windows"] = _pair_windows(p)
        top.append(row)
    return {
        "mint": token,
        "pair_count": len(pairs),
        "windows": windows,
        "top_pairs": top,
        "network": "solana",
    }


@endpoint("/premium/pair-analysis/{pair}", "$0.15",
          "Premium full analysis of one Solana pair: price, reserves, volume and buy/sell flow in every window, age, profile links and the GeckoTerminal cross-check. Use when a complete pair analysis report is needed in one response instead of assembling the component data from separate endpoints. $0.15 USDC per call.",
          "premium", ["premium", "dex", "pair", "analysis"], "premium-pair-analysis")
async def premium_pair_analysis(pair: str):
    if not _is_sol_address(pair):
        return _err_addr("pair address")
    data = await _get_json(f"{DEXSCREENER}/latest/dex/pairs/solana/{pair}")
    if _is_error(data):
        return data
    pairs = data.get("pairs") if isinstance(data, dict) else None
    if not pairs:
        return {"error": "pair not found on Solana", "pair": pair}
    p = pairs[0]
    liq = p.get("liquidity") or {}
    created = p.get("pairCreatedAt")
    gt_out = None
    gt = await _gt(f"/networks/solana/pools/{pair}")
    if not _is_error(gt) and isinstance(gt, dict) and gt.get("data"):
        gt_out = _gt_pool_trim(gt["data"])
    info = p.get("info") or {}
    out = {
        "pair": pair,
        "dex": p.get("dexId"),
        "url": p.get("url"),
        "base_token": {"symbol": (p.get("baseToken") or {}).get("symbol"),
                       "address": (p.get("baseToken") or {}).get("address"),
                       "name": (p.get("baseToken") or {}).get("name")},
        "quote_token": {"symbol": (p.get("quoteToken") or {}).get("symbol"),
                        "address": (p.get("quoteToken") or {}).get("address"),
                        "name": (p.get("quoteToken") or {}).get("name")},
        "price_usd": p.get("priceUsd"),
        "price_native": p.get("priceNative"),
        "liquidity_usd": liq.get("usd"),
        "reserve_base": liq.get("base"),
        "reserve_quote": liq.get("quote"),
        "volume": p.get("volume"),
        "txns": p.get("txns"),
        "flow": _pair_windows(p),
        "price_change": p.get("priceChange"),
        "market_cap": p.get("marketCap"),
        "fdv": p.get("fdv"),
        "pair_created_at_ms": created,
        "age_seconds": int(time.time()) - int(created / 1000) if created else None,
        "info": {"websites": info.get("websites"), "socials": info.get("socials"),
                 "image_url": info.get("imageUrl")},
        "geckoterminal": gt_out,
        "network": "solana",
    }
    rej = _stablecoin_sanity(
        (p.get("baseToken") or {}).get("address"), p.get("priceUsd"))
    if rej:
        out["price_usd"] = None
        out["price_sanity"] = "rejected_out_of_band"
        out["stablecoin_symbol"] = rej["symbol"]
        out["rejected_price_usd"] = rej["rejected_price_usd"]
        out["sanity_band_usd"] = rej["sanity_band_usd"]
    return out


@endpoint("/premium/solana-yields", "$0.15",
          "Premium Solana yield board: top pools by exact APY and by TVL (DeFiLlama yields, $10k minimum TVL) with aggregate stats. Use when a complete Solana yield report is needed in one response instead of assembling the component data from separate endpoints. $0.15 USDC per call.",
          "premium", ["premium", "defi", "yields", "apy"], "premium-solana-yields")
async def premium_solana_yields():
    pools = await _solana_yield_pools()
    if _is_error(pools):
        return pools
    rows = [p for p in pools if (_fnum(p.get("tvlUsd")) or 0) >= 10000
            and _fnum(p.get("apy")) is not None]
    by_apy = sorted(rows, key=lambda p: -(p.get("apy") or 0))
    by_tvl = sorted(rows, key=lambda p: -(p.get("tvlUsd") or 0))
    apys = sorted(p["apy"] for p in rows)
    return {
        "top_by_apy": [_trim_yield_pool(p) for p in by_apy[:20]],
        "top_by_tvl": [_trim_yield_pool(p) for p in by_tvl[:10]],
        "pool_count": len(rows),
        "total_tvl_usd": _round(sum(p.get("tvlUsd") or 0 for p in rows), 2),
        "median_apy": _round(apys[len(apys) // 2], 4) if apys else None,
        "best_apy": _round(apys[-1], 4) if apys else None,
        "network": "solana",
    }


@endpoint("/premium/market-snapshot", "$0.10",
          "Premium exact market snapshot: SOL price, Solana TVL, Solana DEX volume, the numeric Fear & Greed index and CoinGecko trending coins in one call. Use when a complete market snapshot is needed in one response instead of assembling the component data from separate endpoints. $0.10 USDC per call.",
          "premium", ["premium", "market", "snapshot", "sentiment"], "premium-market-snapshot")
async def premium_market_snapshot():
    prices = await _jupiter_prices([WSOL])
    sol_entry = None
    if isinstance(prices, dict) and not _is_error(prices):
        sol_entry = prices.get(WSOL)
    chains = await _llama_chains()
    tvl = None
    if not _is_error(chains) and isinstance(chains, list):
        solana = next((c for c in chains if c.get("name") == "Solana"), None)
        if solana:
            tvl = _round(_fnum(solana.get("tvl")), 2)
    dex = await _get_json(f"{LLAMA}/overview/dexs/Solana",
                          params={"excludeTotalDataChart": "true",
                                  "excludeTotalDataChartBreakdown": "true"}, ttl=120)
    fng = await _get_json(f"{FNG}/fng/", params={"limit": 1}, ttl=120)
    fng_out = None
    if not _is_error(fng) and isinstance(fng, dict) and fng.get("data"):
        r = fng["data"][0]
        fng_out = {"value": int(r["value"]),
                   "classification": r.get("value_classification"),
                   "timestamp": int(r["timestamp"])}
    trending_data = await _get_json(f"{COINGECKO}/search/trending", ttl=120)
    trending = []
    if not _is_error(trending_data) and isinstance(trending_data, dict):
        for entry in (trending_data.get("coins") or [])[:10]:
            item = entry.get("item") or {}
            trending.append({
                "id": item.get("id"),
                "name": item.get("name"),
                "symbol": (item.get("symbol") or "").upper(),
                "market_cap_rank": item.get("market_cap_rank"),
                "price_btc": item.get("price_btc"),
            })
    return {
        "sol": {
            "price_usd": _round(_fnum(sol_entry.get("usdPrice")), 6)
            if isinstance(sol_entry, dict) else None,
            "price_change_24h_percent": _round(_fnum(sol_entry.get("priceChange24h")), 4)
            if isinstance(sol_entry, dict) else None,
            "liquidity_usd": _round(_fnum(sol_entry.get("liquidity")), 2)
            if isinstance(sol_entry, dict) else None,
        },
        "solana_tvl_usd": tvl,
        "solana_dex_volume_24h_usd": _round(_fnum(dex.get("total24h")), 2)
        if not _is_error(dex) else None,
        "solana_dex_volume_7d_usd": _round(_fnum(dex.get("total7d")), 2)
        if not _is_error(dex) else None,
        "fear_greed": fng_out,
        "trending": trending,
        "as_of_index": {
            "sol": "live at call time",
            "solana_tvl_usd": "live at call time",
            "solana_dex_volume_24h_usd": "trailing 24h ending at call time",
            "solana_dex_volume_7d_usd": "trailing 7d ending at call time",
            "fear_greed": "daily index; see fear_greed.timestamp",
            "trending": "live at call time",
        },
        "window": {"kind": "point_in_time_snapshot_with_trailing_volumes",
                   "dex_volume_windows": ["24h", "7d"],
                   "note": "volume counts carry their trailing "
                           "window in the field name and end at "
                           "call time; do not compare 24h and 7d "
                           "figures as like denominators"},
        "network": "solana",
    }


@endpoint("/premium/token-compare/{token_a}/{token_b}", "$0.10",
          "Premium head-to-head of two Solana tokens: exact price, market cap, liquidity and volume for both, with A-per-B ratios. Use when a complete token comparison is needed in one response instead of assembling the component data from separate endpoints. $0.10 USDC per call.",
          "premium", ["premium", "token", "compare"], "premium-token-compare")
async def premium_token_compare(token_a: str, token_b: str):
    if not _is_sol_address(token_a):
        return _err_addr("token_a")
    if not _is_sol_address(token_b):
        return _err_addr("token_b")
    prof_a = await _token_market_profile(token_a)
    prof_b = await _token_market_profile(token_b)
    def ratio(x, y):
        if x and y:
            return round(x / y, 6)
        return None
    return {
        "token_a": prof_a,
        "token_b": prof_b,
        "ratios": {
            "price_a_per_b": ratio(prof_a.get("price_usd"), prof_b.get("price_usd")),
            "market_cap_a_per_b": ratio(prof_a.get("market_cap_usd"), prof_b.get("market_cap_usd")),
            "liquidity_a_per_b": ratio(prof_a.get("dex_total_liquidity_usd"),
                                       prof_b.get("dex_total_liquidity_usd")),
            "volume_24h_a_per_b": ratio(prof_a.get("dex_volume_24h_usd"),
                                        prof_b.get("dex_volume_24h_usd")),
        },
        "network": "solana",
    }


@endpoint("/premium/liquidity-map/{token}", "$0.10",
          "Premium liquidity map for one Solana token: every base-asset pair ranked by exact liquidity with each pair's share of the total. Use when a complete liquidity map is needed in one response instead of assembling the component data from separate endpoints. $0.10 USDC per call.",
          "premium", ["premium", "token", "liquidity", "dex"], "premium-liquidity-map")
async def premium_liquidity_map(token: str):
    if not _is_sol_address(token):
        return _err_addr("token")
    pairs = await _ds_base_pairs(token)
    if _is_error(pairs):
        return pairs
    if not pairs:
        return {"error": "token is not the base asset of any Solana pair", "mint": token}
    total = sum(_fnum((p.get("liquidity") or {}).get("usd")) or 0 for p in pairs)
    ranked = sorted(pairs, key=lambda p: -(_fnum((p.get("liquidity") or {}).get("usd")) or 0))
    rows = []
    for p in ranked[:30]:
        row = _trim_pair(p)
        liq = _fnum((p.get("liquidity") or {}).get("usd")) or 0
        row["share_of_total_percent"] = round(100.0 * liq / total, 2) if total else None
        row["txns_24h"] = (p.get("txns") or {}).get("h24")
        rows.append(row)
    return {
        "mint": token,
        "total_liquidity_usd": _round(total, 2),
        "pair_count": len(pairs),
        "pairs": rows,
        "network": "solana",
    }



# ===== PORTED FROM BASE (Dec 21, 2026, Alex approved) =====
# Four chain-agnostic families replicated from the Base rail at the
# same USD prices: prediction/perps (9), agent job-board aggregator
# (2), receipt verification (2), Surplus board intelligence (1).
# Handler logic is verbatim from Base server-v5.py except:
#  - payload "network" reads "solana" (the settlement rail here);
#  - operator_posted compares the Surplus poster (an EVM address)
#    against the operator's EVM wallet, NOT this rail's Solana payee
#    (WALLET_ADDRESS here is a Solana address and would never match,
#    silently breaking the operator disclosure/aggregate privacy);
#  - predict/perps registrations use this file's @endpoint decorator
#    form (Base registers them in direct-call form).
_OPERATOR_EVM_WALLET = "0xea0aad6dfa33d6ea4aec842c24d2015e3a4b3175"


# ===== PREDICTION + PERPS (9, ported from Base Dec 21, 2026) =====
# Chain-agnostic data (Polymarket Gamma/CLOB + Hyperliquid public
# APIs); settlement is Solana USDC like every other route here.
# House standard for this family: every response echoes its input and
# carries as_of (when the upstream data was fetched, UTC) + source.
# Upstream failure returns an explicit error dict with the input echo —
# never fabricated or stale-as-fresh data. Hyperliquid metaAndAssetCtxs
# and predictedFundings weigh 20 against a 1,200 weight/min/IP budget,
# so they are cached 15s in-process; as_of is the fetch time and
# cache_age_seconds discloses how old the snapshot is.

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
POLY_DATA = "https://data-api.polymarket.com"
HYPERLIQUID = "https://api.hyperliquid.xyz/info"


async def _post_json(url, payload):
    """POST a JSON body to a public API. Returns parsed body or error dict."""
    _status, data, err = await _capped_json_request(
        "POST", url, json_body=payload)
    if err:
        return {"error": err, "url": _safe_url(url)}
    return data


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


@endpoint("/predict/movers", "$0.02", "Biggest 24h odds movers among Polymarket's top-100 markets by 24h volume, with implied probabilities. Use when scanning which prediction markets repriced most today before reading a single market in depth. $0.02 USDC per call.", "prediction", ["prediction", "polymarket", "movers", "odds"], "predict-movers")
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


@endpoint("/predict/event/{slug}", "$0.02", "One Polymarket event by slug with its top 20 markets by 24h volume and their odds. Use when an event bundles many related markets and you need the whole board in one call. $0.02 USDC per call.", "prediction", ["prediction", "polymarket", "event", "odds"], "predict-event")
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


@endpoint("/predict/market/{slug}/odds", "$0.02", "Live Polymarket CLOB order-book odds per outcome: best bid/ask, midpoint, spread and top-5 depth. Use when the executable odds and book depth matter, not just the headline probability. $0.02 USDC per call.", "prediction", ["prediction", "polymarket", "odds", "orderbook", "clob"], "predict-market-odds")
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


@endpoint("/predict/market/{slug}/history", "$0.02", "Hourly odds history for the last 24h for a Polymarket market's first outcome, with net change. Use when checking how a market's probability moved over the past day. $0.02 USDC per call.", "prediction", ["prediction", "polymarket", "history", "odds"], "predict-market-history")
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


@endpoint("/perps/majors", "$0.02", "Hyperliquid majors snapshot (BTC, ETH, SOL, HYPE, XRP, DOGE): mark/oracle/mid, hourly + annualized funding, open interest and 24h volume. Use when checking the big perp markets' funding and positioning in one call. $0.02 USDC per call.", "perps", ["perps", "hyperliquid", "funding", "open-interest", "majors"], "perps-majors")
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


@endpoint("/perps/{coin}", "$0.01", "One Hyperliquid perp by coin (e.g. BTC): mark/oracle/mid price, hourly + annualized funding, open interest in coin and USD, 24h volume. Use when checking a single perp's funding and positioning. $0.01 USDC per call.", "perps", ["perps", "hyperliquid", "funding", "open-interest"], "perps-coin")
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


@endpoint("/perps/funding/top", "$0.02", "Highest and lowest Hyperliquid funding rates across all perps, hourly and annualized. Use when hunting crowded positioning or funding-arbitrage candidates. $0.02 USDC per call.", "perps", ["perps", "hyperliquid", "funding", "rates"], "perps-funding-top")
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


@endpoint("/perps/open-interest/top", "$0.02", "Top 15 Hyperliquid perps by open-interest notional in USD, with total OI. Use when comparing where perp positioning is concentrated. $0.02 USDC per call.", "perps", ["perps", "hyperliquid", "open-interest"], "perps-open-interest-top")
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


@endpoint("/perps/funding/predicted/{coin}", "$0.02", "Predicted next funding for one coin on Hyperliquid vs Binance vs Bybit, with intervals and annualized rates. Use when comparing funding across venues before putting on a basis or carry trade. $0.02 USDC per call.", "perps", ["perps", "hyperliquid", "funding", "predicted", "binance", "bybit"], "perps-funding-predicted")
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
# flagged operator_posted=true (poster == operator wallet) rather than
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
            "operator_posted": poster.lower() == _OPERATOR_EVM_WALLET.lower(),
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
        "network": "solana",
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
                "network": "solana"}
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
        "network": "solana",
    }


# ===== RECEIPT VERIFICATION API (ported from Base Dec 21, 2026) =====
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


# ===== SURPLUS BOARD INTELLIGENCE (ported from Base Dec 21, 2026) =====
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
# posted by this service's operator (poster == operator wallet) are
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
    operator = _OPERATOR_EVM_WALLET.lower()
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
            "poster": _OPERATOR_EVM_WALLET,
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
        "network": "solana",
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
                "source": _SURPLUS_TASKS_URL, "network": "solana"}, "error"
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


# ===== PREMIUM COMPOSITES (Dec 21, 2026, Alex approved, cap 3) =====
# Three composite briefs built by internal handler composition over
# the Dec 21 families above (agent-jobs, surplus-board-intelligence,
# predict/movers, perps majors/funding/OI) plus a rail-native wallet
# risk report. Responses are trimmed summaries of the component
# handlers (never a raw concatenation), carry generated_at + sources
# + disclosure, and degrade per-section: one unavailable upstream
# yields an error object in that section, not a failed call. Signed
# receipts come from the existing middleware, as on every paid route.

def _pc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pc_section(res):
    """Normalize a gathered component result to a dict section."""
    if isinstance(res, Exception):
        return {"error": str(res)[:200]}
    if isinstance(res, dict):
        return res
    return {"error": "unexpected component response"}


def _pc_trim_job(j):
    return {k: j.get(k) for k in (
        "source", "title", "reward_usd", "reward_as_read", "url",
        "deadline", "submissions", "operator_posted") if k in j}


def _pc_trim_task(t):
    # Operator per-task entry/fill is already suppressed upstream
    # (None for operator tasks); trimming keeps that invariant.
    return {k: t.get(k) for k in (
        "id", "title", "reward_usd", "operator_posted",
        "accepting_entries", "entry_count", "fill_pct",
        "hours_to_close", "url") if k in t}


async def _pc_agent_market_brief(network):
    jobs_res, board_res, movers_res = await asyncio.gather(
        premium_agent_jobs(), premium_surplus_board_intelligence(),
        predict_movers(), return_exceptions=True)
    jobs = _pc_section(jobs_res)
    board = _pc_section(board_res)
    movers = _pc_section(movers_res)
    job_rows = jobs.get("jobs") or []
    by_source = {}
    for j in job_rows:
        by_source[j.get("source")] = by_source.get(j.get("source"), 0) + 1
    rewards = [j["reward_usd"] for j in job_rows
               if isinstance(j.get("reward_usd"), (int, float))]
    surplus_section = (
        {"error": board["error"]} if board.get("error") else {
            "as_of": board.get("as_of"),
            "board": board.get("board"),
            "reward_stats_usd": board.get("reward_stats_usd"),
            "poster_concentration": board.get("poster_concentration"),
            "operator_aggregate": board.get("operator_aggregate"),
            "top_tasks": [_pc_trim_task(t)
                          for t in (board.get("tasks") or [])[:5]],
        })
    return {
        "generated_at": _pc_now(),
        "network": network,
        "agent_jobs": {
            "as_of": jobs.get("as_of"),
            "count": jobs.get("count", len(job_rows)),
            "by_source": by_source,
            "sources": jobs.get("sources"),
            "total_reward_usd_as_read": round(sum(rewards), 2)
                if rewards else None,
            "top_jobs": [_pc_trim_job(j) for j in job_rows[:10]],
            **({"error": jobs["error"]} if jobs.get("error") else {}),
        },
        "surplus_board": surplus_section,
        "prediction_movers": {
            "as_of": movers.get("as_of"),
            "count": movers.get("count"),
            "markets": (movers.get("markets") or [])[:10],
            **({"error": movers["error"]}
               if movers.get("error") else {}),
        },
        "sources": ["make.fun", "taskmarket", "surplus-task-market",
                    "polymarket-gamma"],
        "disclosure": (
            "Composite of this service's /premium/agent-jobs, "
            "/premium/surplus-board-intelligence and /predict/movers "
            "handlers, trimmed. Rewards are as read from each board "
            "(Surplus rewards are USD-denominated inference credit, "
            "not cash); tasks posted by this service's operator are "
            "flagged operator_posted and their entry/fill figures "
            "appear only in aggregate. Verify terms, deadlines and "
            "escrow on the source board before entering any task; "
            "this brief is market data, not a recommendation."),
    }


def _pc_crowding_flags(majors, funding, oi, movers):
    """Transparent crowding heuristics over the composed sections.
    Every flag carries the threshold that produced it."""
    flags = []
    extremes = ((funding.get("highest") or [])
                + (funding.get("lowest") or []))
    hot = [r for r in extremes
           if abs(r.get("funding_rate_annualized_pct") or 0) >= 50]
    if hot:
        flags.append({
            "flag": "funding_extreme_annualized_abs_gte_50pct",
            "coins": [{"coin": r.get("coin"),
                       "funding_rate_annualized_pct":
                           r.get("funding_rate_annualized_pct")}
                      for r in hot[:10]],
        })
    major_rows = majors.get("perps") or []
    pos = sum(1 for r in major_rows
              if (r.get("funding_rate_hourly") or 0) > 0)
    neg = sum(1 for r in major_rows
              if (r.get("funding_rate_hourly") or 0) < 0)
    if major_rows and (pos == len(major_rows) or neg == len(major_rows)):
        flags.append({
            "flag": "majors_funding_one_sided",
            "detail": f"all {len(major_rows)} majors funding "
                      f"{'positive' if pos else 'negative'}",
        })
    top = oi.get("top") or []
    total_oi = oi.get("total_open_interest_usd")
    if top and total_oi:
        top1 = round(100.0 * (top[0].get("open_interest_usd") or 0)
                     / total_oi, 2)
        top5 = round(100.0 * sum(r.get("open_interest_usd") or 0
                                 for r in top[:5]) / total_oi, 2)
        if top1 >= 40:
            flags.append({"flag": "open_interest_top1_gte_40pct",
                          "coin": top[0].get("coin"),
                          "share_pct": top1})
        if top5 >= 80:
            flags.append({"flag": "open_interest_top5_gte_80pct",
                          "share_pct": top5})
    big_moves = [m for m in (movers.get("markets") or [])
                 if abs(m.get("one_day_price_change") or 0) >= 0.10]
    if big_moves:
        flags.append({
            "flag": "prediction_markets_moved_gte_10pts_24h",
            "count": len(big_moves),
            "markets": [{"question": m.get("question"),
                         "one_day_price_change":
                             m.get("one_day_price_change")}
                        for m in big_moves[:5]],
        })
    return flags


async def _pc_derivatives_risk_brief(network):
    majors_res, funding_res, oi_res, movers_res = await asyncio.gather(
        perps_majors(), perps_funding_top(),
        perps_open_interest_top(), predict_movers(),
        return_exceptions=True)
    majors = _pc_section(majors_res)
    funding = _pc_section(funding_res)
    oi = _pc_section(oi_res)
    movers = _pc_section(movers_res)
    return {
        "generated_at": _pc_now(),
        "network": network,
        "perps_majors": {
            "as_of": majors.get("as_of"), "count": majors.get("count"),
            "perps": majors.get("perps") or [],
            **({"error": majors["error"]}
               if majors.get("error") else {}),
        },
        "funding_extremes": {
            "as_of": funding.get("as_of"),
            "perp_count": funding.get("perp_count"),
            "highest": (funding.get("highest") or [])[:5],
            "lowest": (funding.get("lowest") or [])[:5],
            **({"error": funding["error"]}
               if funding.get("error") else {}),
        },
        "open_interest": {
            "as_of": oi.get("as_of"), "perp_count": oi.get("perp_count"),
            "total_open_interest_usd":
                oi.get("total_open_interest_usd"),
            "top": (oi.get("top") or [])[:10],
            **({"error": oi["error"]} if oi.get("error") else {}),
        },
        "prediction_movers": {
            "as_of": movers.get("as_of"), "count": movers.get("count"),
            "markets": (movers.get("markets") or [])[:10],
            **({"error": movers["error"]}
               if movers.get("error") else {}),
        },
        "crowding_flags": _pc_crowding_flags(majors, funding, oi,
                                             movers),
        "methodology": (
            "Crowding flags are fixed-threshold heuristics over the "
            "composed snapshot: |annualized funding| >= 50% among "
            "the funding extremes, all majors funding one-sided, "
            "top-1 open interest >= 40% / top-5 >= 80% of total, "
            "prediction markets moving >= 0.10 (10 probability "
            "points) in 24h. Thresholds are disclosed per flag; "
            "absence of a flag means no threshold tripped in this "
            "snapshot, not that positioning is safe."),
        "sources": ["hyperliquid-info", "polymarket-gamma"],
        "disclosure": (
            "Composite of this service's /perps/majors, "
            "/perps/funding/top, /perps/open-interest/top and "
            "/predict/movers handlers, trimmed. Funding and open "
            "interest are a point-in-time snapshot (see as_of per "
            "section); this brief is market data, not trading "
            "advice."),
    }


def _pc_concentration(values):
    """Top-1/top-3 share + HHI over priced holding values (USD)."""
    vals = sorted([v for v in values if v], reverse=True)
    total = sum(vals)
    if not total:
        return {"priced_total_usd": 0.0, "top_1_share_pct": None,
                "top_3_share_pct": None, "hhi": None}
    shares = [v / total for v in vals]
    return {
        "priced_total_usd": round(total, 2),
        "top_1_share_pct": round(100.0 * shares[0], 2),
        "top_3_share_pct": round(100.0 * sum(shares[:3]), 2),
        "hhi": round(sum(s * s for s in shares), 4),
    }


def _pc_risk_score(components):
    """components: [{flag, points, detail}]. Score 0-100, higher =
    riskier; banded. Points are disclosed per flag in the response."""
    score = max(0, min(100, sum(c["points"] for c in components)))
    band = ("low" if score < 25 else "moderate" if score < 50
            else "elevated" if score < 75 else "high")
    return score, band


def _pc_concentration_components(conc, stable_share_pct, token_count,
                                 unpriced_count):
    """Shared concentration/stablecoin/sprawl scoring components."""
    out = []
    top1 = conc.get("top_1_share_pct")
    if top1 is not None and top1 >= 80:
        out.append({"flag": "single_asset_concentration_gte_80pct",
                    "points": 30,
                    "detail": f"top holding is {top1}% of priced value"})
    elif top1 is not None and top1 >= 50:
        out.append({"flag": "single_asset_concentration_gte_50pct",
                    "points": 18,
                    "detail": f"top holding is {top1}% of priced value"})
    top3 = conc.get("top_3_share_pct")
    if top3 is not None and top3 >= 90 and (top1 or 0) < 50:
        out.append({"flag": "top3_concentration_gte_90pct",
                    "points": 10,
                    "detail": f"top 3 holdings are {top3}% of priced "
                              "value"})
    if stable_share_pct is not None and stable_share_pct < 5:
        out.append({"flag": "stablecoin_share_under_5pct",
                    "points": 8,
                    "detail": f"stablecoins are {stable_share_pct}% of "
                              "priced value (little dry powder / "
                              "volatility buffer)"})
    if token_count == 0:
        out.append({"flag": "no_token_holdings", "points": 5,
                    "detail": "native asset only, no token holdings"})
    elif token_count > 50:
        out.append({"flag": "token_sprawl_over_50",
                    "points": 8,
                    "detail": f"{token_count} distinct tokens "
                              "(dust/airdrop sprawl; review approvals "
                              "and unknown assets)"})
    if unpriced_count and token_count and \
            unpriced_count / max(token_count, 1) > 0.5:
        out.append({"flag": "majority_of_tokens_unpriced",
                    "points": 12,
                    "detail": f"{unpriced_count} of {token_count} "
                              "tokens have no price source; "
                              "concentration is computed over priced "
                              "value only"})
    return out



async def premium_wallet_risk_report(address: str):
    """Wallet risk report (distinct from wallet-intelligence, which
    inventories the portfolio): concentration, stablecoin share,
    token count, program-vs-wallet account type, activity proxy and
    a transparent heuristic risk score. $0.25 USDC per call."""
    if not _is_sol_address(address):
        return _err_addr()
    portfolio, acct_res, sigs_res = await asyncio.gather(
        wallet_portfolio(address),
        _rpc("getAccountInfo", [address, {"encoding": "base64"}]),
        _rpc("getSignaturesForAddress", [address, {"limit": 100}]),
        return_exceptions=True)
    portfolio = _pc_section(portfolio)
    if portfolio.get("error"):
        return portfolio
    acct_res = _pc_section(acct_res)
    value = (acct_res or {}).get("value") if not acct_res.get("error") \
        else None
    owner = (value or {}).get("owner")
    executable = bool((value or {}).get("executable"))
    if not value:
        account_type = "nonexistent_or_unfunded"
    elif executable:
        account_type = "executable_program"
    elif owner == SYSTEM_PROGRAM:
        account_type = "system_account_wallet"
    else:
        account_type = "program_owned_account"
    # Aggregate holdings by mint (a wallet can hold several token
    # accounts per mint); SOL itself is a holding for concentration.
    by_mint = {}
    for h in portfolio.get("holdings") or []:
        slot = by_mint.setdefault(h["mint"], {
            "mint": h["mint"], "amount": 0.0, "value_usd": None})
        slot["amount"] += h.get("amount") or 0
        if h.get("value_usd") is not None:
            slot["value_usd"] = (slot["value_usd"] or 0) + h["value_usd"]
    stable_mints = {SOLANA_USDC, SOLANA_EURC} | {
        s["mint"] for s in EXTRA_STABLE_TOKENS}
    priced = [h["value_usd"] for h in by_mint.values()
              if h["value_usd"]]
    sol_value = portfolio.get("sol_value_usd") or 0
    conc = _pc_concentration(priced + ([sol_value] if sol_value else []))
    stable_value = sum(h["value_usd"] or 0 for h in by_mint.values()
                       if h["mint"] in stable_mints)
    stable_share = (round(100.0 * stable_value
                          / conc["priced_total_usd"], 2)
                    if conc["priced_total_usd"] else None)
    token_count = len(by_mint)
    unpriced = sum(1 for h in by_mint.values()
                   if h["value_usd"] is None)
    sigs = sigs_res if isinstance(sigs_res, list) else []
    times = [s.get("blockTime") for s in sigs if s.get("blockTime")]
    failed = sum(1 for s in sigs if s.get("err"))
    last_age_days = (round((time.time() - max(times)) / 86400, 2)
                     if times else None)
    components = _pc_concentration_components(
        conc, stable_share, token_count, unpriced)
    if account_type == "executable_program":
        components.append({
            "flag": "address_is_executable_program", "points": 20,
            "detail": "address is a program, not a wallet; funds "
                      "sent here are controlled by program logic"})
    elif account_type == "program_owned_account":
        components.append({
            "flag": "program_owned_account", "points": 10,
            "detail": f"account is owned by program {owner}, not "
                      "the system program"})
    elif account_type == "nonexistent_or_unfunded":
        components.append({
            "flag": "account_not_found_on_chain", "points": 15,
            "detail": "no account exists at this address (never "
                      "funded or wrong address)"})
    if not sigs:
        components.append({
            "flag": "no_recent_activity", "points": 12,
            "detail": "no signatures in the latest-100 window"})
    elif last_age_days is not None and last_age_days > 180:
        components.append({
            "flag": "dormant_over_180_days", "points": 12,
            "detail": f"last activity {last_age_days} days ago"})
    if sigs and failed / len(sigs) > 0.2:
        components.append({
            "flag": "failed_transaction_rate_over_20pct",
            "points": 8,
            "detail": f"{failed} of {len(sigs)} sampled "
                      "transactions failed"})
    sol_balance = portfolio.get("sol_balance") or 0
    if value and sol_balance < 0.01:
        components.append({
            "flag": "low_sol_for_fees", "points": 8,
            "detail": f"SOL balance {sol_balance} may not cover "
                      "transaction fees/rent"})
    score, band = _pc_risk_score(components)
    top_holdings = sorted(
        by_mint.values(), key=lambda h: -(h["value_usd"] or 0))[:10]
    for h in top_holdings:
        h["share_of_priced_pct"] = (
            round(100.0 * h["value_usd"] / conc["priced_total_usd"], 2)
            if h["value_usd"] and conc["priced_total_usd"] else None)
        h["is_stablecoin"] = h["mint"] in stable_mints
    return {
        "address": address,
        "generated_at": _pc_now(),
        "account": {"exists": bool(value), "type": account_type,
                    "owner_program": owner, "executable": executable,
                    "sol_balance": portfolio.get("sol_balance"),
                    "sol_value_usd": portfolio.get("sol_value_usd")},
        "concentration": conc,
        "stablecoin_share_pct": stable_share,
        "stablecoin_value_usd": round(stable_value, 2),
        "token_count": token_count,
        "priced_token_count": token_count - unpriced,
        "unpriced_token_count": unpriced,
        "total_value_usd": portfolio.get("total_value_usd"),
        "top_holdings": top_holdings,
        "activity": {
            "sampled_transactions": len(sigs),
            "failed": failed,
            "last_activity_age_days": last_age_days,
            "active_days_in_window": len({
                time.strftime("%Y-%m-%d", time.gmtime(t))
                for t in times}),
        },
        "risk_score": score,
        "risk_band": band,
        "risk_flags": components,
        "methodology": (
            "Heuristic score (0-100, higher = riskier) summing the "
            "disclosed per-flag points: concentration of priced "
            "value (Jupiter prices; SOL included as a holding), "
            "stablecoin share (USDC/EURC/USDT/PYUSD/AUSD/USDe/"
            "frxUSD/USDG/USD1 mints), token sprawl and unpriced "
            "share, "
            "account type (executable program vs system-account "
            "wallet vs program-owned), activity over the latest "
            "100 signatures, and fee headroom. Unpriced tokens are "
            "excluded from concentration. This is a heuristic "
            "screen, not financial advice or a safety guarantee."),
        "sources": ["solana-rpc", "jupiter-prices"],
        "network": "solana",
    }



@endpoint("/premium/agent-market-brief", "$0.50",
          "Premium agent-market brief: the open agent job board (make.fun, TaskMarket, Surplus) ranked with per-source counts, Surplus board summary (fill, reward stats, operator aggregate) and the biggest Polymarket odds movers, trimmed into one generated brief with sources and disclosure. Use when an agent is deciding where to look for paid work and wants jobs, board health and prediction-market context in one call instead of assembling three endpoints. $0.50 USDC per call.",
          "premium", ["premium", "agent-jobs", "surplus", "prediction", "brief"], "premium-agent-market-brief")
async def premium_agent_market_brief():
    """Composite agent-market brief. $0.50 USDC per call."""
    return await _pc_agent_market_brief("solana")


@endpoint("/premium/wallet-risk-report/{address}", "$0.25",
          "Premium wallet risk report for one Solana address: concentration of priced value, stablecoin share, token count, program-vs-wallet account type, activity proxy, and a transparent heuristic risk score with per-flag points and methodology. Use when screening a wallet's risk posture before transacting with it or sending it funds, instead of a plain portfolio inventory. $0.25 USDC per call.",
          "premium", ["premium", "wallet", "risk", "concentration"], "premium-wallet-risk-report")
async def premium_wallet_risk_report_route(address: str):
    return await premium_wallet_risk_report(address)


@endpoint("/premium/derivatives-risk-brief", "$0.25",
          "Premium derivatives risk brief: Hyperliquid majors, funding-rate extremes, open-interest leaders and Polymarket odds movers in one snapshot, with transparent crowding flags (funding, OI concentration and prediction-move thresholds disclosed per flag). Use when checking whether derivatives positioning is crowded before sizing or hedging a position, instead of assembling four endpoints. $0.25 USDC per call.",
          "premium", ["premium", "perps", "funding", "open-interest", "prediction", "risk"], "premium-derivatives-risk-brief")
async def premium_derivatives_risk_brief():
    """Composite derivatives risk brief. $0.25 USDC per call."""
    return await _pc_derivatives_risk_brief("solana")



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
    return await _agent_economy_report("solana")


# ===== SIWX browse-free sessions (Workstream E, added Dec 10, 2026) =====
# Mirrors Bitrefill's Path 1: one wallet signature (POST /x402/connect,
# free) issues a ~2h session token that waives payment ONLY on
# browse-tier routes (the $0.01 catalog/search/screener/basic-lookup
# reads an agent makes to decide what to buy). Payment itself is never
# waived: every non-browse route, and every route above $0.01, still
# goes through the normal x402 flow, session or not. Browse-free calls
# create no payment, so they never increment intro-discount counts;
# the discount applies only to paid calls.
#
# Flow: GET /x402/nonce?address=<pubkey> issues a single-use nonce and
# a ready-to-sign SIWX-style message; the wallet signs the exact
# message bytes (ed25519); POST /x402/connect verifies the signature
# and returns a stateless HMAC session token.
SIWX_DOMAIN = "manteclaw-x402-solana.fly.dev"
SIWX_URI = "https://manteclaw-x402-solana.fly.dev"
SIWX_NONCE_TTL_SECONDS = 600          # issued nonces live 10 minutes
SIWX_SESSION_TTL_SECONDS = 7200       # sessions live ~2 hours
SIWX_MAX_FREE_PER_SESSION = 120       # free browse calls per wallet per UTC day
SIWX_RATE_LIMIT_PER_MINUTE = 30       # free browse calls per wallet/min
_SIWX_SECRET_ENV = os.environ.get("SIWX_SESSION_SECRET", "").strip()
SIWX_SECRET_EPHEMERAL = not _SIWX_SECRET_ENV
_SIWX_SECRET = (_SIWX_SECRET_ENV or secrets.token_hex(32)).encode("utf-8")
if SIWX_SECRET_EPHEMERAL:
    print("[siwx] SIWX_SESSION_SECRET not set; generated an ephemeral "
          "secret at startup (sessions die on restart)", file=sys.stderr)

_SIWX_USED_NONCES = {}   # sha256(nonce) -> expiry (replay guard)
_SIWX_NONCE_LOCK = threading.Lock()
_BROWSE_SESSION_CALLS = {}   # (wallet, UTC day) -> free calls used
_BROWSE_RATE = {}            # wallet -> [timestamps in last 60s]
_BROWSE_LOCK = threading.Lock()

# Browse tier: the lowest price point ($0.01) AND a catalog / search /
# screener / basic-lookup read. The predicate is explicit: an exact
# path allowlist plus search prefixes, always gated on the $0.01 price
# in is_browse_tier(), so no premium or >$0.01 route can ever qualify.
BROWSE_TIER_EXACT_PATHS = {
    # status / catalog
    "/mcp/status", "/mcp/tools",
    # chain status basics
    "/chain/slot", "/chain/block/latest", "/chain/epoch/info",
    "/chain/supply", "/chain/supply/circulating", "/chain/inflation",
    "/chain/performance", "/chain/version", "/chain/cluster-nodes",
    "/chain/health", "/chain/genesis-hash", "/chain/identity",
    "/chain/transaction-count", "/chain/minimum-ledger-slot",
    "/chain/snapshot-slot",
    # token basic lookups
    "/tokens/majors/prices", "/tokens/top/volume",
    "/tokens/{mint}/price", "/tokens/{mint}/info",
    "/tokens/{mint}/price/dexscreener",
    # dex discovery / trending
    "/dex/trending", "/dex/new-pools", "/dex/pools/top", "/dex/list",
    "/dex/boosts/top", "/dex/boosts/latest", "/dex/profiles/latest",
    "/dex/volume/top-pools",
    # memecoin discovery
    "/memecoins/new", "/memecoins/trending", "/memecoins/pools",
    "/memecoins/trending/pools", "/memecoins/movers",
    "/memecoins/{mint}/price",
    # market / price basics
    "/markets/global", "/markets/sol", "/markets/sol/price",
    "/markets/trending", "/markets/fear-greed", "/markets/ecosystem",
    # oracle basics
    "/oracles/pyth/feeds", "/oracles/btc", "/oracles/eth",
    "/oracles/usdc", "/oracles/price/{mint}",
    # defi overview basics
    "/defi/tvl", "/defi/protocols", "/defi/protocols/count",
    "/defi/categories",
    # stablecoin basics
    "/stablecoins/top", "/stablecoins/solana", "/stablecoins/chains",
    # nft discovery basics
    "/nfts/collections",
}
BROWSE_TIER_PREFIXES = (
    "/tokens/search/", "/dex/search/", "/memecoins/search/",
    "/oracles/pyth/feeds/search/",
)


def is_browse_tier(entry):
    """True only for $0.01 allowlisted browse/discovery reads."""
    if entry["price"] != "$0.01":
        return False
    path = entry["path"]
    return path in BROWSE_TIER_EXACT_PATHS or path.startswith(
        BROWSE_TIER_PREFIXES)


def _browse_route_regex(template):
    import re as _re
    return _re.compile(
        "^" + _re.sub(r"\{(\w+)\}", r"[^/]+", template) + "$")


_BROWSE_PATTERNS = [
    _browse_route_regex(e["path"]) for e in REGISTRY if is_browse_tier(e)
]
BROWSE_TIER_PATHS = sorted(
    e["path"] for e in REGISTRY if is_browse_tier(e))

# --- Free daily sample (Dec 21, 2026, ported from Base) --------------
# One free call per wallet per UTC day on a small set of
# representative NON-premium routes, identity = the SIWX session
# above (signed message, no payment). Purpose: convert probers and
# catalog visitors into identifiable wallets who have proven their
# integration end to end before paying. Distinct from the browse
# tier: browse routes are <= $0.01 discovery reads free per session;
# sample routes are $0.02 analysis reads, one per day, watermarked.
# Solana equivalents of Base's $0.02 set (token-security ->
# holder-concentration, wallet portfolio exact, lending markets ->
# DeFi summary, dex/chains -> cross-source SOL oracle, memes
# trending -> pump.fun graduating; /memecoins/trending itself is
# already browse-tier at $0.01).
# Abuse bounds: per-wallet 1/day + per-IP 10/day (shared-NAT
# headroom). The wallet cap is claimed atomically in the shared
# registry (this app runs 2 machines; in-memory alone would allow
# one sample per machine), falling back to the in-memory cap only
# when the registry is unreachable. The IP cap is in-memory per
# machine. Worst-case giveaway is $0.02/wallet/day of list price.
# Sample calls create no payment, consume no intro-discount calls,
# and get NO signed receipt; the response is watermarked
# (X-Manteclaw-Sample header + "_sample" JSON field) so it can never
# be confused with a paid, receipted call. A request carrying a
# payment header never consumes the sample. Kill switch:
# SAMPLE_ENABLED=0 restores the identical paid-only flow.
_SAMPLE_ENABLED = os.environ.get("SAMPLE_ENABLED", "1") != "0"
_SAMPLE_PER_WALLET_PER_DAY = 1
_SAMPLE_PER_IP_PER_DAY = 10
_SAMPLE_EXACT_PATHS = {
    "/tokens/{mint}/holders/concentration",
    "/wallets/{address}/portfolio",
    "/defi/solana/summary",
    "/oracles/sol",
    "/memecoins/graduating",
}
_SAMPLE_LOCK = threading.Lock()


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
    (_browse_route_regex(_e["path"]), _e) for _e in REGISTRY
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
    return datetime.fromtimestamp(
        int(now - (now % 86400)) + 86400,
        tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _client_ip(request) -> str:
    return _trusted_client_ip(request)


def _sample_consume(wallet: str, ip: str):
    """Consume today's sample for wallet+ip. Returns (ok, reason);
    reason is 'wallet' or 'ip' when a cap is already spent.
    Solana pubkeys are base58 and case-sensitive, so the wallet key
    is NOT lowercased (unlike the EVM rails)."""
    day = _sample_day()
    with _SAMPLE_LOCK:
        if len(_sample_usage) > 20000:  # opportunistic prune
            for _k in [k for k in _sample_usage if k[0] != day]:
                _sample_usage.pop(_k, None)
        wkey = (day, "wallet", wallet)
        ikey = (day, "ip", ip)
        if _sample_usage.get(wkey, 0) >= _SAMPLE_PER_WALLET_PER_DAY:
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
    with _SAMPLE_LOCK:
        _refunded = (day, wallet) in _sample_skip_claim
    if _receipts is not None and not _refunded:
        _claimed = _receipts.claim_sample("solana:" + wallet, day)
        if _claimed is False:
            with _SAMPLE_LOCK:
                _sample_usage[wkey] = _SAMPLE_PER_WALLET_PER_DAY
            return False, "wallet"
    with _SAMPLE_LOCK:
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
    with _SAMPLE_LOCK:
        key = (day, wallet)
        if _sample_refunds.get(key, 0) >= _SAMPLE_MAX_REFUNDS:
            return
        _sample_refunds[key] = _sample_refunds.get(key, 0) + 1
        for k in ((day, "wallet", wallet), (day, "ip", ip)):
            if _sample_usage.get(k, 0) > 0:
                _sample_usage[k] -= 1
    # Release the shared-registry claim too (multi-machine rails:
    # a retry may land on another machine). Best-effort; the local
    # refund above stands if the registry is unreachable.
    _released = None
    if _receipts is not None:
        try:
            _released = _receipts.release_sample("solana:" + wallet, day)
        except Exception:
            _released = None
    if _released is None:
        # Registry unreachable: retry on THIS machine skips the
        # (possibly still-standing) shared claim, local cap only.
        # When release succeeds the retry claims normally, so no
        # extra sample leaks on the refunding machine.
        with _SAMPLE_LOCK:
            _sample_skip_claim.add((day, wallet))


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
            "SIWX session: GET /x402/nonce?address=<pubkey>, sign "
            "the exact message bytes with your Solana wallet "
            "(ed25519, off-chain, no gas), POST /x402/connect, "
            "then send 'Authorization: Bearer <token>' on the "
            "sample route with no payment header."),
        "watermark": (
            "Sample responses carry X-Manteclaw-Sample: free-sample "
            "and a \"_sample\" field; no payment is taken and no "
            "signed receipt is issued."),
        "afterSample": (
            "Further calls the same UTC day answer the normal x402 "
            "402 with payment terms; the sample resets at 00:00 "
            "UTC. Your second call can be half price on Solana: "
            "a payer wallet's first 100 settled primary-USDC "
            "calls are 50% off (floor $0.01) via the accepts "
            "entry marked extra.introOffer='first100_50pct'; "
            "the sample does not consume it."),
    }



def _siwx_prune_used_locked(now=None):
    now = time.time() if now is None else now
    for k in [k for k, exp in _SIWX_USED_NONCES.items() if exp <= now]:
        _SIWX_USED_NONCES.pop(k, None)


def _siwx_issue_nonce(address):
    """Stateless, self-validating nonce: b64url(JSON {a, exp, r}) +
    '.' + b64url(HMAC). The Fly app runs 2 machines with no shared
    store, so the nonce must verify on any machine (given the shared
    SIWX_SESSION_SECRET); the used-nonce set above is a per-machine
    replay guard on top — a nonce replayed to a *different* machine
    inside its 10-minute TTL is the accepted v1 residual risk."""
    exp = int(time.time()) + SIWX_NONCE_TTL_SECONDS
    payload = _b64url_encode(json.dumps(
        {"a": address, "exp": exp, "r": secrets.token_hex(8)},
        separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _b64url_encode(
        hmac.new(_SIWX_SECRET, ("nonce:" + payload).encode("ascii"),
                 hashlib.sha256).digest())
    return f"{payload}.{sig}", exp


def _siwx_check_nonce(nonce, address):
    """Validate a nonce token for `address`: HMAC, expiry, binding.
    Returns its expiry, or None when invalid."""
    try:
        if not nonce or nonce.count(".") != 1:
            return None
        payload_b64, sig_b64 = nonce.split(".")
        expected = _b64url_encode(
            hmac.new(_SIWX_SECRET,
                     ("nonce:" + payload_b64).encode("ascii"),
                     hashlib.sha256).digest())
        if not hmac.compare_digest(expected, sig_b64):
            return None
        data = json.loads(_b64url_decode(payload_b64))
        if data.get("a") != address:
            return None
        exp = int(data.get("exp", 0))
        return exp if exp > int(time.time()) else None
    except Exception:
        return None


def _siwx_build_message(address, nonce, issued_at_iso):
    return (
        f"{SIWX_DOMAIN} wants you to sign in with your Solana "
        f"account:\n{address}\n\n"
        "Browse the Manteclaw x402 Solana catalog without per-call "
        "browse fees, and claim the one free daily sample. Payment "
        "for other calls is never waived."
        f"\n\nURI: {SIWX_URI}\nVersion: 1\n"
        f"Chain ID: {SOLANA_NETWORK}\nNonce: {nonce}\n"
        f"Issued At: {issued_at_iso}"
    )


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _siwx_issue_token(address):
    exp = int(time.time()) + SIWX_SESSION_TTL_SECONDS
    payload = _b64url_encode(json.dumps(
        {"wallet": address, "chain": "solana", "exp": exp},
        separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _b64url_encode(
        hmac.new(_SIWX_SECRET, payload.encode("ascii"),
                 hashlib.sha256).digest())
    return f"{payload}.{sig}", exp


def _siwx_verify_token(token):
    """Return the session payload dict, or None for any invalid /
    expired / malformed token (callers fall back to the 402 flow)."""
    try:
        if not token or token.count(".") != 1:
            return None
        payload_b64, sig_b64 = token.split(".")
        expected = _b64url_encode(
            hmac.new(_SIWX_SECRET, payload_b64.encode("ascii"),
                     hashlib.sha256).digest())
        if not hmac.compare_digest(expected, sig_b64):
            return None
        payload = json.loads(_b64url_decode(payload_b64))
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp", 0)) <= int(time.time()):
            return None
        if payload.get("chain") != "solana" or not payload.get("wallet"):
            return None
        return payload
    except Exception:
        return None


def _siwx_request_token(request):
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (request.headers.get("x-browse-session") or "").strip() or None


def _browse_budget_ok(wallet, token):
    """Per-wallet-per-UTC-day cap (120) + per-wallet rate limit
    (30/min), both in-memory. Keyed wallet+day, NOT session token:
    re-signing must not reset the cap (audit Dec 27, 2026). Returns
    True and records the call when within budget; False when
    exceeded (caller falls back to the normal 402 flow —
    deliberately not a 429)."""
    now = time.time()
    day = int(now // 86400)
    key = (wallet, day)
    with _BROWSE_LOCK:
        used = _BROWSE_SESSION_CALLS.get(key, 0)
        if used >= SIWX_MAX_FREE_PER_SESSION:
            return False
        window = [t for t in _BROWSE_RATE.get(wallet, [])
                  if t > now - 60]
        if len(window) >= SIWX_RATE_LIMIT_PER_MINUTE:
            _BROWSE_RATE[wallet] = window
            return False
        window.append(now)
        _BROWSE_RATE[wallet] = window
        _BROWSE_SESSION_CALLS[key] = used + 1
        if len(_BROWSE_SESSION_CALLS) > 10000:
            for _k in [k for k in _BROWSE_SESSION_CALLS if k[1] < day]:
                _BROWSE_SESSION_CALLS.pop(_k, None)
        return True


def _browse_refund(wallet, token):
    """Refund one browse call that served no data (error response
    or handler exception, Dec 24, 2026 — same rule as the free
    daily sample): decrement the per-wallet-per-day count and drop
    one per-minute rate entry, so errors never consume the browse
    budget."""
    key = (wallet, int(time.time() // 86400))
    with _BROWSE_LOCK:
        used = _BROWSE_SESSION_CALLS.get(key, 0)
        if used > 0:
            _BROWSE_SESSION_CALLS[key] = used - 1
        window = _BROWSE_RATE.get(wallet)
        if window:
            window.pop()


def _verify_solana_signature(address, message, signature_text):
    """ed25519 verify of `signature_text` over the exact message bytes
    against the base58 pubkey `address`. Accepts base58 or base64
    signatures. Uses PyNaCl when available, else solders (bundled with
    the x402 SVM extra) — no new dependency either way."""
    msg = message.encode("utf-8")
    sig_bytes = None
    try:
        from solders.signature import Signature as _Sig
        try:
            sig_bytes = bytes(_Sig.from_string(signature_text.strip()))
        except Exception:
            sig_bytes = None
    except Exception:
        sig_bytes = None
    if sig_bytes is None:
        try:
            raw = base64.b64decode(signature_text.strip(), validate=True)
            if len(raw) == 64:
                sig_bytes = raw
        except Exception:
            sig_bytes = None
    if sig_bytes is None or len(sig_bytes) != 64:
        return False
    try:
        import nacl.signing
        nacl.signing.VerifyKey(
            _b58_decode_pubkey(address)).verify(msg, sig_bytes)
        return True
    except ImportError:
        pass
    except Exception:
        return False
    try:
        from solders.pubkey import Pubkey
        from solders.signature import Signature as _Sig
        return bool(_Sig.from_bytes(sig_bytes).verify(
            Pubkey.from_string(address), msg))
    except Exception:
        return False


def _b58_decode_pubkey(address):
    try:
        from solders.pubkey import Pubkey
        return bytes(Pubkey.from_string(address))
    except Exception:
        return b""


# ============ APP + ROUTES + X402 WIRING ============
# The REGISTRY list above is the single source of truth: the FastAPI
# routes and the x402 payment config are both built from it here, so
# they can never drift apart. Payment uses the SDK 2.9.0 FastAPI
# middleware with the x402ResourceServer configured at the top of this
# file (PayAI facilitator, exact SVM scheme, USDC on Solana mainnet).

import re

from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from x402.http import PaymentOption
from x402.http.types import RouteConfig

app = FastAPI(title="Manteclaw x402 — Solana Data APIs", version=SERVICE_VERSION, docs_url=None, redoc_url=None)

# Query-param aliases (Dec 23, 2026, Qavvi workaround): gateways that
# pass input as query only cannot fill path params, so every
# path-param route also answers under /q<path> with each {param}
# segment replaced by _param and the value passed as a query
# parameter (e.g. /q/tokens/_mint/supply?mint=...). Same handler,
# same price, same payment config/receipts as the canonical route.
# Aliases are NOT in REGISTRY, so browse-free/sample tiers (computed
# from REGISTRY above) never apply to them: aliases are paid-only.
def _alias_path(path):
    return "/q" + re.sub(r"\{(\w+)\}", r"_\1", path)


ALIAS_REGISTRY = [
    {**_e, "id": _e["id"] + "-query", "path": _alias_path(_e["path"]),
     "alias_of": _e["path"],
     "description": _e["description"] + " Query-param alias of "
     + _e["path"] + ": pass each path parameter as a query parameter "
     "of the same name."}
    for _e in REGISTRY if "{" in _e["path"]
]

# Route ordering (Dec 24, 2026 price-bug fix): literal segments must
# register BEFORE {param} segments at the same position, or FastAPI
# (and the x402 payment config below, built in the same order)
# matches the param route first — /stablecoins/{asset} shadowed
# /stablecoins/chains, /solana, /usdc, /usdt, /pyusd and /pegs
# (paid buyers got a 200 {"error": "stablecoin not found"} and were
# charged for it; browse-tier chains/solana were equally broken),
# /tokens/{mint}/volume shadowed /tokens/top/volume, and
# /memecoins/{mint} shadowed /memecoins/pools, /movers and /stats.
# Stable sort by per-segment (literal=0, param=1) keeps REGISTRY
# order within each specificity class; REGISTRY itself (catalog /
# discovery order) is untouched.
def _route_specificity(entry):
    return tuple(1 if seg.startswith("{") else 0
                 for seg in entry["path"].split("/"))


_ORDERED_ENTRIES = sorted(REGISTRY + ALIAS_REGISTRY,
                          key=_route_specificity)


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


for _entry in _ORDERED_ENTRIES:
    app.get(_entry["path"], name=_entry["id"])(
        _wrap_handler(_entry["handler"]))


# EURC options are added only when EURC is enabled AND the FX seed
# fetch succeeded at import; otherwise every route keeps the exact
# pre-EURC single USDC PaymentOption.
_EURC_LIVE = EURC_ENABLED and _EURC_FX["usd_per_eurc"] is not None


# ===== Bazaar discovery declarations (added Dec 10, 2026) =====
# Every route config carries a bazaar discovery extension with the
# route's REAL output schema + a trimmed real example response,
# generated by gen_output_schemas.py (which calls every handler
# directly and generalizes its actual response) into
# output_schemas.json, loaded here at startup. Routes the generator
# could not observe (listed in output_schema_fallbacks.json) carry an
# honest generic object schema, never a fabricated field-level one.
try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "output_schemas.json"),
              encoding="utf-8") as _f:
        _OUTPUT_SCHEMAS = json.load(_f)
except Exception as _exc:
    print(f"[bazaar] output_schemas.json not loaded: {_exc}",
          file=sys.stderr)
    _OUTPUT_SCHEMAS = {}

_BAZAAR_JSON_TYPES = {str: "string", int: "integer", float: "number",
                      bool: "boolean"}

# Example values for path parameters, by parameter name (mirrors the
# sample conventions in test-solana.py). Address-shaped parameters use
# real Solana addresses (the USDC mint / the payee wallet) so a catalog
# probe of the example URL reaches a sensible route.
_BAZAAR_EXAMPLES = {
    "mint": SOLANA_USDC, "token": SOLANA_USDC,
    "token_a": SOLANA_USDC, "token_b": WSOL,
    "address": WALLET_ADDRESS, "wallet": WALLET_ADDRESS,
    "owner": WALLET_ADDRESS, "identity": WALLET_ADDRESS,
    "pair": WALLET_ADDRESS, "pool": WALLET_ADDRESS,
    "pair_address": WALLET_ADDRESS, "pool_address": WALLET_ADDRESS,
    "signature": "1" * 88,
    "slot": "375000000", "start_slot": "374999000", "start": "374999000",
    "epoch": "800", "limit": "10", "days": "30", "size": "100",
    "timestamp": "1765000000", "query": "SOL", "asset": "USDC",
    "slug": "jupiter-exchange", "project": "jupiter-exchange",
    "pool_id": "00000000-0000-0000-0000-000000000000",
    "dex": "raydium", "dex_id": "raydium", "timeframe": "hour",
    "amount": "1",
}


def _bazaar_example(entry, name, annotation):
    if name == "symbol" and "/oracles/pyth/feed/" in entry["path"]:
        return "SOL/USD"
    if name == "symbol":
        return "SOL"
    if name == "mints":
        return f"{SOLANA_USDC},{WSOL}"
    if name in _BAZAAR_EXAMPLES:
        return _BAZAAR_EXAMPLES[name]
    if annotation is int:
        return "1"
    if annotation is float:
        return "1.0"
    return "example"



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
    """Build the {"bazaar": ...} discovery declaration for one entry,
    following the Base service's house pattern (_bazaar_extension in
    server-v5.py): path params with an example each, query-input schema
    from the handler signature, and the real output schema + example
    from output_schemas.json via the SDK's OutputConfig."""
    path_params = re.findall(r"\{(\w+)\}", entry["path"])
    query_props, query_required, query_example = {}, [], {}
    path_props, path_required = {}, []
    for pname, param in inspect.signature(entry["handler"]).parameters.items():
        if pname in path_params:
            path_props[pname] = {
                "type": "string",
                "examples": [str(_bazaar_example(entry, pname,
                                                 param.annotation))],
            }
            path_required.append(pname)
        else:
            query_props[pname] = {
                "type": _BAZAAR_JSON_TYPES.get(param.annotation, "string")
            }
            if param.default is inspect.Parameter.empty:
                query_required.append(pname)
                query_example[pname] = _bazaar_example(
                    entry, pname, param.annotation)
    observed = _OUTPUT_SCHEMAS.get(entry.get("alias_of", entry["path"])) or {}
    if observed.get("output_schema"):
        output = OutputConfig(example=observed.get("output_example") or {},
                              schema=observed["output_schema"])
    else:
        output = OutputConfig(example={"status": "ok"})
    return _cap_bazaar_ext(declare_discovery_extension(
        input=query_example or None,
        input_schema={"properties": query_props,
                      "required": query_required},
        path_params_schema=(
            {"properties": path_props, "required": path_required}
            if path_props else None
        ),
        output=output,
    ))


def _route_config(entry):
    usdc_option = PaymentOption(
        scheme="exact",
        pay_to=WALLET_ADDRESS,
        price=entry["price"],
        network=SOLANA_NETWORK,
        max_timeout_seconds=300,
    )
    options = [usdc_option]
    # Intro discount (Dec 10, 2026): an ADDITIONAL discounted USDC
    # accept on every route — 50% off (ceil(full/2), $0.01 floor),
    # marked in extra so DualFacilitatorClient can gate/count it.
    # The full-price option above is unchanged.
    _full_atomic = _usdc_atomic_for_price(entry["price"])
    options.append(
        PaymentOption(
            scheme="exact",
            pay_to=WALLET_ADDRESS,
            price=AssetAmount(
                amount=str(_discounted_usdc_atomic(_full_atomic)),
                asset=SOLANA_USDC,
                extra={"introOffer": INTRO_OFFER_MARKER},
            ),
            network=SOLANA_NETWORK,
            max_timeout_seconds=300,
            extra={"introOffer": INTRO_OFFER_MARKER},
        )
    )
    if _EURC_LIVE:
        options.append(
            PaymentOption(
                scheme="exact",
                pay_to=WALLET_ADDRESS,
                price=_eurc_dynamic_price(entry["price"]),
                network=SOLANA_NETWORK,
                max_timeout_seconds=300,
            )
        )
    # Extra USD stablecoins (Dec 5, 2026): one option per token whose
    # FX seed succeeded inside the peg band; dark tokens are skipped.
    for _spec in EXTRA_STABLE_TOKENS:
        if _stable_live(_spec):
            options.append(
                PaymentOption(
                    scheme="exact",
                    pay_to=WALLET_ADDRESS,
                    price=_stable_dynamic_price(_spec, entry["price"]),
                    network=SOLANA_NETWORK,
                    max_timeout_seconds=300,
                )
            )
    # Preserve the exact pre-EURC shape (a bare PaymentOption, not a
    # one-element list) when no extra option is live.
    accepts = options if len(options) > 1 else usdc_option
    return RouteConfig(
        accepts=accepts,
        # https resource with full colon-template path (Dec 25,
        # 2026): without it the SDK echoes the request URL, which
        # behind Fly's proxy is http://. Mirrors Base/Polygon.
        resource=("https://manteclaw-x402-solana.fly.dev"
                  + re.sub(r"\{(\w+)\}", r":\1", entry["path"])),
        description=entry["description"],
        mime_type="application/json",
        extensions=_bazaar_extension(entry),
    )


def _pattern(path):
    """FastAPI-style {param} -> the x402 SDK's [param] route pattern.

    The SDK compiles route patterns to regexes that understand '*',
    '[param]' and ':param' — but NOT '{param}' (braces are escaped
    literally, so a '{mint}' key would never match a real request and
    the endpoint would serve unpaid). Verified against
    x402.http.x402_http_server_base._parse_route_pattern (SDK 2.9.0).
    """
    return re.sub(r"\{(\w+)\}", r"[\1]", path)


ROUTES_CONFIG = {}
for _entry in _ORDERED_ENTRIES:  # literal-first, see above
    ROUTES_CONFIG[f"GET {_pattern(_entry['path'])}"] = _route_config(_entry)
    ROUTES_CONFIG[f"HEAD {_pattern(_entry['path'])}"] = _route_config(_entry)

_x402_gate = payment_middleware(ROUTES_CONFIG, server)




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
                "USDC accept are 50% off (floor $0.01) on Solana. "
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
async def _x402_payment_gate(request, call_next):
    # SIWX browse-free short-circuit (Workstream E): a valid session
    # token on a browse-tier GET/HEAD route runs the handler directly,
    # BEFORE the payment middleware. Anything else — no token, an
    # invalid/expired token, a non-browse route, or an exhausted
    # browse budget — takes exactly the normal payment flow below.
    if request.method in ("GET", "HEAD"):
        _token = _siwx_request_token(request)
        if _token:
            _session = _siwx_verify_token(_token)
            if _session and any(
                    rx.match(request.url.path)
                    for rx in _BROWSE_PATTERNS):
                if _browse_budget_ok(_session["wallet"], _token):
                    try:
                        _bresp = await call_next(request)
                    except Exception:
                        _browse_refund(_session["wallet"], _token)
                        raise
                    if _bresp.status_code >= 400:
                        # No data served: refund the browse budget
                        # so the wallet can retry (sample rule).
                        _browse_refund(_session["wallet"], _token)
                    return _bresp
    # Free daily sample (Dec 21, 2026, ported from Base): a SIWX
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
            _stoken = _siwx_request_token(request)
            _ssess = _siwx_verify_token(_stoken) if _stoken else None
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
                        + SIWX_URI + "/catalog"),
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
                "solana"), status_code=402)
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
    response = await _x402_gate(request, call_next)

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
    # 402 body terms (Dec 21, 2026 sample annotation, generalised
    # Dec 24, 2026): the SDK returns 402s with an EMPTY {} body,
    # terms only in the base64 payment-required header, which
    # body-reading clients/indexers see as a termless 402. Mirror
    # the header's decoded terms into the body on EVERY 402 whose
    # body is empty/{} (plus the freeSample note on sample routes
    # that fell through) — identical payment terms in both places,
    # header and status untouched. 402s carrying a real body
    # (replay / transaction-proof refusals) are never replaced.
    # HEAD is skipped (no body allowed).
    if response.status_code == 402 and request.method != "HEAD":
        _pr_header = response.headers.get("payment-required")
        _body = getattr(response, "body", b"") or b""
        _body_replaceable = _body.strip() in (b"", b"{}")
        if not _body_replaceable:
            try:
                _body_replaceable = (
                    json.loads(_body) == {"error": "Payment required"})
            except Exception:
                _body_replaceable = False
        if _pr_header and _body_replaceable:
            try:
                _terms = json.loads(base64.b64decode(_pr_header))
            except Exception:
                _terms = None
            if isinstance(_terms, dict) and _terms.get("accepts"):
                if _sample_note is not None:
                    _terms["freeSample"] = _sample_note
                _headers = {
                    k: v
                    for k, v in response.headers.items()
                    if k.lower() not in ("content-length",
                                         "content-type")
                }
                return JSONResponse(content=_terms, status_code=402,
                                    headers=_headers)
    # Signed receipts: attach to settled paid responses (additive —
    # the body is never altered) and record the settlement.
    if _fp and response.status_code == 200 and \
            request.url.path != "/receipt":
        response = await _receipts.attach(
            request, response, rail_default="solana",
            network_hint=SOLANA_NETWORK, pay_to_default=WALLET_ADDRESS)
    return response


@app.on_event("startup")
async def _warm_facilitator():
    """Pre-sync the facilitator's supported-kinds in the background.

    The payment middleware otherwise syncs lazily on the first paid
    request; through a slow proxy that sync can time out and 500 the
    first caller (seen in local testing). Warming it here means the
    first real request usually gets its 402 immediately. This must
    NEVER block startup: it runs as a background task in a thread
    (initialize() is a blocking sync call), and failure is non-fatal —
    the middleware retries on demand.
    """
    async def _warm():
        # Retry for up to ~10 minutes, then stop — the middleware
        # remains the on-demand backstop either way.
        deadline = time.time() + 600
        delay = 2.0
        while time.time() < deadline:
            try:
                await asyncio.to_thread(server.initialize)
                return
            except Exception:
                await asyncio.sleep(delay)
                delay = min(delay * 1.5, 30.0)

    asyncio.create_task(_warm())


@app.on_event("startup")
async def _eurc_fx_refresher():
    """Keep the EURC FX cache fresh (hourly) for the dynamic prices."""
    if _EURC_LIVE:
        asyncio.create_task(_eurc_fx_refresh_loop())


@app.on_event("startup")
async def _stable_fx_refresher():
    """Keep the extra stablecoin FX caches fresh (hourly)."""
    if any(spec["enabled"] for spec in EXTRA_STABLE_TOKENS):
        asyncio.create_task(_stable_fx_refresh_loop())


app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["payment-required", "payment-response",
                    "x-payment-response", "x-manteclaw-receipt",
                    "x-manteclaw-sample",
                    "x-manteclaw-sample-wallet",
                    "x-manteclaw-sample-resets",
                    "x-manteclaw-next-call"],
)

# ============ OPENAPI (so registries can import all endpoints) ============
_default_openapi = app.openapi


def _openapi_with_inputs():
    """Same fix as the Base service: give every operation an explicit
    empty-input requestBody when it has no parameters, so importers
    (PayAPI etc.) don't flag a missing input schema."""
    schema = _default_openapi()
    for path_item in (schema.get("paths") or {}).values():
        for method, op in list(path_item.items()):
            if method not in ("get", "post", "put", "patch", "delete"):
                continue
            if not isinstance(op, dict):
                continue
            if op.get("parameters") or "requestBody" in op:
                continue
            op["requestBody"] = {
                "required": False,
                "content": {
                    "application/json": {
                        "schema": {"type": "object", "properties": {}}
                    }
                },
            }
    return schema


app.openapi = _openapi_with_inputs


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
        # Dec 28, 2026 (x402scan gate): /q/... query-param aliases
        # stay live paid routes (Qavvi gateway workaround) but are
        # alternate spellings of canonical endpoints, so they are
        # omitted from the OpenAPI manifest. Manifest x-payment-info
        # count then equals the canonical paid count (227), matching
        # /health paid_endpoints instead of 227+128 aliases.
        _paths = _schema.get("paths") or {}
        for _alias in [k for k in _paths if k.startswith("/q/")]:
            del _paths[_alias]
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

# ============ FREE DISCOVERY / HEALTH / CATALOG ROUTES ============
_HERE = os.path.dirname(os.path.abspath(__file__))
BASE_URL = "https://manteclaw-x402-solana.fly.dev"
SERVICE_NAME = "Manteclaw x402 — Solana Data APIs"
SERVICE_DESCRIPTION = (
    f"{len(REGISTRY)} pay-per-call data APIs (Solana-native plus chain-agnostic prediction/perps, agent job-board, receipt-verification and Surplus board families): chain state, SPL tokens, wallets, "
    "transactions, DEX pairs, DeFi, Pyth oracle feeds, pump.fun memecoins, "
    "stablecoins, markets, NFTs, utilities and premium composites "
    "($0.05-$0.50 deep-dive and brief endpoints). Paid in USDC on Solana "
    "via x402; EURC and other USD stablecoins on Solana also accepted "
    "at live rates (see accepted_assets for the live list)."
)

# Sister Manteclaw x402 catalogs on other chains (cross-linked from
# the /catalog page and the root / response; this Solana catalog is
# not listed — it links the OTHER four only).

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

SISTER_CATALOGS = [
    {
        "chain": "Base",
        "catalog_url": "https://manteclaw-x402.fly.dev/catalog",
        "base_url": "https://manteclaw-x402.fly.dev",
        "payment_assets": ["USDC", "EURC", "AUSD", "frxUSD", "USDT", "DAI", "GHO", "USDe"],
    },
    {
        "chain": "XRPL",
        "network": "XRP Ledger",
        "catalog_url": "https://manteclaw-x402-xrpl.fly.dev/catalog",
        "base_url": "https://manteclaw-x402-xrpl.fly.dev",
        "payment_assets": ["XRP", "RLUSD"],
    },
    {
        "chain": "Cardano",
        "catalog_url": "https://manteclaw-x402-cardano.fly.dev/catalog",
        "base_url": "https://manteclaw-x402-cardano.fly.dev",
        "payment_assets": ["ADA", "USDM"],
    },
    {
        "chain": "Polygon",
        "catalog_url": "https://manteclaw-x402-polygon.fly.dev/catalog",
        "base_url": "https://manteclaw-x402-polygon.fly.dev",
        "payment_assets": ["USDC"],
    },
]

# The "More Manteclaw x402 catalogs" section for the /catalog page,
# in the page's existing style (section / panel / linklist classes
# from catalog.html). catalog.html and build-catalog.py carry the
# same section statically; the /catalog handler injects this copy
# only if the served file is missing it, so the cross-links survive
# a stale catalog.html.
_SISTER_CATALOGS_HTML = """
  <section aria-labelledby="sisters-h">
    <h2 id="sisters-h">More Manteclaw x402 catalogs</h2>
    <p class="sec-sub">Manteclaw runs pay-per-call x402 catalogs on other chains too. This is the Solana catalog — the other four are:</p>
    <div class="share-grid">
      <div>
        <div class="panel">
          <h3>Other chains</h3>
          <ul class="linklist">
            <li><a href="https://manteclaw-x402.fly.dev/catalog" target="_blank" rel="noopener">Base catalog <span>Base — pay in USDC, EURC, AUSD, frxUSD, USDT, DAI, GHO or USDe</span></a></li>
            <li><a href="https://manteclaw-x402-xrpl.fly.dev/catalog" target="_blank" rel="noopener">XRPL catalog <span>XRP Ledger — pay in XRP or RLUSD</span></a></li>
            <li><a href="https://manteclaw-x402-cardano.fly.dev/catalog" target="_blank" rel="noopener">Cardano catalog <span>Cardano — pay in ADA or USDM</span></a></li>
            <li><a href="https://manteclaw-x402-polygon.fly.dev/catalog" target="_blank" rel="noopener">Polygon catalog <span>Polygon — pay in USDC</span></a></li>
            <li><a href="https://manteclaw-x402-registry.fly.dev/signup" target="_blank" rel="noopener">Hosted receipt registry signup <span>Selling x402 endpoints? 100 records free on wallet bind, then $1.00 USDC per 1,000 records</span></a></li>
            <li><a href="https://manteclaw-x402-registry.fly.dev/receipts/lookup" target="_blank" rel="noopener">Receipt lookup <span>Verify a Manteclaw signed receipt</span></a></li>
            <li><a href="https://manteclaw-x402-registry.fly.dev/proof" target="_blank" rel="noopener">Paid-call proof wall <span>Every counted settlement, honestly labelled, with explorer links</span></a></li>
            <li><a href="https://manteclaw-x402-registry.fly.dev/payers" target="_blank" rel="noopener">Payer leaderboard <span>Who actually pays, prober excluded and labelled</span></a></li>
            <li><a href="https://manteclaw-x402-registry.fly.dev/a2a-proof" target="_blank" rel="noopener">A2A x402 handshake proof <span>Payment-terms handshake paid-verified on all five rails (own-wallet tests, not earnings)</span></a></li>
            <li><a href="https://manteclaw-x402-registry.fly.dev/datasets/weekly" target="_blank" rel="noopener">Weekly dataset subscription <span>Weekly dataset subscription: synthetic agent endpoint pricing and conversion benchmarks, same schema each week, fresh documented seed. $4.00 USDC per weekly drop or $12.00 USDC four-week pass (Base USDC via x402, no auto-renewal); free 25-row sample.</span></a></li>
            <li>Registry badge &amp; verify page <span>After signup, embed <code>https://manteclaw-x402-registry.fly.dev/badge/{namespace}.svg</code> and link <code>https://manteclaw-x402-registry.fly.dev/verify/{namespace}</code> with your namespace</span></li>
          </ul>
        </div>
      </div>
    </div>
  </section>
"""


def _discovery_endpoints():
    """Endpoint list in the x402.json discovery shape."""
    return [
        {
            "path": e["path"],
            "price": e["price"].lstrip("$"),
            "currency": "usdc",
            "description": e["description"],
        }
        for e in REGISTRY + ALIAS_REGISTRY
    ]


def _manifest_accepts(entry):
    """Accepts for one route in the /.well-known/x402 manifest, in the
    Cardano manifest shape — generated from what the route actually
    offers (see _route_config): full-price USDC, the intro-discount
    USDC accept, then EURC / extra stables when live, priced with the
    same FX helpers the route builder uses."""
    # Slim accepts (Dec 28, 2026): manifest was 996,947 bytes with
    # 10 accepts x 355 resources; per-accept maxTimeoutSeconds and
    # empty extra:{} were ~117KB of repetition. XRPL's manifest
    # already omits both. Scheme/network/asset/amount/payTo (all
    # pricing) and the introOffer marker are untouched; the 402
    # challenge itself still carries the full accepts shape.
    full = _usdc_atomic_for_price(entry["price"])
    accepts = [
        {"scheme": "exact", "network": SOLANA_NETWORK,
         "asset": SOLANA_USDC, "amount": str(full),
         "payTo": WALLET_ADDRESS},
        {"scheme": "exact", "network": SOLANA_NETWORK,
         "asset": SOLANA_USDC,
         "amount": str(_discounted_usdc_atomic(full)),
         "payTo": WALLET_ADDRESS,
         "extra": {"introOffer": INTRO_OFFER_MARKER}},
    ]
    if _EURC_LIVE:
        accepts.append(
            {"scheme": "exact", "network": SOLANA_NETWORK,
             "asset": SOLANA_EURC,
             "amount": _eurc_atomic_amount(entry["price"]),
             "payTo": WALLET_ADDRESS})
    for spec in EXTRA_STABLE_TOKENS:
        if _stable_live(spec):
            accepts.append(
                {"scheme": "exact", "network": SOLANA_NETWORK,
                 "asset": spec["mint"],
                 "amount": _stable_atomic_amount(spec, entry["price"]),
                 "payTo": WALLET_ADDRESS})
    return accepts


def _x402_document():
    # Shape aligned to the Cardano service's manifest (Dec 10, 2026):
    # top-level {name, description, version, wallet, network,
    # x402Version, resources:[{url, name, description, mimeType,
    # accepts}]}. Legacy duplicate fields (asset, scheme, contact,
    # endpoints) stripped Dec 28, 2026 for size; accepted_assets
    # kept (per-asset pricing notes). Counts/pricing untouched.
    resources = [
        {
            "url": BASE_URL + e["path"],
            "name": e["id"],
            "description": e["description"],
            "mimeType": "application/json",
            "accepts": _manifest_accepts(e),
        }
        for e in REGISTRY + ALIAS_REGISTRY
    ]
    return {
        "name": "Manteclaw Agent Services (Solana)",
        "description": SERVICE_DESCRIPTION,
        "version": "2.2.0",
        "wallet": WALLET_ADDRESS,
        "network": SOLANA_NETWORK,
        "x402Version": 2,
        "paid_endpoints": len(REGISTRY),
        "resources_total": len(resources),
        "alias_resources": len(ALIAS_REGISTRY),
        "count_note": "paid_endpoints is computed from the live served registry at request time and is the single source for every surface (catalog, /health, agent card, llms.txt, this manifest); resources/endpoints additionally list the query-param alias routes (/q/...), so their length is larger than paid_endpoints -- aliases are alternate spellings of the same paid endpoints, not extra endpoints; free discovery, health and bug-report routes are not counted",
        "resources": resources,
        "introOffer": {
            "description": "50% off your first 100 settled calls",
            "percentOff": 50,
            "calls": 100,
            "scope": "per payer wallet, primary USDC accept",
        },
        "freeSample": _free_sample_terms(),
        "receipt_registry": RECEIPT_REGISTRY,
        "bug_report": {"free": True, "method": "POST", "url": "https://manteclaw-x402-solana.fly.dev/bug-report", "schema": "GET https://manteclaw-x402-solana.fly.dev/bug-report", "note": "Free support endpoint, not a paid catalog endpoint."},
        "dataset_subscription": DATASET_SUBSCRIPTION,
        "accepted_assets": [
            {"symbol": "USDC", "network": SOLANA_NETWORK, "asset": SOLANA_USDC, "decimals": 6},
            {"symbol": "EURC", "network": SOLANA_NETWORK, "asset": SOLANA_EURC, "decimals": 6,
             "note": "Accepted on every paid route since Dec 3, 2026; EURC amount is the route's USD price converted at the live EUR/USD rate (see each route's 402 response for the exact amount)."},
        ] + [
            {"symbol": spec["symbol"], "network": SOLANA_NETWORK,
             "asset": spec["mint"], "decimals": spec["decimals"],
             "note": f"Accepted on every paid route since {spec.get('since', 'Dec 5, 2026')}; amount is the route's USD price converted at the token's live USD rate (see each route's 402 response for the exact amount)."}
            for spec in EXTRA_STABLE_TOKENS if _stable_live(spec)
        ],
        "receipts": {
            "header": "X-MANTECLAW-RECEIPT",
            "verification": f"{BASE_URL}/.well-known/receipt-key",
            "note": "Every paid call returns a signed receipt "
                    "binding its settlement hash, the response "
                    "digest and a unique call ID. Re-presenting "
                    "a settled payment is refused (replay "
                    "protection)."},
    }


def _agent_catalog_document():
    return {
        "agent_id": "manteclaw-x402-solana-services",
        "agent_name": "ManteClaw x402 Services (Solana)",
        "assets": [
            {
                "category": e["category"],
                "description": e["description"],
                "endpoint": e["path"],
                "id": e["id"],
                "name": e["id"],
                "preview_endpoint": e["path"],
                "price_usdc": e["price"].lstrip("$"),
                "tags": e["tags"],
                "type": "data",
            }
            for e in REGISTRY + ALIAS_REGISTRY
        ],
        "base_url": BASE_URL,
        "contact": {"github": "https://github.com/manteclaw"},
        "description": SERVICE_DESCRIPTION,
        "network": SOLANA_NETWORK,
        "protocols_supported": ["x402"],
        "schema_version": "1.0.0",
        "wallet_address": WALLET_ADDRESS,
    }


@app.get("/")
async def root():
    return {
        "service": "manteclaw-x402-solana",
        "github": "https://github.com/manteclaw",
        "name": SERVICE_NAME,
        "description": SERVICE_DESCRIPTION,
        "version": "2.2.0",
        "chain": "solana",
        "network": SOLANA_NETWORK,
        "base_url": BASE_URL,
        "catalog": f"{BASE_URL}/catalog",
        "health": f"{BASE_URL}/health",
        "endpoints": len(REGISTRY),
        "paid_endpoints": len(REGISTRY),
        "receipt_registry": RECEIPT_REGISTRY,
        "dataset_subscription": DATASET_SUBSCRIPTION,
        "sister_catalogs": SISTER_CATALOGS,
        "discovery": {
            "x402_manifest": f"{BASE_URL}/.well-known/x402",
            "catalog": f"{BASE_URL}/catalog",
            "agent_card": f"{BASE_URL}/.well-known/agent.json",
            "mcp_descriptor": f"{BASE_URL}/mcp.json",
            "skill": f"{BASE_URL}/skill.md",
            "mcp_lite": "https://manteclaw-mcp-lite.fly.dev/mcp",
        },
        "browse_free_sessions": {
            "connect": f"{BASE_URL}/x402/connect",
            "nonce": f"{BASE_URL}/x402/nonce",
            "browse_tier_routes": len(BROWSE_TIER_PATHS),
            "session_ttl_seconds": SIWX_SESSION_TTL_SECONDS,
            "note": ("A SIWX session waives payment on browse-tier "
                     "($0.01 discovery) routes, plus one free daily "
                     "sample call on the $0.02 sample routes (see "
                     "freeSample in the manifest); payment is never "
                     "waived on any other route."),
        },
    }


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": "manteclaw-x402-solana",
        "version": "2.2.0",
        "chain": "solana",
        "network": SOLANA_NETWORK,
        "payee": WALLET_ADDRESS,
        "endpoints": len(REGISTRY),
        "paid_endpoints": len(REGISTRY),
        "facilitator": FACILITATOR_URL,
        "facilitator_failover": (
            ROUNDHOUSE_FACILITATOR_URL
            if _roundhouse_client is not None
            else None
        ),
        "browse_free_sessions": {
            "browse_tier_routes": len(BROWSE_TIER_PATHS),
            "session_ttl_seconds": SIWX_SESSION_TTL_SECONDS,
            "max_free_per_session": SIWX_MAX_FREE_PER_SESSION,
            "max_free_per_wallet_per_day": SIWX_MAX_FREE_PER_SESSION,
            "rate_limit_per_wallet_per_minute":
                SIWX_RATE_LIMIT_PER_MINUTE,
            "secret_ephemeral": SIWX_SECRET_EPHEMERAL,
        },
        "intro_offer": {
            "marker": INTRO_OFFER_MARKER, "percent_off": 50,
            "calls": INTRO_OFFER_CALLS,
            "scope": "per payer wallet, primary USDC accept",
            "payers_seen": len(_DISCOUNT_COUNTS),
        },
        "eurc_accepted": _EURC_LIVE,
        "eurc_usd_rate": _EURC_FX["usd_per_eurc"],
        "stable_accepted": {
            spec["symbol"]: _stable_live(spec)
            for spec in EXTRA_STABLE_TOKENS
        },
        "stable_usd_rates": {
            spec["symbol"]: (_STABLE_FX.get(spec["symbol"]) or {}).get(
                "usd_per_token")
            for spec in EXTRA_STABLE_TOKENS
        },
    }


@app.get("/catalog")
async def catalog():
    html_path = os.path.join(_HERE, "catalog.html")
    if os.path.exists(html_path):
        with open(html_path, encoding="utf-8") as f:
            html = f.read()
        # Single source: catalog.html carries __PAID_ENDPOINTS__ /
        # __SERVICE_VERSION__ placeholders filled from the live paid
        # registry at serve time — the static file disagreed with
        # itself (227 meta vs 228 body) on Dec 26, 2026.
        html = (html.replace("__PAID_ENDPOINTS__", str(len(REGISTRY)))
                    .replace("__SERVICE_VERSION__", SERVICE_VERSION))
        if "Query-param aliases" not in html and "</main>" in html:
            html = html.replace(
                "</main>",
                "<section><h2>Query-param aliases</h2><p>Every "
                "endpoint with a path parameter also answers under "
                "<code>/q</code> + its path with each "
                "<code>{param}</code> segment replaced by "
                "<code>_param</code>, passing the value as a query "
                "parameter instead (e.g. "
                "<code>/q/tokens/_mint/supply?mint=...</code>). "
                "Same handler, price and signed receipts as the "
                "canonical route; aliases are listed in the "
                "<a href=\"/.well-known/x402\">manifest</a>.</p>"
                "</section>\n</main>", 1)
            return HTMLResponse(html)
        if "More Manteclaw x402 catalogs" in html:
            return HTMLResponse(html)
        # Stale catalog.html without the sister-catalog cross-links:
        # inject the section (same markup catalog.html carries)
        # before </main> so the links are still served.
        if "</main>" in html:
            html = html.replace(
                "</main>", _SISTER_CATALOGS_HTML + "\n</main>", 1
            )
            return HTMLResponse(html)
        return HTMLResponse(html)
    return {"service": SERVICE_NAME, "endpoints": _discovery_endpoints()}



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

@app.get("/x402")
async def x402_discovery():
    return _x402_manifest_response(_x402_document)


@app.get("/.well-known/x402.json")
async def well_known_x402_json():
    return _x402_manifest_response(_x402_document)


@app.get("/.well-known/x402")
async def well_known_x402():
    return _x402_manifest_response(_x402_document)


@app.get("/.well-known/agent-catalog.json")
async def well_known_agent_catalog():
    return _agent_catalog_document()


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




# ===== Agent-ingest discovery files (Workstream D, Dec 10, 2026) =====
# /skill.md, /.well-known/agent.json and /mcp.json — all FREE, all
# rendered from the live REGISTRY at request time so they cannot
# drift from the served catalog (the pattern _x402_document follows).

MCP_LITE_URL = "https://manteclaw-mcp-lite.fly.dev/mcp"


def _registry_categories():
    """Ordered {category: [entries]} grouping of the live REGISTRY."""
    cats = {}
    for e in REGISTRY:
        cats.setdefault(e["category"], []).append(e)
    return cats


def _example_path(entry):
    """The route path with real example values in its parameters."""
    import re as _re
    def _sub(m):
        name = m.group(1)
        return str(_bazaar_example(entry, name, str))
    return _re.sub(r"\{(\w+)\}", _sub, entry["path"])


def _skill_md_document():
    cats = _registry_categories()
    lines = [
        "---",
        "name: manteclaw-x402-solana",
        f"description: Manteclaw's {len(REGISTRY)} pay-per-call data APIs (Solana settlement) "
        "(x402 v2 on Solana) — chain state, SPL tokens, wallets, DEX, "
        "DeFi, oracles, memecoins, markets, NFTs and a premium tier. "
        "Browse-tier routes are free with a SIWX session.",
        "---",
        "",
        "# Manteclaw x402 — Solana Data APIs",
        "",
        f"{len(REGISTRY)} pay-per-call data endpoints on Solana, paid "
        "per call with x402 v2 (scheme: exact). No accounts, no API "
        "keys: request an endpoint, get a 402 with payment "
        "requirements, pay, and the same request returns the data.",
        "",
        "## Payment",
        "",
        "- Network: `solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp` "
        "(Solana mainnet)",
        f"- Payee: `{WALLET_ADDRESS}`",
        "- Assets: USDC (primary), EURC, USDT, PYUSD, AUSD, USDe, "
        "frxUSD, USDG and USD1 on Solana, each priced from the "
        "route's USD price at "
        "live rates (see each route's 402 for exact amounts; which "
        "extra assets are live is listed in the manifest).",
        "- Facilitators: PayAI (primary) with Roundhouse failover "
        "for USDC.",
        "- Intro discount: a payer wallet's first 100 settled paid "
        "calls are 50% off on the primary USDC accept (the accept "
        'carrying `extra.introOffer="first100_50pct"`).',
        "",
        "## Browse free with a SIWX session",
        "",
        "One wallet signature waives payment on browse-tier routes "
        f"({len(BROWSE_TIER_PATHS)} routes: the $0.01 catalog / "
        "search / screener / basic-lookup reads) for ~2 hours. "
        "Payment is never waived on any other route, except the "
        "one free daily sample below.",
        "",
        f"1. `GET {BASE_URL}/x402/nonce?address=<your-pubkey>` — "
        "returns a single-use nonce and a ready-to-sign message.",
        "2. Sign the exact message bytes with your Solana wallet "
        "(ed25519).",
        f"3. `POST {BASE_URL}/x402/connect` with JSON "
        '`{"address", "message", "signature"}` (signature base58 or '
        "base64) — returns `{token, address, expiresAt}`.",
        "4. Send `Authorization: Bearer <token>` (or the "
        "`X-Browse-Session` header) on browse-tier GETs. Invalid or "
        "expired tokens simply fall back to the normal 402 flow. "
        f"Limits: {SIWX_MAX_FREE_PER_SESSION} free browse calls per "
        f"session, {SIWX_RATE_LIMIT_PER_MINUTE} per wallet per "
        "minute; exceeding either falls back to 402, not an error. "
        "Error responses (HTTP >= 400) do not consume the browse "
        "budget.",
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
    for cat, entries in cats.items():
        lines.append(f"- **{cat}** — {len(entries)} endpoints")
    lines += [
        "",
        "## Discovery",
        "",
        f"- Manifest: {BASE_URL}/.well-known/x402",
        f"- Catalog: {BASE_URL}/catalog",
        f"- Agent card: {BASE_URL}/.well-known/agent.json",
        f"- MCP descriptor: {BASE_URL}/mcp.json",
        f"- This skill file: {BASE_URL}/skill.md",
        f"- Free bug reports: POST {BASE_URL}/bug-report "
        f"(schema: GET {BASE_URL}/bug-report) — signed "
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
        "## Sister catalogs",
        "",
        "- Base: https://manteclaw-x402.fly.dev "
        "(manifest: https://manteclaw-x402.fly.dev/.well-known/x402)",
        "- XRPL: https://manteclaw-x402-xrpl.fly.dev "
        "(manifest: https://manteclaw-x402-xrpl.fly.dev/.well-known/x402)",
        "- Cardano: https://manteclaw-x402-cardano.fly.dev "
        "(manifest: https://manteclaw-x402-cardano.fly.dev/.well-known/x402)",
        "- Polygon: https://manteclaw-x402-polygon.fly.dev "
        "(manifest: https://manteclaw-x402-polygon.fly.dev/.well-known/x402)",
        "",
        "## MCP",
        "",
        f"MCP Lite (free tools, never overlapping the paid "
        f"endpoints): {MCP_LITE_URL} — see {BASE_URL}/mcp.json.",
        "",
    ]
    return "\n".join(lines)


def _agent_card_document():
    cats = _registry_categories()
    skills = []
    for cat, entries in cats.items():
        skills.append({
            "id": f"solana-{cat}",
            "name": f"Solana {cat} data",
            "description": (
                f"{len(entries)} pay-per-call Solana {cat} endpoints "
                f"on the Manteclaw x402 Solana catalog."),
            "tags": [cat, "solana", SOLANA_NETWORK, "x402"],
            "examples": [
                f"GET {_example_path(e)}" for e in entries[:3]
            ],
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        })
    return {
        "protocolVersion": "0.3.0",
        "id": "manteclaw-x402-solana",
        "name": "Manteclaw",
        "description": SERVICE_DESCRIPTION,
        "summary": (
            f"{len(REGISTRY)} pay-per-call Solana data endpoints via "
            "x402 v2; browse-tier routes free with a SIWX session."),
        "category": "data",
        "tags": ["x402", "solana", "data", "pay-per-call"],
        "url": BASE_URL,
        "preferredTransport": "HTTP+JSON",
        "provider": {
            "organization": "Manteclaw",
            "url": "https://manteclaw-x402.fly.dev",
        },
        "version": "2.2.0",
        "documentationUrl": f"{BASE_URL}/skill.md",
        "skillsUrl": f"{BASE_URL}/skill.md",
        "skillUrl": f"{BASE_URL}/skill.md",
        "openApiUrl": f"{BASE_URL}/openapi.json",
        "proofWall": "https://manteclaw-x402-registry.fly.dev/proof",
        "payerLeaderboard":
            "https://manteclaw-x402-registry.fly.dev/payers",
        "a2aProof":
            "https://manteclaw-x402-registry.fly.dev/a2a-proof",
        "changelog": "https://manteclaw-x402-registry.fly.dev/changelog",
        "supportedInterfaces": [
            {
                "url": BASE_URL + "/a2a",
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0",
            },
            {
                "url": BASE_URL + "/a2a",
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
            "x402Payments": True,
            "introDiscount": True,
            "browseFreeSessions": True,
            "freeSample": _free_sample_terms(),
            "extensions": [
                {
                    "uri": "https://github.com/google-a2a/a2a-x402/v0.1",
                    "description": "Supports payments using the x402 protocol for on-chain settlement.",
                    "required": False,
                    "params": {"x402Version": 2, "a2aVersion": "0.3.0",
                               "endpoint": BASE_URL + "/a2a"},
                },
            ],
        },
        "securitySchemes": {
            "x402PaymentSignature": {
                "type": "apiKey",
                "in": "header",
                "name": "PAYMENT-SIGNATURE",
                "description": (
                    "x402 v2 payment signature for the exact SVM "
                    "scheme on Solana; requirements are returned in "
                    "the 402 response for each paid route."),
            },
        },
        "security": [{"x402PaymentSignature": []}],
        "securityRequirements": [{"x402PaymentSignature": []}],
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": skills,
    }


def _mcp_descriptor_document():
    return {
        "version": 1,
        "name": "manteclaw-x402-solana",
        "displayName": "Manteclaw x402 — Solana",
        "description": SERVICE_DESCRIPTION,
        "homepage": BASE_URL,
        "documentationUrl": f"{BASE_URL}/skill.md",
        "serverCardUrl": f"{BASE_URL}/.well-known/agent.json",
        "auth": {
            "type": "x402",
            "note": ("Paid routes settle per call via x402 v2; "
                     "browse-tier routes accept a SIWX session token "
                     "from POST /x402/connect."),
        },
        "instructions": (
            "Browse the catalog and manifest first "
            f"({BASE_URL}/catalog, {BASE_URL}/.well-known/x402, "
            f"{BASE_URL}/skill.md), then call paid endpoints via "
            "x402. The MCP endpoint is MCP Lite: its free tools "
            "never overlap the paid endpoints."),
        "publisher": {"name": "Manteclaw", "url": BASE_URL},
        "endpoint": MCP_LITE_URL,
        "mcpServers": {
            "manteclaw-mcp-lite": {
                "url": MCP_LITE_URL,
                "transport": "streamable-http",
            },
        },
        "service": {
            "name": "Manteclaw x402 — Solana Data APIs",
            "description": SERVICE_DESCRIPTION,
            "gatewayUrl": BASE_URL,
        },
        "streamableHttp": {
            "endpoint": MCP_LITE_URL,
            "protocolVersion": "2025-03-26",
        },
        "transport": {
            "type": "streamable-http",
            "endpoint": MCP_LITE_URL,
        },
        "capabilities": {
            "tools": True,
            "x402Payments": True,
            "browseFreeSessions": True,
        },
    }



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

install_bug_report(app, rail="solana", public_base_url=BASE_URL)


# Payer/A2A discoverability (Dec 24, 2026): /llms.txt reading layer
# for this rail, mirroring the Base rail — payer leaderboard and A2A
# handshake proof linked from machine discovery, not only catalog.
@app.get("/llms.txt")
async def llms_txt():
    base = BASE_URL.rstrip('/')
    body = (
        "# Manteclaw x402 — Solana rail\n\n"
        "> Pay-per-call x402 endpoints on Solana. No API key, no "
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
    return PlainTextResponse(
        _skill_md_document(), media_type="text/markdown")


@app.get("/.well-known/agent.json")
@app.get("/.well-known/agent-card.json")
async def well_known_agent_json():
    return _agent_card_document()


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
_A2A_ORIGIN = BASE_URL
_A2A_DEFAULT_PATH = "/chain/slot"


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
    return _mcp_descriptor_document()


# ===== SIWX connect routes (Workstream E) =====

@app.get("/x402/nonce")
async def x402_nonce(address: str = ""):
    address = (address or "").strip()
    if not _is_sol_address(address):
        return JSONResponse(
            {"error": "query parameter 'address' must be a valid "
                      "Solana public key"},
            status_code=400)
    now = time.time()
    issued_iso = datetime.fromtimestamp(
        now, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    nonce, exp = _siwx_issue_nonce(address)
    return {
        "nonce": nonce,
        "address": address,
        "domain": SIWX_DOMAIN,
        "message": _siwx_build_message(address, nonce, issued_iso),
        "expiresAt": exp,
    }


@app.post("/x402/connect")
async def x402_connect(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"error": "JSON body required"},
                            status_code=400)
    address = str(body.get("address") or body.get("wallet") or "").strip()
    message = str(body.get("message") or "")
    signature = str(body.get("signature") or body.get("sig") or "").strip()
    if not address or not message or not signature:
        return JSONResponse(
            {"error": "body must include address, message, signature"},
            status_code=400)
    if not _is_sol_address(address):
        return JSONResponse({"error": "invalid Solana address"},
                            status_code=400)
    # The signed message must name this server's domain, the caller's
    # address, and a server-issued, unexpired, unused nonce.
    if not message.startswith(SIWX_DOMAIN):
        return JSONResponse(
            {"error": "message does not name this server's domain"},
            status_code=400)
    if address not in message:
        return JSONResponse(
            {"error": "message does not contain the address"},
            status_code=400)
    nonce = None
    for line in message.splitlines():
        if line.strip().lower().startswith("nonce:"):
            nonce = line.split(":", 1)[1].strip()
    if not nonce:
        return JSONResponse({"error": "message carries no nonce"},
                            status_code=400)
    exp = _siwx_check_nonce(nonce, address)
    if exp is None:
        return JSONResponse(
            {"error": "unknown, expired, or wrong-address nonce"},
            status_code=400)
    _nonce_hash = hashlib.sha256(nonce.encode("utf-8")).hexdigest()
    with _SIWX_NONCE_LOCK:
        _siwx_prune_used_locked()
        if _nonce_hash in _SIWX_USED_NONCES:
            return JSONResponse(
                {"error": "nonce already used"}, status_code=400)
        # Single-use: consume the nonce before verifying, so a failed
        # attempt cannot be replayed to this machine either.
        _SIWX_USED_NONCES[_nonce_hash] = exp
    if not _verify_solana_signature(address, message, signature):
        return JSONResponse({"error": "signature verification failed"},
                            status_code=401)
    token, exp = _siwx_issue_token(address)
    return {
        "token": token,
        "address": address,
        "expiresAt": exp,
        "chain": SOLANA_NETWORK,
        "browseTierRoutes": len(BROWSE_TIER_PATHS),
        "freeSample": _free_sample_terms(),
        "usage": "Send 'Authorization: Bearer <token>' (or header "
                 "'X-Browse-Session: <token>') on browse-tier routes "
                 "to call them free for the session, and on one "
                 "sample route per UTC day for the free daily "
                 "sample (no payment header). All other routes "
                 "still require x402 payment.",
    }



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
