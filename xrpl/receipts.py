"""
Manteclaw x402 — signed call receipts + used-settlement registry.

Every paid x402 call returns a signed receipt in the
``X-MANTECLAW-RECEIPT`` response header (base64-encoded JSON). The
receipt binds, under one Ed25519 signature:

  - the settlement transaction hash,
  - the SHA-256 digest of the exact response body bytes served,
  - a unique call ID,
  - plus rail / network / resource / amount / asset / payer / payTo /
    timestamp / payment fingerprint / signing key ID.

One dedicated Ed25519 keypair serves every rail. The private key
arrives ONLY via the ``RECEIPT_SIGNING_KEY`` environment variable
(a Fly secret holding the base64 of the raw 32-byte seed). If the key
is absent or unusable, receipts are disabled and the server behaves
exactly as before — a secrets problem can never take a rail down.
The public key is published at ``/.well-known/receipt-key``.

Replay protection: before the payment middleware runs, the payment
header's fingerprint (SHA-256 of the exact header value) is checked
against a persisted append-only registry of settled payments
(``used_settlements.jsonl``). A hit is refused with HTTP 402 and a
``payment_replay_detected`` error body — no verify, no settle, no paid
response. After a successful settlement the fingerprint + settlement
hash are recorded. Storage: ``RECEIPTS_DIR`` when set (a Fly volume
mounted at /data in production), else /data when present, else a
machine-local ``.receipts`` directory next to this file (ephemeral
across deploys — the registry is a fast refusal layer; the payment
schemes themselves are single-use on-chain, so a replayed payment
cannot settle twice regardless).

Canonical form for signing: the receipt object WITHOUT the
``signature`` field, serialized as JSON with sorted keys and
separators (",", ":"), UTF-8 encoded. The signature is Ed25519 over
those bytes, base64-encoded in the ``signature`` field.
"""

import base64
import hashlib
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone

RECEIPT_HEADER = "x-manteclaw-receipt"

_SIGNER = None          # (sign_callable, pub_bytes) once loaded
_SIGNER_TRIED = False

_RAIL_BY_NETWORK_PREFIX = (
    ("eip155:8453", "base"),
    ("eip155:137", "polygon"),
    ("solana:", "solana"),
    ("xrpl:", "xrpl"),
    ("cardano:", "cardano"),
)


def rail_for_network(network, default):
    if network:
        for prefix, rail in _RAIL_BY_NETWORK_PREFIX:
            if network.startswith(prefix):
                return rail
    return default


def _load_signer():
    global _SIGNER, _SIGNER_TRIED
    if _SIGNER_TRIED:
        return _SIGNER
    _SIGNER_TRIED = True
    raw = os.environ.get("RECEIPT_SIGNING_KEY", "").strip()
    if not raw:
        return None
    try:
        seed = base64.b64decode(raw)
        if len(seed) != 32:
            return None
    except Exception:
        return None
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
        )
        sk = Ed25519PrivateKey.from_private_bytes(seed)
        pub = sk.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        _SIGNER = (sk.sign, pub)
        return _SIGNER
    except Exception:
        pass
    try:
        from nacl.signing import SigningKey
        sk = SigningKey(seed)
        pub = bytes(sk.verify_key)
        _SIGNER = (lambda data: sk.sign(data).signature, pub)
        return _SIGNER
    except Exception:
        return None


def signer_ready():
    return _load_signer() is not None


def key_id():
    s = _load_signer()
    if not s:
        return None
    return "manteclaw-receipts-" + hashlib.sha256(s[1]).hexdigest()[:12]


def public_material():
    """Verification material for /.well-known/receipt-key (None when
    receipts are disabled)."""
    s = _load_signer()
    if not s:
        return None
    return {
        "service": "Manteclaw x402 signed call receipts",
        "algorithm": "Ed25519",
        "key_id": key_id(),
        "public_key": base64.b64encode(s[1]).decode(),
        "public_key_format": "raw 32-byte Ed25519 public key, base64",
        "receipt_header": "X-MANTECLAW-RECEIPT",
        "receipt_format": (
            "base64-encoded JSON object. Its 'signature' field is the "
            "base64 Ed25519 signature over the canonical form of the "
            "receipt object without the 'signature' field."),
        "canonical_form": (
            "JSON, sorted keys, separators (\",\", \":\"), UTF-8"),
        "verify_steps": [
            "Base64-decode the X-MANTECLAW-RECEIPT response header.",
            "Remove the 'signature' field and re-serialize the rest "
            "in the canonical form above.",
            "Verify the Ed25519 signature against this public key.",
            "Check 'response_sha256' equals SHA-256 of the response "
            "body bytes you received.",
            "Check 'settlement_hash' matches the on-chain settlement "
            "transaction for the payment you made.",
        ],
        "replay_protection": (
            "Every settled payment is recorded in a used-settlement "
            "registry keyed by the payment's fingerprint; "
            "re-presenting the same payment is refused with HTTP 402 "
            "(error 'payment_replay_detected') and no paid response. "
            "The payment schemes are also single-use on-chain."),
    }


# ===== used-settlement registry =====

class _Registry:
    def __init__(self):
        self._lock = threading.Lock()
        self._by_fp = {}
        self._by_tx = {}
        self.path = None
        self.storage = "unavailable"
        here = os.path.dirname(os.path.abspath(__file__))
        candidates = []
        env_dir = os.environ.get("RECEIPTS_DIR", "").strip()
        if env_dir:
            candidates.append(env_dir)
        candidates.append("/data")
        candidates.append(os.path.join(here, ".receipts"))
        for cand in candidates:
            try:
                os.makedirs(cand, exist_ok=True)
                path = os.path.join(cand, "used_settlements.jsonl")
                if os.path.exists(path):
                    with open(path, "r", encoding="utf-8") as f:
                        for line in f:
                            line = line.strip()
                            if not line:
                                continue
                            try:
                                rec = json.loads(line)
                            except Exception:
                                continue
                            self._by_fp[rec["fingerprint"]] = rec
                            if rec.get("settlement_hash"):
                                self._by_tx[rec["settlement_hash"]] = rec
                with open(path, "a", encoding="utf-8"):
                    pass
                self.path = path
                self.storage = ("fly-volume:" + cand if cand == "/data"
                                or cand == env_dir else
                                "machine-local:" + cand)
                break
            except Exception:
                continue

    def is_used(self, fingerprint):
        return fingerprint in self._by_fp

    def tx_known(self, tx_hash):
        return tx_hash in self._by_tx

    def record(self, rec):
        with self._lock:
            if rec["fingerprint"] in self._by_fp:
                return False
            self._by_fp[rec["fingerprint"]] = rec
            if rec.get("settlement_hash"):
                self._by_tx[rec["settlement_hash"]] = rec
            if self.path:
                try:
                    with open(self.path, "a", encoding="utf-8") as f:
                        f.write(json.dumps(rec, separators=(",", ":"),
                                           sort_keys=True) + "\n")
                        f.flush()
                        os.fsync(f.fileno())
                except Exception:
                    pass
            return True


_REGISTRY = None


def _registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = _Registry()
    return _REGISTRY


def registry_storage():
    return _registry().storage


def fingerprint_from_headers(headers):
    """SHA-256 of the exact payment header value presented. A replay
    re-presents the identical header, so the fingerprint matches; a
    new payment always carries a fresh nonce/signature."""
    for name in ("payment-signature", "x-payment"):
        try:
            value = headers.get(name)
        except Exception:
            value = None
        if value:
            return "sha256:" + hashlib.sha256(
                value.encode("utf-8")).hexdigest()
    return None


def is_used(fingerprint):
    return _registry().is_used(fingerprint)


def replay_body(fingerprint):
    return {
        "x402Version": 2,
        "error": "payment_replay_detected",
        "message": (
            "This payment has already settled a paid call and cannot "
            "be used again. No second charge was made and no paid "
            "response is served for a replayed payment. If your "
            "earlier call's response was lost, its settlement is "
            "final on-chain; make a new payment for a new call."),
        "payment_fingerprint": fingerprint,
    }


def _accepted_terms(request_headers):
    """Best-effort decode of the payment payload's accepted terms."""
    for name in ("payment-signature", "x-payment"):
        value = None
        try:
            value = request_headers.get(name)
        except Exception:
            pass
        if not value:
            continue
        try:
            payload = json.loads(base64.b64decode(value))
        except Exception:
            continue
        if isinstance(payload, dict):
            acc = payload.get("accepted")
            if isinstance(acc, dict):
                return acc
    return {}


def issue_receipt(*, rail_default, network_hint, resource, method,
                  response_body, settle, accepted, fingerprint,
                  pay_to_default):
    s = _load_signer()
    if not s:
        return None
    sign, pub = s
    network = settle.get("network") or accepted.get("network") \
        or network_hint
    receipt = {
        "type": "manteclaw-x402-receipt",
        "version": 1,
        "call_id": str(uuid.uuid4()),
        "issued_at": datetime.fromtimestamp(
            time.time(), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rail": rail_for_network(network, rail_default),
        "network": network,
        "resource": resource,
        "method": method,
        "amount": settle.get("amount") or accepted.get("amount"),
        "asset": accepted.get("asset"),
        "pay_to": accepted.get("payTo") or accepted.get("pay_to")
        or pay_to_default,
        "payer": settle.get("payer"),
        "settlement_hash": settle.get("transaction"),
        "response_sha256": hashlib.sha256(response_body).hexdigest(),
        "payment_fingerprint": fingerprint,
        "key_id": key_id(),
        "algorithm": "Ed25519",
    }
    canonical = json.dumps(receipt, sort_keys=True,
                           separators=(",", ":"),
                           ensure_ascii=False).encode("utf-8")
    receipt["signature"] = base64.b64encode(sign(canonical)).decode()
    return receipt


def header_value(receipt):
    return base64.b64encode(json.dumps(
        receipt, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")).decode()


async def _read_body(response):
    body = getattr(response, "body", None)
    if isinstance(body, (bytes, bytearray)):
        return bytes(body)
    chunks = []
    async for chunk in response.body_iterator:
        chunks.append(chunk if isinstance(chunk, bytes)
                      else chunk.encode("utf-8"))
    return b"".join(chunks)


async def attach(request, response, *, rail_default, network_hint=None,
                 pay_to_default=None):
    """Attach a signed receipt to a settled paid response and record
    the settlement in the used-settlement registry. Never raises and
    never alters the body: any failure returns the response as-is."""
    try:
        if not signer_ready():
            return response
        pr = (response.headers.get("payment-response")
              or response.headers.get("x-payment-response"))
        if not pr:
            return response
        try:
            settle = json.loads(base64.b64decode(pr))
        except Exception:
            return response
        if not isinstance(settle, dict) or not settle.get("success", True):
            return response
        tx_hash = settle.get("transaction")
        if not tx_hash:
            return response
        fingerprint = fingerprint_from_headers(request.headers)
        if not fingerprint:
            return response
        reg = _registry()
        if reg.tx_known(tx_hash):
            return response
        body = await _read_body(response)
        accepted = _accepted_terms(request.headers)
        receipt = issue_receipt(
            rail_default=rail_default, network_hint=network_hint,
            resource=request.url.path, method=request.method,
            response_body=body, settle=settle, accepted=accepted,
            fingerprint=fingerprint, pay_to_default=pay_to_default)
        if receipt is None:
            return response
        reg.record({
            "fingerprint": fingerprint,
            "settlement_hash": tx_hash,
            "call_id": receipt["call_id"],
            "ts": receipt["issued_at"],
            "network": receipt["network"],
            "resource": receipt["resource"],
        })
        from starlette.responses import Response as _Resp
        headers = {k: v for k, v in response.headers.items()
                   if k.lower() not in ("content-length",)}
        headers[RECEIPT_HEADER] = header_value(receipt)
        return _Resp(content=body, status_code=response.status_code,
                     headers=headers,
                     media_type=response.media_type)
    except Exception:
        return response
