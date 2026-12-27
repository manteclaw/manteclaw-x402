"""Paid receipt-verification API logic (Dec 21, 2026, Alex approved).

Two operations, exposed as paid x402 endpoints on the Base rail
and replicated to the Polygon rail Dec 21, 2026
(``GET /receipts/verify`` and ``GET /receipts/status/{call_id}``):

(a) STATELESS verification of a presented Manteclaw-format signed
    receipt, from ANY issuer: the caller supplies the receipt (the
    base64 ``X-MANTECLAW-RECEIPT`` header value, or the raw JSON text)
    and optionally the issuer's Ed25519 public key; without one, our
    published key (``/.well-known/receipt-key``) is used. Verification
    order is exactly the public test-vector pack's reference procedure
    (``x402-receipt-test-vectors/tools/verify_receipt.py``):
    strict-parse gate -> digest recomputation for any bound artifacts
    supplied -> Ed25519 signature. Only public-key material is ever
    used; no signing key and no registry secret is read here.

    Positioning, stated plainly: the reference verifier and test
    vectors are public and free, so self-verification costs nothing.
    This endpoint sells hosted convenience -- one call, no local
    crypto dependency, a structured verdict -- not exclusive access
    to the algorithm.

(b) SETTLEMENT-STATUS lookup by ``call_id`` for receipts WE issued,
    backed by the settlement registry (local + shared). This is the
    part a stateless verifier cannot do: it answers "did this call
    actually settle here, and is the record synced?" Only fields safe
    to publish are returned. In particular the payer is OMITTED
    entirely (not hashed, not truncated -- omitted), the payment
    fingerprint is omitted (it is a retrieval lookup key), and the
    stored receipt itself is never returned (that stays behind the
    payer-authenticated ``GET /receipt``). A ``call_id`` is an
    unguessable UUID, and lookup is by call_id ONLY: a fingerprint or
    settlement hash presented here does not resolve.

Replay boundary: (a) verifies a receipt DOCUMENT. It cannot detect
replay and does not claim the payment settled; (b) is the
registry-backed settlement check for our own receipts.
"""

import base64
import hashlib
import json
import math
import re
import unicodedata
from decimal import Decimal

# Our published receipt verification key (/.well-known/receipt-key).
# Public material only; used as the default when the caller supplies
# no key and the live signer material is unavailable (e.g. local dev
# without the Fly secret). The server passes the live published key
# in when it has it, so a future rotation does not depend on this
# constant.
PUBLISHED_PUBLIC_KEY_B64 = "8v0I3M8fPKVxrF71YOq+2+ILD3CbxINC2WkZmBjq97c="
PUBLISHED_KEY_ID = "manteclaw-receipts-1a52645f3cf3"

MAX_RECEIPT_CHARS = 16384
MAX_BODY_B64_CHARS = 65536

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class AmbiguousParse(ValueError):
    """A receipt document whose field set has no single meaning:
    duplicate keys, or numbers that different honest parsers read
    as different values."""


def _no_duplicate_keys(pairs):
    seen = set()
    for k, _ in pairs:
        if k in seen:
            raise AmbiguousParse(f"duplicate key: {k!r}")
        seen.add(k)
    return dict(pairs)


def _strict_int(token):
    value = int(token)
    try:
        exact = int(float(value)) == value
    except OverflowError:
        exact = False
    if not exact:
        raise AmbiguousParse(
            f"integer not exactly representable as float64: {token}")
    return value


def _strict_float(token):
    value = float(token)
    if not math.isfinite(value):
        raise AmbiguousParse(f"non-finite number: {token}")
    if Decimal(token) != Decimal(value):
        raise AmbiguousParse(f"precision-losing number: {token}")
    return value


def _reject_constant(name):
    raise AmbiguousParse(f"non-canonical number literal: {name}")


def strict_parse(text):
    """Parse a receipt document strictly. Raises AmbiguousParse on
    duplicate keys at any object level, precision-losing numbers,
    non-canonical number forms, or invalid JSON."""
    try:
        return json.loads(text,
                          object_pairs_hook=_no_duplicate_keys,
                          parse_int=_strict_int,
                          parse_float=_strict_float,
                          parse_constant=_reject_constant)
    except AmbiguousParse:
        raise
    except ValueError as e:
        raise AmbiguousParse(f"not parseable as strict JSON: {e}")


def request_digest(method, path, raw_query, body_bytes):
    """manteclaw-request-digest/v1: SHA-256 over four '\\n'-joined
    lines: METHOD, path, sorted raw query pairs, hex sha256 of
    the body."""
    pairs = sorted(raw_query.split("&")) if raw_query else []
    lines = [method.upper(), path, "&".join(pairs),
             hashlib.sha256(body_bytes).hexdigest()]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _b64decode_flexible(text):
    """Base64 / base64url decode tolerant of missing padding and of
    '+' having been turned into a space by query-string encoding.
    Raises ValueError on anything that is not decodable."""
    cleaned = "".join(text.split()).replace(" ", "+")
    cleaned = cleaned.replace("-", "+").replace("_", "/")
    cleaned += "=" * (-len(cleaned) % 4)
    return base64.b64decode(cleaned, validate=True)


# Canonical payment fingerprint v2 (Dec 27, 2026) — identical
# implementation to receipts.py, duplicated so this module
# stays importable standalone. Receipts issued before v2
# carry the legacy exact-header fingerprint; verification
# accepts either recomputation.
_FP_DOMAIN = b"manteclaw-payment-fingerprint/v2\x00"
_HEX_VALUE_RE = re.compile(r"0[xX][0-9a-fA-F]+\Z")
_HEX_BARE_RE = re.compile(r"[0-9a-fA-F]+\Z")
_B64_VALUE_RE = re.compile(r"[A-Za-z0-9+/=_\-]+\Z")
# Field names whose string value is a binary blob in some encoding.
_BINARY_FIELD_KEYS = frozenset({
    "transaction", "signedtransaction", "signed_transaction",
    "tx", "blob", "transactionblob", "transaction_blob",
    "signedtx", "signed_tx",
})
# Field names whose bare-hex value is case-insensitive hex.
_HEX_FIELD_KEYS = frozenset({
    "signature", "nonce", "hash", "transactionhash",
    "transaction_hash", "txhash", "tx_hash", "publickey",
    "public_key",
})


def _canon_decimal(d):
    if d == 0:
        return "0"
    out = format(d.normalize(), "f")
    return out


def _b64_decode_flexible(text):
    """Base64 decode tolerating whitespace, urlsafe alphabet and
    missing/excess padding. Raises ValueError on anything else."""
    compact = re.sub(r"\s+", "", text)
    if not compact or not _B64_VALUE_RE.match(compact):
        raise ValueError("not base64")
    std = compact.translate(str.maketrans("-_", "+/")).rstrip("=")
    if len(std) % 4 == 1:
        raise ValueError("bad base64 length")
    std += "=" * (-len(std) % 4)
    return base64.b64decode(std, validate=True)


def _canon_string(key, value):
    v = unicodedata.normalize("NFC", value)
    lk = key.lower() if isinstance(key, str) else ""
    if _HEX_VALUE_RE.match(v):
        return "0x" + v[2:].lower()
    if lk in _HEX_FIELD_KEYS and len(v) >= 8 and \
            len(v) % 2 == 0 and _HEX_BARE_RE.match(v):
        return v.lower()
    if lk in _BINARY_FIELD_KEYS and len(v) >= 16:
        stripped = re.sub(r"\s+", "", v)
        if len(stripped) % 2 == 0 and _HEX_BARE_RE.match(stripped):
            return stripped.lower()
        try:
            raw = _b64_decode_flexible(v)
        except Exception:
            return v
        return base64.b64encode(raw).decode("ascii")
    return v


def _canon_bytes(obj, key=None):
    """Type-tagged canonical serialization (length-prefixed
    strings, so no concatenation ambiguity; "1" != 1 != true)."""
    if obj is None:
        return b"n"
    if obj is True:
        return b"t"
    if obj is False:
        return b"f"
    if isinstance(obj, Decimal):
        return b"#" + _canon_decimal(obj).encode("ascii")
    if isinstance(obj, int):
        return b"#" + str(obj).encode("ascii")
    if isinstance(obj, str):
        raw = _canon_string(key, obj).encode("utf-8")
        return b"s" + str(len(raw)).encode("ascii") + b":" + raw
    if isinstance(obj, (list, tuple)):
        return b"[" + b",".join(
            _canon_bytes(v) for v in obj) + b"]"
    if isinstance(obj, dict):
        items = {}
        for k, v in obj.items():
            nk = unicodedata.normalize("NFC", str(k))
            items[nk] = v  # NFC-colliding keys: last wins
        parts = []
        for k in sorted(items):
            raw = k.encode("utf-8")
            parts.append(
                b"k" + str(len(raw)).encode("ascii") + b":" + raw
                + b"=" + _canon_bytes(items[k], key=k))
        return b"{" + b",".join(parts) + b"}"
    # Unreachable for JSON-decoded payloads; fail safe, never crash
    # the payment path on an unexpected type.
    raw = repr(obj).encode("utf-8", "replace")
    return b"?" + str(len(raw)).encode("ascii") + b":" + raw


def _reject_constant(name):
    raise ValueError(f"non-JSON constant {name}")


def _parse_payment_json(raw):
    """Parse JSON bytes/str with exact numbers (Decimal for both
    int and float, so 1 / 1.0 / 1e0 canonicalize identically and
    big integers stay exact). Raises on invalid input."""
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw)
        if raw.startswith(b"\xef\xbb\xbf"):
            raw = raw[3:]
    return json.loads(
        raw, parse_float=Decimal, parse_int=Decimal,
        parse_constant=_reject_constant)


def _decode_payment_payload(value):
    """Decoded JSON payload of a payment header value, tolerating
    raw-JSON presentation and base64 encoding variants (padding,
    urlsafe alphabet, embedded whitespace, UTF-16/32 JSON inside
    the base64). None when it does not decode to a JSON
    object/array."""
    v = value.strip()
    if v[:1] in ("{", "["):
        try:
            obj = _parse_payment_json(v)
            return obj if isinstance(obj, (dict, list)) else None
        except Exception:
            return None
    try:
        raw = _b64_decode_flexible(v)
    except Exception:
        return None
    try:
        obj = _parse_payment_json(raw)
    except Exception:
        return None
    return obj if isinstance(obj, (dict, list)) else None


def canonical_payment_fingerprint(value):
    """V2 fingerprint of one payment header value (see block
    comment above)."""
    obj = _decode_payment_payload(value)
    if obj is None:
        preimage = _FP_DOMAIN + b"raw:" + \
            value.strip().encode("utf-8")
    else:
        preimage = _FP_DOMAIN + _canon_bytes(obj)
    return "sha256:" + hashlib.sha256(preimage).hexdigest()


def legacy_payment_fingerprint(value):
    """Pre-v2 fingerprint: SHA-256 of the exact header value.
    Still checked/recorded as an alias so payments settled before
    v2 (and receipts issued with it) remain recognized."""
    return "sha256:" + hashlib.sha256(
        value.encode("utf-8")).hexdigest()



def parse_public_key(value):
    """32 raw Ed25519 public-key bytes from base64 or 64-char hex.
    Raises ValueError otherwise."""
    text = (value or "").strip()
    if re.fullmatch(r"(0x)?[0-9a-fA-F]{64}", text):
        return bytes.fromhex(text.removeprefix("0x"))
    raw = _b64decode_flexible(text)
    if len(raw) != 32:
        raise ValueError(
            f"public key must decode to 32 bytes, got {len(raw)}")
    return raw


def _signature_verifies(receipt, pub_bytes):
    """Verify the receipt's Ed25519 signature per its version's
    published rules (v1: sorted-keys canonical form; v2: exact
    transmitted bytes, key order preserved)."""
    r = dict(receipt)
    sig_field = r.pop("signature", None)
    if not isinstance(sig_field, str):
        return False
    try:
        sig = _b64decode_flexible(sig_field)
    except Exception:
        return False
    if r.get("version") == 1:
        data = json.dumps(r, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False).encode("utf-8")
    else:
        data = json.dumps(r, separators=(",", ":"),
                          ensure_ascii=False).encode("utf-8")
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey)
        Ed25519PublicKey.from_public_bytes(pub_bytes).verify(sig, data)
        return True
    except ImportError:
        pass
    except Exception:
        return False
    try:
        from nacl.signing import VerifyKey
        VerifyKey(pub_bytes).verify(data, sig)
        return True
    except Exception:
        return False


# Receipt fields safe and useful to echo in a verdict summary. The
# payer is deliberately excluded: the caller presented the receipt,
# but there is no reason for a verification service to republish who
# paid. pay_to / digests / fingerprint are likewise not echoed.
_SUMMARY_FIELDS = (
    "type", "version", "call_id", "issued_at", "rail", "network",
    "resource", "method", "amount", "asset", "settlement_hash",
    "key_id", "algorithm", "not_bound",
    "client_reference_sha256",
)

_REPLAY_NOTE = (
    "Stateless document verification only: this verdict says the "
    "receipt is authentic and unambiguous under the key used. It "
    "does not check replay and does not by itself prove settlement. "
    "For a Manteclaw-issued receipt, GET /receipts/status/{call_id} "
    "is the registry-backed settlement check.")


def verify_presented(receipt_input, public_key=None,
                     default_public_key_b64=None,
                     response_body_b64=None, payment_header=None,
                     request_method=None, request_path=None,
                     request_query=None, request_body_b64=None):
    """Verify one presented receipt. Always returns a verdict dict
    (never raises for bad input): an invalid receipt is a successful
    verification result, not a failed call.

    verdict is one of: valid, ambiguous_parse, digest_mismatch,
    bad_signature, input_error.
    """
    checks = {
        "strict_parse": "not_run",
        "response_digest": "not_supplied",
        "request_digest": "not_supplied",
        "payment_fingerprint": "not_supplied",
        "signature": "not_run",
    }
    result = {
        "valid": False,
        "verdict": "input_error",
        "checks": checks,
        "key_source": None,
        "note": _REPLAY_NOTE,
        "free_alternative": (
            "The reference verifier and test vectors are public and "
            "free (github.com/manteclaw/x402-receipt-test-vectors); "
            "this endpoint is hosted convenience, not the only way "
            "to verify."),
    }

    # --- key selection (public-key only) ---
    if public_key:
        try:
            pub_bytes = parse_public_key(public_key)
        except Exception as e:
            result["error"] = f"unusable public_key: {e}"
            return result
        result["key_source"] = "caller_supplied"
    else:
        default_b64 = default_public_key_b64 or PUBLISHED_PUBLIC_KEY_B64
        try:
            pub_bytes = parse_public_key(default_b64)
        except Exception:
            pub_bytes = parse_public_key(PUBLISHED_PUBLIC_KEY_B64)
        result["key_source"] = "manteclaw_published_default"
    result["public_key_fingerprint"] = (
        "sha256:" + hashlib.sha256(pub_bytes).hexdigest()[:12])
    result["key_is_manteclaw_published"] = (
        pub_bytes == parse_public_key(PUBLISHED_PUBLIC_KEY_B64))

    # --- receipt input: base64 header value or raw JSON text ---
    text_in = (receipt_input or "").strip()
    if not text_in:
        result["error"] = (
            "query parameter 'receipt' is required: the base64 "
            "X-MANTECLAW-RECEIPT header value (URL-encoded), or the "
            "raw receipt JSON text")
        return result
    if len(text_in) > MAX_RECEIPT_CHARS:
        result["error"] = (
            f"receipt input exceeds {MAX_RECEIPT_CHARS} characters")
        return result
    if text_in.startswith("{"):
        raw_text = text_in
        result["input_format"] = "raw_json"
    else:
        try:
            raw_text = _b64decode_flexible(text_in).decode("utf-8")
        except Exception as e:
            result["error"] = (
                f"receipt is neither raw JSON nor decodable base64: {e}")
            return result
        result["input_format"] = "base64_header"

    # (1) strict-parse gate -- before any digest or signature check
    try:
        receipt = strict_parse(raw_text)
    except AmbiguousParse as e:
        checks["strict_parse"] = "rejected"
        result["verdict"] = "ambiguous_parse"
        result["error"] = str(e)
        return result
    if not isinstance(receipt, dict):
        checks["strict_parse"] = "rejected"
        result["verdict"] = "ambiguous_parse"
        result["error"] = "receipt is not a JSON object"
        return result
    checks["strict_parse"] = "passed"
    result["receipt"] = {
        k: receipt.get(k) for k in _SUMMARY_FIELDS if k in receipt}

    # (2) digest recomputation over supplied bound artifacts
    def _digest_mismatch(field, recomputed):
        checks[field] = "mismatch"
        result["verdict"] = "digest_mismatch"
        result["error"] = (
            f"{field} does not match the signed receipt field")
        result["recomputed"] = {field: recomputed}
        return result

    if response_body_b64 is not None:
        if len(response_body_b64) > MAX_BODY_B64_CHARS:
            result["error"] = "response_body_b64 too large"
            return result
        try:
            body = _b64decode_flexible(response_body_b64)
        except Exception as e:
            result["error"] = f"response_body_b64 not base64: {e}"
            return result
        actual = hashlib.sha256(body).hexdigest()
        if receipt.get("response_sha256") != actual:
            return _digest_mismatch("response_digest", actual)
        checks["response_digest"] = "match"

    if request_method is not None or request_path is not None:
        if not request_method or not request_path:
            result["error"] = (
                "request_method and request_path must be supplied "
                "together for the request-digest check")
            return result
        req_body = b""
        if request_body_b64 is not None:
            if len(request_body_b64) > MAX_BODY_B64_CHARS:
                result["error"] = "request_body_b64 too large"
                return result
            try:
                req_body = _b64decode_flexible(request_body_b64)
            except Exception as e:
                result["error"] = f"request_body_b64 not base64: {e}"
                return result
        actual = request_digest(request_method, request_path,
                                request_query or "", req_body)
        if receipt.get("request_sha256") != actual:
            return _digest_mismatch("request_digest", actual)
        checks["request_digest"] = "match"

    if payment_header is not None:
        actual = canonical_payment_fingerprint(payment_header)
        legacy = legacy_payment_fingerprint(payment_header)
        if receipt.get("payment_fingerprint") not in (actual, legacy):
            return _digest_mismatch("payment_fingerprint", actual)
        checks["payment_fingerprint"] = "match"

    # (3) Ed25519 signature
    if not _signature_verifies(receipt, pub_bytes):
        checks["signature"] = "rejected"
        result["verdict"] = "bad_signature"
        result["error"] = (
            "Ed25519 signature does not verify against the "
            + ("caller-supplied" if result["key_source"]
               == "caller_supplied" else "Manteclaw published")
            + " public key")
        return result
    checks["signature"] = "verified"
    result["valid"] = True
    result["verdict"] = "valid"
    return result


def settlement_status(call_id, receipts_module):
    """Registry-backed settlement status for one Manteclaw-issued
    receipt, by call_id ONLY. Returns only publishable fields: no
    payer, no payment fingerprint, no stored receipt, no secret.

    ``receipts_module`` is the rail's receipts module (injected so
    this file stays importable and testable on its own)."""
    cid = (call_id or "").strip()
    base = {
        "call_id": cid or None,
        "found": False,
        "settled": False,
        "note": (
            "Registry-backed status for Manteclaw-issued receipts "
            "only. Payer identity is never returned. The signed "
            "receipt itself is retrieved via the payer-authenticated "
            "GET /receipt, not here."),
    }
    if not _UUID_RE.match(cid):
        base["error"] = "call_id must be a UUID"
        return base
    if receipts_module is None:
        base["error"] = "receipt registry unavailable on this rail"
        return base
    try:
        rec, source = receipts_module._find_record(cid)
    except Exception:
        base["error"] = "receipt registry lookup failed"
        return base
    # _find_record also resolves fingerprints / settlement hashes;
    # this endpoint is call_id-only, so a record found under any
    # other key is reported as not found.
    if rec is None or rec.get("call_id") != cid:
        return base
    receipt = {}
    try:
        receipt = receipts_module._receipt_of(rec) or {}
    except Exception:
        receipt = {}
    try:
        temporal = receipts_module._temporal_fields(rec, source)
    except Exception:
        temporal = {}
    try:
        rail = receipts_module._rail_of(rec)
    except Exception:
        rail = receipt.get("rail")
    base.update({
        "found": True,
        "settled": True,
        "rail": rail,
        "network": rec.get("network") or receipt.get("network"),
        "resource": rec.get("resource") or receipt.get("resource"),
        "method": receipt.get("method"),
        "amount": receipt.get("amount"),
        "asset": receipt.get("asset"),
        "pay_to": receipt.get("pay_to"),
        "settlement_hash": rec.get("settlement_hash")
        or receipt.get("settlement_hash"),
        "settlement_time": temporal.get("settlement_time")
        or rec.get("settlement_time") or rec.get("ts"),
        "sync_status": temporal.get("sync_status"),
        "shared_registry_confirmed": temporal.get(
            "shared_registry_confirmed"),
        "receipt_stored": bool(rec.get("receipt")),
        "receipt_version": receipt.get("version"),
        "key_id": receipt.get("key_id"),
    })
    return base
