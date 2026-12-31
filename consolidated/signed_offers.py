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
import hashlib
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
class _PureEd25519:
    """RFC 8032 Ed25519 signing fallback (no native deps)."""
    _q = 2**255 - 19
    _l = 2**252 + 27742317777372353535851937790883648493
    _d = (-121665 * pow(121666, _q - 2, _q)) % _q
    _I = pow(2, (_q - 1) // 4, _q)

    def __init__(self, seed):
        h = hashlib.sha512(seed).digest()
        a = int.from_bytes(h[:32], "little")
        a &= (1 << 254) - 8
        a |= 1 << 254
        self._a = a
        self._prefix = h[32:]
        self._pub = self._encode_point(self._scalarmult(self._base(), a))

    @classmethod
    def _xrecover(cls, y):
        xx = (y * y - 1) * pow(cls._d * y * y + 1, cls._q - 2, cls._q)
        x = pow(xx, (cls._q + 3) // 8, cls._q)
        if (x * x - xx) % cls._q != 0:
            x = (x * cls._I) % cls._q
        if x % 2 != 0:
            x = cls._q - x
        return x

    @classmethod
    def _base(cls):
        y = 4 * pow(5, cls._q - 2, cls._q) % cls._q
        return (cls._xrecover(y), y)

    @classmethod
    def _add(cls, P, Q):
        x1, y1 = P; x2, y2 = Q
        t = cls._d * x1 * x2 * y1 * y2 % cls._q
        x3 = (x1 * y2 + x2 * y1) * pow(1 + t, cls._q - 2, cls._q)
        y3 = (y1 * y2 + x1 * x2) * pow(1 - t, cls._q - 2, cls._q)
        return (x3 % cls._q, y3 % cls._q)

    @classmethod
    def _scalarmult(cls, P, e):
        if e == 0:
            return (0, 1)
        Q = cls._scalarmult(P, e // 2)
        Q = cls._add(Q, Q)
        if e & 1:
            Q = cls._add(Q, P)
        return Q

    @classmethod
    def _encode_point(cls, P):
        x, y = P
        bits = [(y >> i) & 1 for i in range(255)] + [x & 1]
        return bytes(sum(bits[i * 8 + j] << j for j in range(8))
                     for i in range(32))

    def public_bytes(self):
        return self._pub

    def sign(self, msg):
        r = int.from_bytes(
            hashlib.sha512(self._prefix + msg).digest(), "little") % self._l
        R = self._encode_point(self._scalarmult(self._base(), r))
        k = int.from_bytes(hashlib.sha512(
            R + self._pub + msg).digest(), "little") % self._l
        S = (r + k * self._a) % self._l
        return R + S.to_bytes(32, "little")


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
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import (
                Ed25519PrivateKey)
            _key = Ed25519PrivateKey.from_private_bytes(seed)
            _pub = _key.public_key().public_bytes(
                serialization.Encoding.Raw,
                serialization.PublicFormat.Raw)
        except Exception:
            _key = _PureEd25519(seed)
            _pub = _key.public_bytes()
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
