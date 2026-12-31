"""x402 Offer & Receipt extension: signed offers (Dec 30, 2026).

Implements extensions["offer-receipt"].info.offers[] per
x402-foundation/x402 specs/extensions/extension-offer-and-receipt.md
(pinned Dec 30, 2026; wire shape declared unstable upstream).
JWS EdDSA format so one dedicated Ed25519 key covers EVM and
non-EVM rails alike. Private seed arrives only via the
OFFER_SIGNING_KEY env var (Fly secret, base64 raw 32-byte seed),
never the payTo wallet key. Absent/unusable key disables offers
fail-soft. Public key published via /.well-known/did.json
(did:web:manteclaw-x402.fly.dev#offer-key-1) and embedded as jwk.
"""
import base64
import json
import os
import time

KID = "did:web:manteclaw-x402.fly.dev#offer-key-1"
_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "properties": {"offers": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "format": {"type": "string", "const": "jws"},
            "acceptIndex": {"type": "integer"},
            "signature": {"type": "string",
                          "description": "JWS compact serialization "
                                         "containing the offer payload"}},
        "required": ["format", "signature"]}}},
    "required": ["offers"],
}
_key = None
_pub = None
_tried = False


def _b64u(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _load():
    global _key, _pub, _tried
    if _tried:
        return _key
    _tried = True
    raw = os.environ.get("OFFER_SIGNING_KEY", "").strip()
    if not raw:
        return None
    try:
        seed = base64.b64decode(raw)
        if len(seed) != 32:
            return None
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey)
        _key = Ed25519PrivateKey.from_private_bytes(seed)
        _pub = _key.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw)
    except Exception:
        _key = None
    return _key


def _jwk():
    return {"kty": "OKP", "crv": "Ed25519", "x": _b64u(_pub),
            "kid": KID, "alg": "EdDSA", "use": "sig"}


def did_document():
    if _load() is None:
        return None
    return {
        "@context": ["https://www.w3.org/ns/did/v1",
                     "https://w3id.org/security/suites/jws-2020/v1"],
        "id": "did:web:manteclaw-x402.fly.dev",
        "verificationMethod": [{
            "id": KID, "type": "JsonWebKey2020",
            "controller": "did:web:manteclaw-x402.fly.dev",
            "publicKeyJwk": _jwk()}],
        "assertionMethod": [KID],
    }


def add_signed_offers(terms):
    """Mutate a 402 terms dict adding signed offers. True if added."""
    if _load() is None or not isinstance(terms, dict):
        return False
    accepts = terms.get("accepts") or []
    resource = (terms.get("resource") or {}).get("url")
    if not accepts or not resource:
        return False
    ext = terms.setdefault("extensions", {})
    if not isinstance(ext, dict) or "offer-receipt" in ext:
        return False
    header = _b64u(json.dumps(
        {"alg": "EdDSA", "kid": KID, "jwk": _jwk()},
        separators=(",", ":")).encode())
    offers = []
    now = int(time.time())
    for i, acc in enumerate(accepts):
        if not isinstance(acc, dict):
            continue
        try:
            timeout = int(acc.get("maxTimeoutSeconds") or 300)
        except Exception:
            timeout = 300
        payload = {
            "version": 1,
            "resourceUrl": resource,
            "scheme": acc.get("scheme", "exact"),
            "network": acc.get("network", ""),
            "asset": acc.get("asset", ""),
            "payTo": acc.get("payTo", ""),
            "amount": str(acc.get("amount", "")),
            "validUntil": now + max(60, timeout),
        }
        signing_input = header + "." + _b64u(json.dumps(
            payload, separators=(",", ":")).encode())
        sig = _key.sign(signing_input.encode())
        offers.append({"format": "jws", "acceptIndex": i,
                       "signature": signing_input + "." + _b64u(sig)})
    if not offers:
        return False
    ext["offer-receipt"] = {"info": {"offers": offers},
                            "schema": _SCHEMA}
    return True
