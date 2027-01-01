"""Paid receipt-verification API logic (Dec 21, 2026, Alex approved).

Two operations, exposed as paid x402 endpoints on the Base rail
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



def _json_too_deep(text, limit=128):
    """Iterative bracket-depth scan (string/escape aware) so
    deeply nested JSON is refused before the recursive parser
    can exhaust the C stack (RecursionError is not reliably
    raised by the C scanner)."""
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", "replace")
    depth = 0
    in_str = False
    esc = False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
            if depth > limit:
                return True
        elif ch in "]}":
            depth -= 1
    return False

def strict_parse(text):
    """Parse a receipt document strictly. Raises AmbiguousParse on
    duplicate keys at any object level, precision-losing numbers,
    non-canonical number forms, or invalid JSON."""
    if _json_too_deep(text):
        raise AmbiguousParse("JSON nested too deeply")
    try:
        return json.loads(text,
                          object_pairs_hook=_no_duplicate_keys,
                          parse_int=_strict_int,
                          parse_float=_strict_float,
                          parse_constant=_reject_constant)
    except AmbiguousParse:
        raise
    except RecursionError:
        raise AmbiguousParse("JSON nested too deeply")
    except ValueError as e:
        raise AmbiguousParse(f"not parseable as strict JSON: {e}")


def request_digest(method, path, raw_query, body_bytes):
    """manteclaw-request-digest/v1: SHA-256 over four '\\n'-joined
    lines: METHOD, path, sorted raw query pairs, hex sha256 of
    the body."""
    pairs = sorted(p for p in raw_query.split("&") if p != "") \
        if raw_query else []
    lines = [method.upper(), path, "&".join(pairs),
             hashlib.sha256(body_bytes).hexdigest()]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _b64decode_flexible(text):
    """Base64 / base64url decode tolerant of missing padding and of
    '+' having been turned into a space by query-string encoding.
    Raises ValueError on anything that is not decodable."""
    if len(text) > 131072:
        raise ValueError("base64 input too large")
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
    # Manual normalize: Decimal.normalize() overflows the
    # default context (Emax=999999) on 1e1000000.
    _sign, _digits, _exp = d.as_tuple()
    _digits = list(_digits)
    while len(_digits) > 1 and _digits[-1] == 0:
        _digits.pop(); _exp += 1
    from decimal import Decimal as _Dec
    n = _Dec((_sign, tuple(_digits), _exp))
    # Exponent-expansion guard: 1e1000000 must not materialize a
    # megabyte digit string. Beyond a generous plain range use the
    # normalized scientific form (still unique per value, so
    # 1e1000000 == 10e999999 canonicalize identically).
    if n.adjusted() > 1000 or n.as_tuple().exponent < -1000:
        return format(n, "E")
    return format(n, "f")


def _b64_decode_flexible(text):
    """Base64 decode tolerating whitespace, urlsafe alphabet and
    missing/excess padding. Raises ValueError on anything else."""
    if len(text) > 262144:
        raise ValueError("base64 input too large")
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


def _canon_bytes(obj, key=None, _depth=0):
    if _depth > 64:
        raise ValueError("payment payload nested too deeply")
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
            _canon_bytes(v, _depth=_depth + 1) for v in obj) + b"]"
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
                + b"=" + _canon_bytes(items[k], key=k,
                                      _depth=_depth + 1))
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
    try:
        canon = _canon_bytes(obj) if obj is not None else None
    except Exception:
        canon = None
    if canon is None:
        preimage = _FP_DOMAIN + b"raw:" + \
            value.strip().encode("utf-8")
    else:
        preimage = _FP_DOMAIN + canon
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
    if len(text) > 256:
        raise ValueError("public key input too large")
    if re.fullmatch(r"(0x)?[0-9a-fA-F]{64}", text):
        return bytes.fromhex(text.removeprefix("0x"))
    raw = _b64decode_flexible(text)
    if len(raw) != 32:
        raise ValueError(
            f"public key must decode to 32 bytes, got {len(raw)}")
    return raw


_ED_Q = 2 ** 255 - 19
_ED_D = (-121665 * pow(121666, _ED_Q - 2, _ED_Q)) % _ED_Q
_ED_I = pow(2, (_ED_Q - 1) // 4, _ED_Q)


def _ed_point_strict(data):
    """Canonical prime-order-subgroup Ed25519 point encoding:
    on-curve, y<q, x=0 sign 0, [8]P != identity. Rejects
    small-order keys/R that cofactorless backends may accept."""
    if len(data) != 32:
        return False
    y = int.from_bytes(data, "little") & ((1 << 255) - 1)
    sign = data[31] >> 7
    if y >= _ED_Q:
        return False
    xx = (y*y - 1) * pow(_ED_D*y*y + 1, _ED_Q - 2, _ED_Q) % _ED_Q
    x = pow(xx, (_ED_Q + 3)//8, _ED_Q)
    if (x*x - xx) % _ED_Q != 0:
        x = x * _ED_I % _ED_Q
    if (x*x - xx) % _ED_Q != 0 or (x == 0 and sign):
        return False
    if x & 1 != sign:
        x = _ED_Q - x
    # extended coords, double 3x -> [8]P
    P = (x, y, 1, x*y % _ED_Q)
    for _ in range(3):
        x1, y1, z1, _t = P
        A = x1*x1 % _ED_Q; B = y1*y1 % _ED_Q
        C = 2*z1*z1 % _ED_Q; Dd = (-A) % _ED_Q
        E = ((x1+y1)**2 - A - B) % _ED_Q
        G = (Dd+B) % _ED_Q; F = (G-C) % _ED_Q; H = (Dd-B) % _ED_Q
        P = (E*F % _ED_Q, G*H % _ED_Q, F*G % _ED_Q, E*H % _ED_Q)
    return not (P[0] % _ED_Q == 0 and (P[1]-P[2]) % _ED_Q == 0)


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
    if len(sig) != 64 or not _ed_point_strict(pub_bytes) \
            or not _ed_point_strict(sig[:32]):
        return False
    if int.from_bytes(sig[32:], "little") >= \
            2**252 + 27742317777372353535851937790883648493:
        return False  # non-canonical S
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
    except ImportError:
        pass
    except Exception:
        return False
    return _ed_verify_pure(pub_bytes, sig, data)


def _ed_decode_point(data):
    y = int.from_bytes(data, "little") & ((1 << 255) - 1)
    sign = data[31] >> 7
    if y >= _ED_Q:
        return None
    xx = (y*y - 1) * pow(_ED_D*y*y + 1, _ED_Q - 2, _ED_Q) % _ED_Q
    x = pow(xx, (_ED_Q + 3)//8, _ED_Q)
    if (x*x - xx) % _ED_Q != 0:
        x = x * _ED_I % _ED_Q
    if (x*x - xx) % _ED_Q != 0 or (x == 0 and sign):
        return None
    if x & 1 != sign:
        x = _ED_Q - x
    return (x, y, 1, x*y % _ED_Q)


def _ed_add_ext(P, Q):
    x1, y1, z1, t1 = P
    x2, y2, z2, t2 = Q
    A = (y1-x1)*(y2-x2) % _ED_Q
    B = (y1+x1)*(y2+x2) % _ED_Q
    C = 2*_ED_D*t1*t2 % _ED_Q
    Dd = 2*z1*z2 % _ED_Q
    E, F, G, H = (B-A) % _ED_Q, (Dd-C) % _ED_Q, \
        (Dd+C) % _ED_Q, (B+A) % _ED_Q
    return (E*F % _ED_Q, G*H % _ED_Q, F*G % _ED_Q, E*H % _ED_Q)


def _ed_mul_ext(P, e):
    Q = (0, 1, 1, 0)
    while e:
        if e & 1:
            Q = _ed_add_ext(Q, P)
        P = _ed_add_ext(P, P)
        e >>= 1
    return Q


def _ed_verify_pure(pub_bytes, sig, data):
    """Strict pure-stdlib Ed25519 verify (fallback when no
    crypto library): small-order A/R already rejected by the
    caller; S canonicality likewise."""
    try:
        A = _ed_decode_point(pub_bytes)
        R = _ed_decode_point(sig[:32])
        if A is None or R is None:
            return False
        by = 4 * pow(5, _ED_Q - 2, _ED_Q) % _ED_Q
        base = _ed_decode_point(
            (by | (0 << 255)).to_bytes(32, "little"))
        # base point x is even; decode above yields it directly
        S = int.from_bytes(sig[32:], "little")
        h = int.from_bytes(hashlib.sha512(
            sig[:32] + pub_bytes + data).digest(), "little")
        left = _ed_mul_ext(base, S)
        right = _ed_add_ext(R, _ed_mul_ext(A, h))
        return ((left[0]*right[2] - right[0]*left[2]) % _ED_Q == 0
                and (left[1]*right[2] - right[1]*left[2]) % _ED_Q == 0)
    except Exception:
        return False


# Receipt fields safe and useful to echo in a verdict summary. The
# payer is deliberately excluded: the caller presented the receipt,
# but there is no reason for a verification service to republish who
# paid. pay_to / digests / fingerprint are likewise not echoed.
_SUMMARY_FIELDS = (
    "type", "version", "call_id", "issued_at", "rail", "network",
    "resource", "method", "amount", "asset", "settlement_hash",
    "key_id", "algorithm", "not_bound", "verdict_label", "offer_terms", "offer_sha256",
    "client_reference_sha256", "settled_amount",
    "settled_asset", "amount_source", "intro_offer", "offer_nonce",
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
        "signature_valid": False,
        "issuer_authenticated": False,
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
    # Native-vs-backfilled verdict label (Dec 29, 2026): only a
    # label inside the signed object counts as native. A receipt
    # lacking the field (everything issued before the label
    # existed) reads as backfilled -- provenance not attested at
    # issuance, not a validity failure. The label is only
    # authenticated once the signature verifies (below).
    _label = receipt.get("verdict_label")
    result["verdict_label"] = (
        _label if _label in ("native", "backfilled")
        else "backfilled")
    result["verdict_label_authenticated"] = False
    result["verdict_label_note"] = (
        "native = label bound in the signature at issuance; "
        "backfilled = no label attested at issuance (legacy or "
        "reconstructed record), which is a provenance statement, "
        "not a validity failure.")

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
    result["signature_valid"] = True
    result["verdict_label_authenticated"] = True
    # A caller-supplied key proves only self-consistency: anyone
    # can self-sign a receipt under their own key. `valid` is
    # reserved for the Manteclaw published/default key; a
    # caller-key verdict is reported distinctly so it cannot be
    # quoted as issuer-authenticated.
    trusted = (result["key_source"] != "caller_supplied"
               or result["key_is_manteclaw_published"])
    result["issuer_authenticated"] = bool(trusted)
    if trusted:
        result["valid"] = True
        result["verdict"] = "valid"
    else:
        result["valid"] = False
        result["verdict"] = "valid_under_caller_supplied_key"
        result["note"] = (
            "Signature verifies under the CALLER-SUPPLIED key "
            "only. That does not authenticate the issuer: anyone "
            "can self-sign a receipt under their own key. Supply "
            "the issuer's published key from a trusted source "
            "(for Manteclaw receipts, omit public_key). "
            + _REPLAY_NOTE)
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
