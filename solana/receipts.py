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

Receipt persistence + retrieval (Dec 19, 2026, advisement item 1):
the registry record for each settled call also stores the full signed
receipt (its ``X-MANTECLAW-RECEIPT`` header value), so a caller who
lost the original response can retrieve the identical receipt from
``GET /receipt``. Retrieval is keyed by call ID, payment fingerprint
or settlement hash, and is authenticated from the payer side: the
caller must present the original payment header, whose SHA-256 is the
record's fingerprint. The fingerprint alone is a lookup key, never a
credential.

Call counts (Dec 19, 2026, advisement item 2): first presentations of
fresh payment fingerprints are noted in ``payment_attempts.jsonl``
(the "exercised" denominator) and ``counts()`` aggregates exercised /
settled / receipts-issued per window from the persisted records;
``GET /receipt-counts`` publishes them. Receipt verification happens
client-side and is not observable here, so no verified count is
published.

Shared settlement registry (Dec 19, 2026): the local registry above
is per-machine — each Fly machine of a rail has its own volume — so
on multi-machine rails a retrieval or replay check could land on a
machine that never saw the record. When ``REGISTRY_URL`` and
``REGISTRY_SECRET`` are set (Fly secrets, never files), this module
also talks to the shared registry service (app
``manteclaw-x402-registry``, one machine, SQLite on a volume):

  - every locally recorded settlement and first presentation is
    written through to the shared registry from a background thread
    (a shared-store failure never fails a paid call — the local
    record and the on-chain single-use backstop still hold);
  - ``is_used()`` consults the shared registry on a local miss
    before allowing a payment (fail-open on shared unreachability,
    with a short negative cache so fresh payments do not pay the
    lookup latency twice);
  - ``retrieve()`` consults the shared registry on a local miss
    before answering not_found — the payer-side authentication is
    unchanged (the original payment header must still hash to the
    record's fingerprint; the shared store changes where the record
    is found, never who may read it);
  - ``counts()`` merges the local records with the shared ones for
    this rail (``REGISTRY_RAIL``), so published counts are global
    across the rail's machines, deduplicated by fingerprint;
  - once per process, a background backfill pushes this machine's
    pre-shared local records and first presentations into the
    shared registry (insert-or-ignore there, so repeats are
    harmless), which makes the merged counts genuinely global
    rather than global-only-since-the-upgrade.

With the REGISTRY_* variables unset the module behaves exactly as
the per-machine version — a secrets problem can never take a rail
down.

Canonical form for signing: receipt v1 used the receipt object
WITHOUT the ``signature`` field, serialized as JSON with sorted keys
and separators (",", ":"), UTF-8 encoded. Receipt v2 (Dec 19, 2026,
advisement items 5+6+7) signs the exact transmitted bytes instead:
the receipt object without ``signature``, serialized exactly as it
is transmitted in the header (insertion key order, separators
(",", ":"), UTF-8) — a verifier removes ``signature`` and
re-serializes what it received, preserving key order; no sorting or
re-canonicalization is involved. V2 also normalizes ``amount`` to a
decimal string, binds the request via ``request_sha256`` (recipe
``manteclaw-request-digest/v1``, published at
``/.well-known/receipt-key``), and states its own boundary in
``not_bound``. The signature is Ed25519 over the signed bytes,
base64-encoded in the ``signature`` field. V1 receipts remain
verifiable under the published v1 steps.
"""

import base64
import hashlib
import json
import os
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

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
        "receipt_v2": {
            "status": (
                "Receipts issued from Dec 19, 2026 carry "
                "'version': 2. Version-1 receipts remain verifiable "
                "under the steps above."),
            "canonical_form": (
                "The v2 signature covers the exact bytes of the "
                "receipt object without the 'signature' field, "
                "serialized exactly as transmitted in the header: "
                "JSON in transmitted key order (do NOT sort keys), "
                "separators (\",\", \":\"), UTF-8. There is no "
                "re-canonicalization step: what was sent is what "
                "was signed."),
            "amount_form": (
                "In v2, 'amount' is always a decimal string "
                "(never a JSON number), in plain (non-exponent) "
                "notation."),
            "verify_steps": [
                "Base64-decode the X-MANTECLAW-RECEIPT response "
                "header and parse the JSON, preserving key order.",
                "Remove the 'signature' field and re-serialize "
                "the rest exactly as received: same key order, "
                "separators (\",\", \":\"), UTF-8.",
                "Verify the Ed25519 signature over those bytes "
                "against this public key.",
                "Check 'response_sha256' equals SHA-256 of the "
                "response body bytes you received.",
                "Check 'request_sha256' by recomputing the "
                "request digest (recipe below) from the request "
                "you sent.",
                "Check 'settlement_hash' matches the on-chain "
                "settlement transaction for the payment you made.",
                "Read 'not_bound' for what this receipt does not "
                "bind (see the reading rule).",
            ],
        },
        "request_digest": {
            "recipe": "manteclaw-request-digest/v1",
            "algorithm": "SHA-256",
            "field": "request_sha256 (bare hex digest)",
            "covered_bytes": (
                "The digest is SHA-256 over the UTF-8 encoding of "
                "four lines joined by '\\n': (1) the request method "
                "in upper case; (2) the resource path (no scheme, "
                "host or query); (3) the raw query string with its "
                "'&'-separated pairs sorted lexicographically as "
                "raw strings and rejoined with '&' (empty string "
                "when the request had no query); (4) the lowercase "
                "hex SHA-256 of the exact request body bytes "
                "(SHA-256 of the empty byte string when the "
                "request had no body)."),
            "excluded": (
                "All request headers are excluded — in particular "
                "the payment header is NOT part of the digest (it "
                "is bound separately as 'payment_fingerprint'), "
                "and so are scheme, host and fragment."),
        },
        "not_bound": {
            "field": (
                "V2 receipts carry 'not_bound': a list naming what "
                "the receipt does NOT bind, even though it is "
                "signed."),
            "glossary": {
                "result_coverage": (
                    "the completeness of the result set behind "
                    "the response — e.g. whether an empty result "
                    "was exhaustive; the receipt binds the bytes "
                    "returned, not the search behind them."),
                "response_headers": (
                    "the response headers (other than this "
                    "receipt header itself); only the response "
                    "body bytes are digested."),
            },
        },
        "reading_rule": (
            "A receipt that lacks the 'not_bound' field — every "
            "version-1 receipt — or whose version is unknown to "
            "you, states no boundary: read it as 'boundary not "
            "stated', never as 'nothing is left unbound'. Only "
            "the fields present in the receipt and covered by "
            "its signature are bound."),
        "replay_protection": (
            "Every settled payment is recorded in a used-settlement "
            "registry keyed by the payment's fingerprint; the "
            "registry is shared across all machines of the rail, "
            "and re-presenting the same payment is refused with "
            "HTTP 402 (error 'payment_replay_detected') and no "
            "paid response. The payment schemes are also "
            "single-use on-chain."),
        "receipt_retrieval": {
            "endpoint": "GET /receipt",
            "keys": (
                "Identify the call with exactly one query parameter: "
                "call_id, fingerprint, or settlement_hash."),
            "authentication": (
                "Present the original payment header (X-PAYMENT or "
                "PAYMENT-SIGNATURE) on the retrieval request. Its "
                "SHA-256 must equal the settled record's payment "
                "fingerprint, which proves you are the payer. The "
                "fingerprint or call ID alone is a lookup key, never "
                "a credential, and never suffices on its own."),
            "returns": (
                "The identical signed receipt issued with the original "
                "call (JSON plus its X-MANTECLAW-RECEIPT header "
                "value). Receipts issued before retrieval existed "
                "return their settlement record with a note instead: "
                "the settlement can be confirmed, the original "
                "receipt cannot be re-issued. Retrieval returns only "
                "the receipt — never the paid response body."),
        },
        "call_counts": (
            "Exercised / settled / receipts-issued counts per window "
            "are published at GET /receipt-counts. A receipt is "
            "issued on every settled call, so settled and "
            "receipts-issued coincide. Receipt verification is "
            "client-side and not observable by this service, so no "
            "verified count is published."),
    }


# ===== used-settlement registry =====

class _Registry:
    def __init__(self):
        self._lock = threading.Lock()
        self._by_fp = {}
        self._by_tx = {}
        self._by_call = {}
        self._attempts = {}          # fingerprint -> epoch seconds
        self.path = None
        self.attempts_path = None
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
                            if rec.get("call_id"):
                                self._by_call[rec["call_id"]] = rec
                with open(path, "a", encoding="utf-8"):
                    pass
                self.path = path
                apath = os.path.join(cand, "payment_attempts.jsonl")
                if os.path.exists(apath):
                    with open(apath, "r", encoding="utf-8") as f:
                        for line in f:
                            line = line.strip()
                            if not line:
                                continue
                            try:
                                arec = json.loads(line)
                                self._attempts[arec["fingerprint"]] = \
                                    arec["epoch"]
                            except Exception:
                                continue
                with open(apath, "a", encoding="utf-8"):
                    pass
                self.attempts_path = apath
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
            if rec.get("call_id"):
                self._by_call[rec["call_id"]] = rec
            if self.path:
                try:
                    with open(self.path, "a", encoding="utf-8") as f:
                        f.write(json.dumps(rec, separators=(",", ":"),
                                           sort_keys=True) + "\n")
                        f.flush()
                        os.fsync(f.fileno())
                except Exception:
                    pass
            _shared_enqueue(("record", dict(rec)))
            return True

    def lookup(self, key):
        """Settled record by payment fingerprint, call ID or
        settlement hash; None when unknown."""
        if not key:
            return None
        return (self._by_fp.get(key) or self._by_call.get(key)
                or self._by_tx.get(key))

    def note_attempt(self, fingerprint):
        """Record the first presentation of a fresh payment
        fingerprint (the 'exercised' denominator for counts()).
        Repeat presentations of the same fingerprint count once."""
        if not fingerprint:
            return
        with self._lock:
            if fingerprint in self._attempts:
                return
            epoch = time.time()
            self._attempts[fingerprint] = epoch
            if self.attempts_path:
                try:
                    with open(self.attempts_path, "a",
                              encoding="utf-8") as f:
                        f.write(json.dumps(
                            {"fingerprint": fingerprint, "epoch": epoch},
                            separators=(",", ":")) + "\n")
                        f.flush()
                        os.fsync(f.fileno())
                except Exception:
                    pass
            _shared_enqueue(("attempt", {
                "fingerprint": fingerprint, "epoch": epoch}))

    def attempts(self):
        return dict(self._attempts)

    def records(self):
        return list(self._by_fp.values())


_REGISTRY = None


def _registry():
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = _Registry()
    return _REGISTRY


def registry_storage():
    return _registry().storage


# ===== shared settlement registry client =====
#
# Optional layer over the per-machine registry above; see the module
# docstring. Configured purely by environment (Fly secrets):
# REGISTRY_URL (e.g. https://manteclaw-x402-registry.fly.dev),
# REGISTRY_SECRET (shared with the registry service), REGISTRY_RAIL
# (this rail's name, for attempt records and counts). Every function
# here fails soft: any error reads as "shared registry unavailable"
# and callers fall back to the local registry alone.

_SHARED_CFG = None            # None=unchecked, False=disabled, else tuple
_SHARED_Q = None              # write-through queue (lazy)
_SHARED_BACKFILL_STARTED = False
_SHARED_USED = set()          # fingerprints the shared registry confirmed
_SHARED_UNUSED = {}           # fingerprint -> epoch of shared "not used"
_SHARED_UNUSED_TTL = 60.0


def _shared_cfg():
    global _SHARED_CFG
    if _SHARED_CFG is None:
        url = os.environ.get("REGISTRY_URL", "").strip().rstrip("/")
        secret = os.environ.get("REGISTRY_SECRET", "").strip()
        rail = os.environ.get("REGISTRY_RAIL", "").strip() or None
        _SHARED_CFG = (url, secret, rail) if url and secret else False
    return _SHARED_CFG or None


def shared_rail():
    """This rail's name for shared-registry purposes: REGISTRY_RAIL
    when set, else derived from any local record's network."""
    cfg = _shared_cfg()
    if cfg and cfg[2]:
        return cfg[2]
    for rec in _registry().records():
        rail = rail_for_network(rec.get("network"), None)
        if rail:
            return rail
    return None


def _shared_call(method, path, payload=None, timeout=2.0):
    """One authenticated call to the shared registry; parsed JSON
    dict or None on ANY failure (including 404). Never raises."""
    cfg = _shared_cfg()
    if not cfg:
        return None
    url, secret, _rail = cfg
    data = None
    headers = {"X-Registry-Secret": secret}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url + path, data=data,
                                 headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            out = json.loads(resp.read().decode("utf-8"))
        return out if isinstance(out, dict) else None
    except Exception:
        return None


def _shared_worker():
    while True:
        kind, payload = _SHARED_Q.get()
        try:
            for attempt in range(2):
                if kind == "record":
                    out = _shared_call("POST", "/records", payload,
                                       timeout=5.0)
                else:
                    out = _shared_call("POST", "/attempts", payload,
                                       timeout=5.0)
                if out is not None:
                    break
                time.sleep(1.0)
        except Exception:
            pass
        finally:
            _SHARED_Q.task_done()


def _shared_enqueue(item):
    """Queue a write-through to the shared registry (background
    thread; failures are dropped after one retry — the local record
    and the on-chain backstop still hold). Never blocks, never
    raises."""
    global _SHARED_Q
    if not _shared_cfg():
        return
    _shared_maybe_backfill()
    try:
        if _SHARED_Q is None:
            _SHARED_Q = queue.Queue()
            threading.Thread(target=_shared_worker,
                             daemon=True).start()
        kind, payload = item
        if kind == "attempt":
            rail = shared_rail()
            if not rail:
                return
            payload = {"fingerprint": payload["fingerprint"],
                       "rail": rail, "epoch": payload["epoch"]}
        _SHARED_Q.put_nowait((kind, payload))
    except Exception:
        pass


def _shared_backfill_worker():
    # Each POST is retried once: a single transient failure must
    # not silently drop a record from the backfill (observed live
    # Dec 19, 2026: 7 of 8 Base records landed). Inserts are
    # idempotent at the registry, so retries are harmless.
    try:
        reg = _registry()
        for rec in reg.records():
            for _try in range(2):
                if _shared_call("POST", "/records", rec,
                                timeout=5.0) is not None:
                    break
                time.sleep(1.0)
        rail = shared_rail()
        if rail:
            for fp, epoch in reg.attempts().items():
                for _try in range(2):
                    if _shared_call("POST", "/attempts", {
                            "fingerprint": fp, "rail": rail,
                            "epoch": epoch},
                            timeout=5.0) is not None:
                        break
                    time.sleep(1.0)
    except Exception:
        pass


def _shared_maybe_backfill():
    """Start the once-per-process backfill of this machine's local
    records into the shared registry (background thread; the
    registry's inserts are idempotent). Never blocks, never
    raises."""
    global _SHARED_BACKFILL_STARTED
    if _SHARED_BACKFILL_STARTED or not _shared_cfg():
        return
    _SHARED_BACKFILL_STARTED = True
    try:
        threading.Thread(target=_shared_backfill_worker,
                         daemon=True).start()
    except Exception:
        pass


def _shared_lookup(key):
    """Settled record from the shared registry by fingerprint, call
    ID or settlement hash; None when unknown or unreachable."""
    out = _shared_call(
        "GET", "/records?key=" + urllib.parse.quote(key, safe=""),
        timeout=2.0)
    if out and isinstance(out.get("record"), dict):
        return out["record"]
    return None


def _shared_is_used(fingerprint):
    """Shared-registry replay check on a local miss. True only on a
    positive answer; unreachable reads as False (fail-open — the
    payment schemes are single-use on-chain)."""
    if fingerprint in _SHARED_USED:
        return True
    now = time.time()
    seen_at = _SHARED_UNUSED.get(fingerprint)
    if seen_at is not None and now - seen_at < _SHARED_UNUSED_TTL:
        return False
    out = _shared_call(
        "GET",
        "/used?fingerprint=" + urllib.parse.quote(fingerprint,
                                                  safe=""),
        timeout=1.5)
    if out is None:
        return False
    if out.get("used"):
        _SHARED_USED.add(fingerprint)
        _SHARED_UNUSED.pop(fingerprint, None)
        return True
    _SHARED_UNUSED[fingerprint] = now
    return False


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
    if _registry().is_used(fingerprint):
        return True
    if _shared_cfg():
        return _shared_is_used(fingerprint)
    return False


def note_attempt(fingerprint):
    _registry().note_attempt(fingerprint)


def retrieve(key, request_headers):
    """Caller-facing receipt retrieval (advisement item 1).

    ``key`` is a call ID, payment fingerprint or settlement hash.
    Authentication is from the payer side: the caller presents the
    original payment header on the retrieval request, and its
    SHA-256 must equal the settled record's fingerprint. The key
    alone never suffices. Returns (status, payload) with status one
    of: ok, legacy, not_found, auth_required, forbidden."""
    rec = _registry().lookup(key)
    if rec is None and _shared_cfg():
        # Local miss: the call may have settled on another machine
        # of this rail. The shared registry holds every machine's
        # records; the payer-side authentication below is applied
        # to the shared record exactly as to a local one.
        rec = _shared_lookup(key)
    if rec is None:
        return "not_found", {
            "error": "receipt_not_found",
            "message": (
                "No settled call matches that call_id, fingerprint "
                "or settlement_hash on this service."),
        }
    presented = fingerprint_from_headers(request_headers)
    if not presented:
        return "auth_required", {
            "error": "payment_header_required",
            "message": (
                "Present the original payment header (X-PAYMENT or "
                "PAYMENT-SIGNATURE) on the retrieval request. Its "
                "SHA-256 is checked against the settled record's "
                "payment fingerprint; the lookup key alone is not a "
                "credential."),
        }
    if presented != rec["fingerprint"]:
        return "forbidden", {
            "error": "payment_header_mismatch",
            "message": (
                "The presented payment header does not match the "
                "payment that settled this call. Only the payer can "
                "retrieve a call's receipt."),
        }
    if rec.get("receipt"):
        try:
            receipt = json.loads(base64.b64decode(rec["receipt"]))
        except Exception:
            receipt = None
        if isinstance(receipt, dict):
            return "ok", {
                "receipt": receipt,
                "receipt_header": rec["receipt"],
                "receipt_header_name": "X-MANTECLAW-RECEIPT",
            }
    return "legacy", {
        "error": "receipt_not_stored",
        "message": (
            "This call settled before receipts were persisted for "
            "retrieval, so the original signed receipt cannot be "
            "re-issued. Its settlement record is confirmed below; "
            "the settlement itself is final on-chain."),
        "settlement_record": {
            "call_id": rec.get("call_id"),
            "settlement_hash": rec.get("settlement_hash"),
            "payment_fingerprint": rec.get("fingerprint"),
            "network": rec.get("network"),
            "resource": rec.get("resource"),
            "settled_at": rec.get("ts"),
        },
    }


def _epoch_of(value):
    """Epoch seconds from an ISO-8601 'Z' string or a number."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.strptime(
                value, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc).timestamp()
        except Exception:
            return None
    return None


def counts():
    """Exercised / settled / receipts-issued counts per window
    (advisement item 2), from the persisted records of THIS rail —
    merged across the rail's machines via the shared settlement
    registry when it is configured and answering (see the module
    docstring); the notes say which basis the numbers are on.

    Exercised = distinct payment fingerprints first presented for a
    call (noted at presentation time, settled or not). Settled =
    registry records. Receipts-issued = settled, by construction: a
    settlement is recorded only after its receipt was issued.
    Receipt verification is client-side and not observable here, so
    it is reported as null with the reason, never estimated."""
    reg = _registry()
    now = time.time()
    windows = (("last_24h", 86400), ("last_7d", 7 * 86400),
               ("last_30d", 30 * 86400), ("all_time", None))
    attempt_epochs = dict(reg.attempts())
    # Local settled records are counted for THIS rail only: a
    # machine's registry file can hold stray cross-rail records
    # (the multi-rail v5 server recorded an XRPL settlement into
    # the Base app's registry on Dec 15, 2026), and counting them
    # here would both inflate this rail's counts and make them
    # differ per machine. The shared registry files such records
    # under their own rail, whose counts pick them up there.
    # Records without a network keep counting (legacy safety).
    rail = shared_rail() if _shared_cfg() else None
    settled_epochs = {}
    for rec in reg.records():
        if rail and rail_for_network(rec.get("network"), rail) != rail:
            continue
        settled_epochs[rec["fingerprint"]] = _epoch_of(rec.get("ts"))
    shared_state = "off"
    if _shared_cfg():
        _shared_maybe_backfill()
        shared_attempts = shared_records = None
        if rail:
            out_a = _shared_call(
                "GET", "/attempts-map?rail="
                + urllib.parse.quote(rail, safe=""), timeout=3.0)
            if out_a and isinstance(out_a.get("attempts"), dict):
                shared_attempts = out_a["attempts"]
            out_s = _shared_call(
                "GET", "/settlements?rail="
                + urllib.parse.quote(rail, safe=""), timeout=3.0)
            if out_s and isinstance(out_s.get("records"), list):
                shared_records = out_s["records"]
        if shared_attempts is not None and shared_records is not None:
            shared_state = "merged"
            for fp, epoch in shared_attempts.items():
                if isinstance(epoch, (int, float)):
                    prev = attempt_epochs.get(fp)
                    if prev is None or epoch < prev:
                        attempt_epochs[fp] = epoch
            for rec in shared_records:
                fp = rec.get("fingerprint")
                if fp and fp not in settled_epochs:
                    settled_epochs[fp] = _epoch_of(rec.get("ts"))
        else:
            shared_state = "unreachable"
    out = {}
    for name, span in windows:
        cutoff = None if span is None else now - span
        ex = sum(1 for e in attempt_epochs.values()
                 if cutoff is None or e >= cutoff)
        st = 0
        for e in settled_epochs.values():
            if cutoff is None or (e is not None and e >= cutoff):
                st += 1
        out[name] = {
            "exercised": ex,
            "settled": st,
            "receipts_issued": st,
            "receipts_verified": None,
        }
    notes = [
            "exercised: distinct payment fingerprints first "
            "presented for a call in the window, whether or not "
            "the call settled.",
            "settled: calls whose payment settled and whose "
            "settlement was recorded in the used-settlement "
            "registry.",
            "receipts_issued: a signed receipt is issued on every "
            "settled call and a settlement is recorded only after "
            "issuance, so this equals settled.",
            "receipts_verified: null — verification is performed "
            "by callers against the published key and is not "
            "observable by this service; no number is estimated.",
            "failed calls are never charged: a call that fails "
            "settles nothing and records no settlement.",
            "counts are kept from Dec 19, 2026 for exercised; "
            "settled counts reach back to the registry's start "
            "(Dec 14, 2026) on this rail's volume.",
        ]
    if shared_state == "merged":
        notes.append(
            "counts are global across this rail's machines: this "
            "machine's local records merged with the shared "
            "settlement registry, deduplicated by payment "
            "fingerprint.")
    elif shared_state == "unreachable":
        notes.append(
            "the shared settlement registry did not answer at "
            "count time; the counts above are this machine's "
            "local records only.")
    return {
        "service": "Manteclaw x402 call counts (this rail)",
        "generated_at": datetime.fromtimestamp(
            now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "windows": out,
        "notes": notes,
    }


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


def _decimal_string(value):
    """Normalize an amount to a plain decimal string (v2 receipts
    never carry amounts as JSON numbers). Integers and integer
    strings pass through unchanged; fractional values lose exponent
    notation and trailing zeros. Unparseable values pass through as
    their string form — normalization must never crash issuance."""
    if value is None:
        return None
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        return str(value)
    out = format(d, "f")
    if "." in out:
        out = out.rstrip("0").rstrip(".")
    return out if out not in ("", "-0") else "0"


def request_digest(method, path, raw_query, body):
    """manteclaw-request-digest/v1: SHA-256 over METHOD \\n path \\n
    sorted-raw-query \\n hex sha256(body), UTF-8. Headers (including
    the payment header) are excluded by construction."""
    if raw_query:
        pairs = sorted(p for p in raw_query.split("&") if p != "")
        sorted_query = "&".join(pairs)
    else:
        sorted_query = ""
    body_hex = hashlib.sha256(body or b"").hexdigest()
    preimage = "\n".join([(method or "").upper(), path or "",
                          sorted_query, body_hex])
    return hashlib.sha256(preimage.encode("utf-8")).hexdigest()


# What a v2 receipt does not bind (glossary in public_material()).
_NOT_BOUND_V2 = ["result_coverage", "response_headers"]


def issue_receipt(*, rail_default, network_hint, resource, method,
                  response_body, settle, accepted, fingerprint,
                  pay_to_default, req_digest=None):
    s = _load_signer()
    if not s:
        return None
    sign, pub = s
    network = settle.get("network") or accepted.get("network") \
        or network_hint
    receipt = {
        "type": "manteclaw-x402-receipt",
        "version": 2,
        "call_id": str(uuid.uuid4()),
        "issued_at": datetime.fromtimestamp(
            time.time(), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rail": rail_for_network(network, rail_default),
        "network": network,
        "resource": resource,
        "method": method,
        "amount": _decimal_string(
            settle.get("amount") or accepted.get("amount")),
        "asset": accepted.get("asset"),
        "pay_to": accepted.get("payTo") or accepted.get("pay_to")
        or pay_to_default,
        "payer": settle.get("payer"),
        "settlement_hash": settle.get("transaction"),
        "request_sha256": req_digest,
        "response_sha256": hashlib.sha256(response_body).hexdigest(),
        "payment_fingerprint": fingerprint,
        "not_bound": list(_NOT_BOUND_V2),
        "key_id": key_id(),
        "algorithm": "Ed25519",
    }
    # V2 signs the exact transmitted bytes: the receipt serialized
    # without 'signature', in this (transmitted) key order, with the
    # same serializer header_value() uses. No sorting.
    signed_bytes = json.dumps(receipt, separators=(",", ":"),
                              ensure_ascii=False).encode("utf-8")
    receipt["signature"] = base64.b64encode(sign(signed_bytes)).decode()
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
        req_body = getattr(request, "_body", None)
        if req_body is None:
            try:
                req_body = await request.body()
            except Exception:
                req_body = b""
        req_digest = request_digest(
            request.method, request.url.path,
            request.url.query or "", req_body)
        receipt = issue_receipt(
            rail_default=rail_default, network_hint=network_hint,
            resource=request.url.path, method=request.method,
            response_body=body, settle=settle, accepted=accepted,
            fingerprint=fingerprint, pay_to_default=pay_to_default,
            req_digest=req_digest)
        if receipt is None:
            return response
        reg.record({
            "fingerprint": fingerprint,
            "settlement_hash": tx_hash,
            "call_id": receipt["call_id"],
            "ts": receipt["issued_at"],
            "network": receipt["network"],
            "resource": receipt["resource"],
            "receipt": header_value(receipt),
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
