"""
SIWX-style browse-free sessions for the Cardano x402 server
(Workstream E, Dec 10, 2026 — the Bitrefill Path-1 pattern).

Flow:
  1. GET  /x402/nonce?address=<bech32>  -> a ready-to-sign message
     embedding a single-use server nonce (stored ~10 min).
  2. The wallet signs the message with CIP-30 `signData`, which
     returns a COSE_Sign1 signature + COSE_Key (hex strings).
  3. POST /x402/connect {address, message, signature, key} -> the
     server verifies, in order:
       a. the message is byte-identical to one this server issued
          for that address and the nonce is unexpired/unused;
       b. the COSE_Key's Ed25519 public key hashes (blake2b-224) to
          the payment credential of the claimed address (or to its
          stake credential for reward addresses) — i.e. the signer
          actually controls the address;
       c. the Ed25519 signature is valid over the COSE SigStructure
          ["Signature1", protected, external_aad=b"", payload].
     On success the nonce is consumed (replay protection) and a
     ~2 h session token is issued.
  4. Requests to BROWSE-TIER routes (lowest ADA tier, browse-y
     categories — see is_browse_tier) carrying
     `Authorization: Bearer <token>` (alias header X-Browse-Session)
     are served free by an outer middleware in server-cardano.py.
     Invalid/expired/absent token -> the request falls through to
     the normal x402 payment middleware untouched (402).

Crypto/CBOR situation (verified in the project venv, Dec 10, 2026):
cbor2 5.9.0 and PyNaCl 1.6.2 are installed (pulled in by
pycardano / x402[cardano]) and are now pinned directly in
requirements.txt. pycardano supplies bech32 address decoding and
the blake2b-224 key hash. No verification step is stubbed: every
check above is real, and any failure rejects the connect.

Session token format:
  base64url(JSON {wallet, chain: "cardano", exp}) + "." +
  base64url(HMAC-SHA256(secret, payload_b64))
The secret comes from env SIWX_SESSION_SECRET; if unset it is
generated per-process (SIWX_SECRET_EPHEMERAL=True) — sessions then
die on restart, which is acceptable for this undeployed server but
MUST be set before any real deployment with >1 replica.

Abuse controls (in-memory): max BROWSE_MAX_PER_SESSION free calls
per session token, max BROWSE_MAX_PER_MINUTE per wallet (sliding
60 s window). Exceeding either -> the request falls back to the
normal 402 path (no error, no free service).
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections import deque
from urllib.parse import urlparse

import cbor2
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey
from pycardano import Address

from cardano_lib import NETWORK, PUBLIC_BASE_URL

# ------------------------------------------------------------------
# Config
# ------------------------------------------------------------------

SESSION_TTL_SECONDS = 2 * 60 * 60          # ~2 h, Bitrefill parity
NONCE_TTL_SECONDS = 10 * 60                # ready-to-sign message life
BROWSE_MAX_PER_SESSION = 120
BROWSE_MAX_PER_MINUTE = 30

_secret_env = os.environ.get("SIWX_SESSION_SECRET")
SIWX_SECRET_EPHEMERAL = not _secret_env
_SECRET = (_secret_env or secrets.token_hex(32)).encode()
if SIWX_SECRET_EPHEMERAL:
    print("[siwx] WARNING: SIWX_SESSION_SECRET unset — using an "
          "ephemeral per-process session secret; browse sessions "
          "will not survive a restart.")

_HOST = urlparse(PUBLIC_BASE_URL).hostname or PUBLIC_BASE_URL

# Browse-tier allowlist: path prefixes in browse-y categories.
# Combined with the price predicate (lowest ADA tier only) in
# is_browse_tier — premium/composite routes are never browse-tier
# (none of them are in these prefixes at the lowest tier anyway,
# and the tier predicate excludes them regardless of prefix).
BROWSE_PREFIXES = ("/cardano/", "/ada/", "/dex/", "/market/")


def is_browse_tier(entry) -> bool:
    """Explicit browse predicate: lowest ADA tier (1.2 ADA) AND a
    browse-category path prefix (Cardano chain basics, ADA market
    basics, token/DEX search & trending)."""
    return entry["ada"] == 1.2 and entry["path"].startswith(BROWSE_PREFIXES)


# ------------------------------------------------------------------
# Nonces (single-use, expiring, pruned opportunistically)
# ------------------------------------------------------------------

_nonces = {}  # nonce -> {"address": str, "message": str, "exp": float}


def _prune_nonces(now=None):
    now = time.time() if now is None else now
    for n in [n for n, v in _nonces.items() if v["exp"] < now]:
        _nonces.pop(n, None)


def issue_nonce(address: str) -> dict:
    """Build the SIWX-style sign-in message for `address` and store
    its nonce. Raises ValueError on an undecodable/wrong-network
    address."""
    _parse_address(address)  # validate up front; raises ValueError
    _prune_nonces()
    nonce = secrets.token_hex(16)
    issued = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    expires = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                            time.gmtime(time.time() + NONCE_TTL_SECONDS))
    message = (
        f"{_HOST} wants you to sign in with your Cardano account:\n"
        f"{address}\n"
        f"\n"
        f"Browse Manteclaw x402 Cardano endpoints free for about 2 "
        f"hours. Signing is free and does not authorize any payment "
        f"or transaction.\n"
        f"\n"
        f"URI: {PUBLIC_BASE_URL}\n"
        f"Version: 1\n"
        f"Chain: {NETWORK}\n"
        f"Nonce: {nonce}\n"
        f"Issued At: {issued}\n"
        f"Expiration Time: {expires}"
    )
    _nonces[nonce] = {"address": address, "message": message,
                      "exp": time.time() + NONCE_TTL_SECONDS}
    return {"address": address, "message": message, "nonce": nonce,
            "expires_in": NONCE_TTL_SECONDS,
            "sessionSecretEphemeral": SIWX_SECRET_EPHEMERAL}


def _nonce_of_message(message: str):
    for line in message.splitlines():
        if line.startswith("Nonce: "):
            return line.split(":", 1)[1].strip()
    return None


# ------------------------------------------------------------------
# Address / key binding
# ------------------------------------------------------------------

def _parse_address(address: str) -> Address:
    try:
        addr = Address.from_primitive(address)
    except Exception as e:
        raise ValueError(f"undecodable Cardano address: {e}")
    if NETWORK == "cardano:mainnet" and str(addr.network) != "Network.MAINNET":
        raise ValueError("address is not a mainnet address")
    if NETWORK == "cardano:preprod" and str(addr.network) != "Network.TESTNET":
        raise ValueError("address is not a testnet address")
    return addr


def _key_hash(pubkey: bytes) -> bytes:
    return hashlib.blake2b(pubkey, digest_size=28).digest()


def verify_cip30(address: str, message: str, signature_hex: str,
                 key_hex: str) -> bool:
    """Full CIP-30 data-signature verification. Returns True only if
    the payload embeds `message` exactly, the COSE_Key controls
    `address`, and the Ed25519 signature over the SigStructure is
    valid. Any structural problem returns False (never raises)."""
    try:
        addr = _parse_address(address)

        # --- COSE_Sign1: [protected, unprotected, payload, signature]
        sign1 = cbor2.loads(bytes.fromhex(signature_hex))
        if isinstance(sign1, cbor2.CBORTag):
            if sign1.tag != 18:
                return False
            sign1 = sign1.value
        if not (isinstance(sign1, (list, tuple)) and len(sign1) == 4):
            return False
        protected_bstr, _unprotected, payload, signature = sign1
        if not isinstance(protected_bstr, (bytes, bytearray)):
            return False
        protected = cbor2.loads(protected_bstr) if protected_bstr else {}
        if not isinstance(protected, dict) or protected.get(1) != -8:
            return False  # alg must be EdDSA (-8)
        # The signed payload must embed the exact issued message.
        if payload != message.encode("utf-8"):
            return False
        if not isinstance(signature, (bytes, bytearray)) or len(signature) != 64:
            return False

        # --- COSE_Key: {1: kty=1 OKP, 3: alg=-8, -1: crv=6 Ed25519, -2: x}
        cose_key = cbor2.loads(bytes.fromhex(key_hex))
        if isinstance(cose_key, cbor2.CBORTag):
            cose_key = cose_key.value
        if not isinstance(cose_key, dict):
            return False
        if cose_key.get(1) != 1 or cose_key.get(-1) != 6:
            return False
        pubkey = cose_key.get(-2)
        if not isinstance(pubkey, (bytes, bytearray)) or len(pubkey) != 32:
            return False

        # --- Key <-> address binding: blake2b-224(pubkey) must equal
        # the address's payment credential (base/enterprise/shelley
        # pointer) or, for reward addresses, its stake credential.
        kh = _key_hash(bytes(pubkey))
        candidates = []
        if addr.payment_part is not None:
            candidates.append(addr.payment_part.payload)
        if addr.staking_part is not None:
            candidates.append(addr.staking_part.payload)
        if kh not in candidates:
            return False

        # --- Ed25519 over the COSE SigStructure.
        sig_structure = cbor2.dumps(
            ["Signature1", bytes(protected_bstr), b"", bytes(payload)])
        VerifyKey(bytes(pubkey)).verify(sig_structure, bytes(signature))
        return True
    except (BadSignatureError, ValueError, TypeError, KeyError):
        return False
    except Exception:
        return False


def connect(address: str, message: str, signature_hex: str,
            key_hex: str) -> dict:
    """Validate a connect attempt against an issued nonce and, on
    success, consume the nonce and mint a session token.
    Returns {"ok": True, "token": ..., ...} or {"ok": False, "error": ...}."""
    if not all(isinstance(v, str) and v for v in
               (address, message, signature_hex, key_hex)):
        return {"ok": False, "error": "address, message, signature and key are all required"}
    nonce = _nonce_of_message(message)
    rec = _nonces.get(nonce) if nonce else None
    if rec is None:
        return {"ok": False, "error": "unknown or already-used nonce — request a fresh /x402/nonce"}
    if rec["exp"] < time.time():
        _nonces.pop(nonce, None)
        return {"ok": False, "error": "nonce expired — request a fresh /x402/nonce"}
    if rec["address"] != address or rec["message"] != message:
        return {"ok": False, "error": "message does not match the one issued for this address"}
    if not verify_cip30(address, message, signature_hex, key_hex):
        return {"ok": False, "error": "signature verification failed"}
    _nonces.pop(nonce, None)  # single-use: replay protection
    token, payload = mint_session_token(address)
    return {"ok": True, "token": token, "token_type": "Bearer",
            "wallet": address, "chain": "cardano", "network": NETWORK,
            "expires_at": payload["exp"], "expires_in": SESSION_TTL_SECONDS,
            "usage": "Send 'Authorization: Bearer <token>' (or "
                     "'X-Browse-Session: <token>') on browse-tier "
                     "requests to browse free for the session."}


# ------------------------------------------------------------------
# Session tokens (HMAC-SHA256, stateless)
# ------------------------------------------------------------------

def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64u_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def mint_session_token(wallet: str):
    payload = {"wallet": wallet, "chain": "cardano",
               "exp": int(time.time()) + SESSION_TTL_SECONDS}
    payload_b64 = _b64u(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(_SECRET, payload_b64.encode(), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64u(sig)}", payload


def verify_session_token(token):
    """Returns the payload dict for a valid, unexpired token, else
    None. Never raises."""
    if not token or not isinstance(token, str) or token.count(".") != 1:
        return None
    try:
        payload_b64, sig_b64 = token.split(".")
        expected = hmac.new(_SECRET, payload_b64.encode(),
                            hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64u_decode(sig_b64)):
            return None
        payload = json.loads(_b64u_decode(payload_b64))
        if payload.get("chain") != "cardano" or not payload.get("wallet"):
            return None
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


def session_from_headers(headers) -> dict | None:
    """Extract + verify a session token from Authorization: Bearer
    or the X-Browse-Session alias header."""
    auth = headers.get("authorization") or ""
    token = None
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    if not token:
        token = headers.get("x-browse-session")
    return verify_session_token(token) if token else None


# ------------------------------------------------------------------
# Browse abuse controls (in-memory)
# ------------------------------------------------------------------

_browse_usage = {}  # (wallet, UTC day) -> {"total": int, "window": deque[float]}


def browse_allow(session: dict) -> bool:
    """Record-and-check one free browse call. Keyed wallet+UTC-day,
    NOT session: re-signing must not reset the cap (audit Dec 27,
    2026). True = serve free; False = caller falls back to 402."""
    now = time.time()
    day = int(now // 86400)
    key = (session["wallet"], day)
    rec = _browse_usage.get(key)
    if rec is None:
        if len(_browse_usage) > 500:  # opportunistic prune
            for k in [k for k in _browse_usage if k[1] < day]:
                _browse_usage.pop(k, None)
        rec = _browse_usage[key] = {"total": 0, "window": deque()}
    if rec["total"] >= BROWSE_MAX_PER_SESSION:
        return False
    window = rec["window"]
    while window and window[0] < now - 60:
        window.popleft()
    if len(window) >= BROWSE_MAX_PER_MINUTE:
        return False
    rec["total"] += 1
    window.append(now)
    return True


def browse_refund(session: dict) -> None:
    """Refund one browse call that served no data (error response
    or handler exception, Dec 24, 2026 — same rule as the free
    daily sample): decrement the per-wallet-per-day total and drop
    one per-minute window entry, so errors never consume the
    browse budget."""
    key = (session["wallet"], int(time.time() // 86400))
    rec = _browse_usage.get(key)
    if rec is None:
        return
    if rec["total"] > 0:
        rec["total"] -= 1
    if rec["window"]:
        rec["window"].pop()
