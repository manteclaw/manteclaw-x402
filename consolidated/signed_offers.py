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
    """RFC 8032 Ed25519 signing fallback (no native deps).

    Extended twisted-Edwards coordinates (Dec 30, 2026 latency fix):
    the affine version did two modular inversions per point add,
    ~140ms per signature, >1s on a 13-accept 402. Extended coords
    need one inversion per encode only.
    """
    _q = 2**255 - 19
    _l = 2**252 + 27742317777372353535851937790883648493
    _d = (-121665 * pow(121666, _q - 2, _q)) % _q
    _d2 = (2 * _d) % _q
    _I = pow(2, (_q - 1) // 4, _q)
    _base_point = None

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
        if cls._base_point is None:
            y = 4 * pow(5, cls._q - 2, cls._q) % cls._q
            x = cls._xrecover(y)
            cls._base_point = (x, y, 1, x * y % cls._q)
        return cls._base_point

    @classmethod
    def _add(cls, P, Q):
        q, d2 = cls._q, cls._d2
        x1, y1, z1, t1 = P
        x2, y2, z2, t2 = Q
        a = (y1 - x1) * (y2 - x2) % q
        b = (y1 + x1) * (y2 + x2) % q
        c = d2 * t1 * t2 % q
        d = 2 * z1 * z2 % q
        e, f, g, h = b - a, d - c, d + c, b + a
        return (e * f % q, g * h % q, f * g % q, e * h % q)

    @classmethod
    def _double(cls, P):
        q = cls._q
        x1, y1, z1, _ = P
        a = x1 * x1 % q
        b = y1 * y1 % q
        c = 2 * z1 * z1 % q
        d = -a % q
        e = ((x1 + y1) * (x1 + y1) - a - b) % q
        g = (d + b) % q
        f = (g - c) % q
        h = (d - b) % q
        return (e * f % q, g * h % q, f * g % q, e * h % q)

    @classmethod
    def _scalarmult(cls, P, e):
        Q = (0, 1, 1, 0)
        for bit in bin(e)[2:]:
            Q = cls._double(Q)
            if bit == "1":
                Q = cls._add(Q, P)
        return Q

    @classmethod
    def _encode_point(cls, P):
        x, y, z, _ = P
        inv_z = pow(z, cls._q - 2, cls._q)
        x = x * inv_z % cls._q
        y = y * inv_z % cls._q
        return (y | ((x & 1) << 255)).to_bytes(32, "little")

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


# Offer cache (Dec 30, 2026 latency fix): offers commit to terms
# that are static per endpoint and stay valid until validUntil, so
# re-signing identical terms on every unpaid probe is waste. Reuse
# until 60s before the earliest expiry. Bounded; cleared wholesale.
_offer_cache = {}
_OFFER_CACHE_MAX = 4096
_header_cache = None


def _jws_header():
    global _header_cache
    if _header_cache is None:
        _header_cache = _b64u(json.dumps(
            {"alg": "EdDSA", "kid": KID, "jwk": _jwk()},
            separators=(",", ":")).encode())
    return _header_cache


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
    now = int(time.time())
    cache_key = None
    try:
        cache_key = (resource, tuple(
            (a.get("scheme", "exact"), a.get("network", ""),
             a.get("asset", ""), a.get("payTo", ""),
             str(a.get("amount", "")),
             int(a.get("maxTimeoutSeconds") or 300),
             str((a.get("extra") or {}).get("introOffer", "")) if isinstance(a.get("extra"), dict) else "",
             str((a.get("extra") or {}).get("offerNonce", "")) if isinstance(a.get("extra"), dict) else "")
            if isinstance(a, dict) else None for a in accepts))
        hit = _offer_cache.get(cache_key)
        if hit is not None and now < hit[0]:
            ext["offer-receipt"] = {
                "info": {"offers": [dict(o) for o in hit[1]]},
                "schema": _SCHEMA}
            return True
    except Exception:
        cache_key = None
    header = _jws_header()
    offers = []
    earliest_expiry = None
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
        _extra = acc.get("extra") if isinstance(acc.get("extra"), dict) else {}
        if _extra.get("introOffer"):
            payload["introOffer"] = _extra["introOffer"]
        if _extra.get("offerNonce"):
            payload["nonce"] = _extra["offerNonce"]
        signing_input = header + "." + _b64u(json.dumps(
            payload, separators=(",", ":")).encode())
        sig = _key.sign(signing_input.encode())
        offers.append({"format": "jws", "acceptIndex": i,
                       "signature": signing_input + "." + _b64u(sig)})
        if earliest_expiry is None or payload["validUntil"] < earliest_expiry:
            earliest_expiry = payload["validUntil"]
    if not offers:
        return False
    if cache_key is not None and earliest_expiry is not None:
        if len(_offer_cache) >= _OFFER_CACHE_MAX:
            _offer_cache.clear()
        _offer_cache[cache_key] = (
            earliest_expiry - 60, [dict(o) for o in offers])
    ext["offer-receipt"] = {"info": {"offers": offers},
                            "schema": _SCHEMA}
    return True


def verify_key_pin(did_doc, pinned_kid=KID, pinned_jwk=None):
    """Fail-closed pin check (Jan 1 2027, rayehoid): pinned kid,
    did.json verificationMethod and (if given) pinned JWK must all
    agree, else refuse. Returns (ok, reason)."""
    try:
        methods = did_doc.get("verificationMethod") or []
        match = [m for m in methods if m.get("id") == pinned_kid]
        if len(match) != 1:
            return False, "pinned_kid_not_unique_in_did"
        if pinned_kid not in (did_doc.get("assertionMethod") or []):
            return False, "pinned_kid_not_assertion_method"
        jwk = match[0].get("publicKeyJwk") or {}
        if pinned_jwk is not None and jwk.get("x") != pinned_jwk.get("x"):
            return False, "did_jwk_disagrees_with_pin"
        if _load() is not None and jwk.get("x") != _jwk().get("x"):
            return False, "did_jwk_disagrees_with_signer"
        return True, "pin_agrees"
    except Exception:
        return False, "pin_check_error_fail_closed"
