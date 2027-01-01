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
header's fingerprint is checked against a persisted append-only
registry of settled payments (``used_settlements.jsonl``). The
fingerprint (v2, Dec 27, 2026) is SHA-256 over a canonical form of
the decoded payment payload — JSON key order, whitespace, unicode
escapes, number formatting and base64 padding/alphabet variants of
the same payment all map to one fingerprint, so re-encoding a
settled payment cannot evade the check. The pre-v2 fingerprint
(SHA-256 of the exact header value) is still checked alongside, so
exact re-presentations of payments settled before
v2 remain refused (re-encoded pre-v2 payments are stopped by
the on-chain single-use scheme and the settlement-hash guard
in attach()). A hit is refused with
HTTP 402 and a ``payment_replay_detected`` error body — no verify,
no settle, no paid response. After a successful settlement the
fingerprint + settlement hash are recorded. The check FAILS CLOSED:
if the local registry is corrupt/unwritable, or a configured shared
registry is unreachable or answers malformed data, a
payment-presenting request is refused with HTTP 503
(``payment_replay_check_unavailable``) instead of being allowed
through unchecked; unpaid discovery requests are unaffected. Storage: ``RECEIPTS_DIR`` when set (a Fly volume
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

  - every locally recorded settlement is written through to the
    shared registry SYNCHRONOUSLY before the paid response is
    served; if that write (or the local append) fails, the paid
    response is withheld with HTTP 503 and the record is queued
    for retry before any later payment check is allowed through.
    First presentations (attempt counts) still write through from
    a background thread;
  - ``is_used()`` consults the shared registry on a local miss
    before allowing a payment and FAILS CLOSED when a configured
    shared registry is unreachable or answers malformed data
    (``ReplayStoreUnavailable``; no negative caching — a cached
    "not used" would reopen a cross-machine replay window);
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
import re
import secrets
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

RECEIPT_HEADER = "x-manteclaw-receipt"


class ReplayStoreUnavailable(Exception):
    """The replay/idempotency store cannot prove a payment is
    unused (local registry corrupt or unwritable, shared registry
    configured but unreachable/malformed, or a settlement record
    could not be persisted). Callers on the payment path must FAIL
    CLOSED — refuse the payment-presenting request (HTTP 503)
    rather than serve it unchecked."""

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
        "next_call_header": (
            "X-Manteclaw-Next-Call: an unsigned, optional "
            "next-call suggestion beside the receipt. "
            "It is not part of the signed receipt and "
            "carries no deadline or discount."),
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
                "In v2, 'amount' is a decimal string (never a "
                "JSON number) in plain (non-exponent) notation, "
                "OR JSON null. Null means the trusted settlement "
                "source (the facilitator settle result, or a "
                "server-side default) did not supply an amount; "
                "the client-presented 'accepted' amount is never "
                "copied into a signed receipt, because it is not "
                "covered by the payment signature. A null amount "
                "is valid and must not cause rejection: the "
                "receipt still binds settlement_hash, "
                "request_sha256, response_sha256 and "
                "payment_fingerprint under its signature. The "
                "same rule applies to 'asset' (string or null) "
                "and to 'amount'/'asset' inside 'offer_terms': "
                "each is null exactly when no trusted source "
                "supplied it, and offer_sha256 is computed over "
                "the terms as signed, nulls included."),
            "null_amount_salvage": (
                "To recover the paid amount/asset when they are "
                "null: take 'settlement_hash' from the receipt, "
                "fetch that transaction on-chain, and read the "
                "token transfer that pays 'pay_to': its mint/"
                "contract is the asset, its raw integer amount "
                "and the asset's decimals give the value (e.g. "
                "on Solana, the SPL transferChecked instruction "
                "or the pre/post token-balance delta for the "
                "pay_to token account; on EVM rails, the ERC-20 "
                "Transfer log to pay_to). Cross-check payer and "
                "pay_to against the receipt. The chain record, "
                "joined via the signed settlement_hash, is the "
                "authority for amount/asset in the null case; "
                "the receipt binds that hash and the request/"
                "response digests, not the amount itself."),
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
        "verdict_label": {
            "field": (
                "Receipts issued from Dec 29, 2026 carry "
                "'verdict_label': 'native' inside the signed "
                "object: the label was attested at issuance, "
                "in the same signature as the bound fields."),
            "native": (
                "issued with the label bound in the signature "
                "at issuance time"),
            "backfilled": (
                "no label was attested at issuance -- every "
                "receipt issued before Dec 29, 2026, and any "
                "record reconstructed or imported after the "
                "fact. Read a receipt lacking 'verdict_label' "
                "as 'backfilled'. That is a provenance "
                "statement, not a validity failure: the "
                "signature still binds the fields present."),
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
            "paid response. The fingerprint is taken over a "
            "canonical form of the decoded payment payload, so "
            "re-encoding the same payment (key order, whitespace, "
            "base64 padding/alphabet) does not evade the check. "
            "If the registry cannot be consulted, "
            "payment-presenting requests fail closed with HTTP "
            "503 (error 'payment_replay_check_unavailable'). "
            "The payment schemes are also single-use on-chain."),
        "retrieval_features": {
            "version": "receipts-1.3.6 (Dec 21, 2026)",
            "temporal_metadata": (
                "Retrieval responses carry 'settlement_time' (the "
                "settlement timestamp, identical to the record's "
                "'ts'), 'sync_status' ('synced' when the record is "
                "confirmed in the shared settlement registry, "
                "'pending_sync' when it is held locally but not yet "
                "confirmed there, 'local_only' when no shared "
                "registry is configured) and "
                "'shared_registry_confirmed' (boolean). A record "
                "found neither locally nor in the shared registry "
                "is still an honest not_found. Receipt bytes, "
                "signing and verification are unchanged from "
                "v1.3.3; this is additive response metadata only."),
            "payer_bound_recovery": (
                "POST /receipt-recovery/challenge with exactly one "
                "of call_id / fingerprint / settlement_hash returns "
                "a single-use challenge (nonce + canonical message, "
                "5-minute expiry) binding that call. Sign the "
                "message with the settlement wallet and POST "
                "/receipt-recovery/redeem {challenge_id, "
                "signature}: challenges are stored in the shared "
                "settlement registry when configured, so a "
                "challenge issued on one machine redeems exactly "
                "once on any machine. EVM rails verify EIP-191 "
                "personal_sign recovery against the stored payer; "
                "Solana verifies Ed25519 against the stored payer "
                "pubkey. XRPL and Cardano store only a hashed payer "
                "identity, so on those rails the redeem call must "
                "also carry public_key: the server derives the "
                "payer identity from the supplied key (XRPL: "
                "HASH160 of the key, encoded as the classic "
                "address; Cardano: blake2b-224 of the key, the "
                "payment key hash) and requires an exact match "
                "with the stored record before checking the "
                "signature with that key. Challenges are consumed "
                "on first use, success or failure. The original "
                "payment-header retrieval path is unchanged. "
                "Cardano settlements recorded before receipts-"
                "1.3.6 carry no payer — the facilitator's settle "
                "response omits it and it was not captured then — "
                "so recovery challenges against those records "
                "answer unsupported_no_payer_recorded and they "
                "remain retrievable only with the original "
                "payment header; from 1.3.6 the Cardano rail "
                "captures the payer from the payment payload at "
                "settlement time, so new Cardano records support "
                "recovery like the other rails."),
        },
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
        "client_reference": {
            "header": "X-Manteclaw-Reference (or X-Reference)",
            "dated": "2026-12-25",
            "note": (
                "Optional signed reference (built Dec 25, 2026): "
                "send the header on the paid call and the SHA-256 "
                "of its value is bound inside the signed receipt "
                "as 'client_reference_sha256', so a payment can be "
                "bound to a task/delivery/acceptance hash without "
                "publishing the raw reference (never stored or "
                "logged). Absent header = receipt exactly as "
                "before; receipts-1.3.6 verification is unchanged "
                "(v2 signs the transmitted bytes, extra signed "
                "field included). Retrieval echoes presence + "
                "hash in 'client_reference'."),
        },
        "verification_neighbour": {
            "dated": "2026-12-25",
            "note": (
                "Receipt retrieval (GET /receipt and recovery "
                "redeem) returns 'verification_neighbour' beside "
                "the receipt: verified_at / verified_date (when "
                "this server re-checked the signature), key_id, "
                "key_fingerprint (SHA-256 of the raw public key), "
                "receipt_format_version and signature_valid. "
                "Additive response metadata only; the signed "
                "receipt is never rewritten. Dispute neighbour "
                "convention (dated 2026-12-25): a dispute note "
                "is printed beside the settlement line it "
                "concerns, with its own date and author/hand, at "
                "the same size; the settlement line itself is "
                "unchanged. Not built yet (dated 2026-12-25): no "
                "rail-side dispute/challenge endpoint and no "
                "card (fiat) payment fallback."),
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
        self._challenges = {}        # challenge_id -> challenge dict
        self._recovery_events = []   # (kind, key, epoch) rate limiting
        self.path = None
        self.attempts_path = None
        self.challenges_path = None
        self.storage = "unavailable"
        # Fail-closed state (Dec 27, 2026): any doubt about the
        # settled-payment record set — corrupt line, explicit
        # RECEIPTS_DIR unusable, no writable store, a failed
        # append — sets `degraded`, and the payment path refuses
        # payment-presenting requests instead of checking against
        # a possibly-incomplete set. `challenges_degraded` is the
        # same idea scoped to the recovery-challenge store.
        self.degraded = None
        self.challenges_degraded = None
        here = os.path.dirname(os.path.abspath(__file__))
        candidates = []
        env_dir = os.environ.get("RECEIPTS_DIR", "").strip()
        if env_dir:
            # An explicitly configured store that fails must NOT
            # silently fall back to a different (empty) store:
            # that would forget every settled payment.
            candidates.append(env_dir)
        else:
            candidates.append("/data")
            candidates.append(os.path.join(here, ".receipts"))
        for cand in candidates:
            try:
                os.makedirs(cand, exist_ok=True)
                path = os.path.join(cand, "used_settlements.jsonl")
                if os.path.exists(path):
                    with open(path, "r", encoding="utf-8") as f:
                        for lineno, line in enumerate(f, 1):
                            line = line.strip()
                            if not line:
                                continue
                            try:
                                rec = json.loads(line)
                                fp = rec["fingerprint"]
                                if not isinstance(fp, str) or not fp:
                                    raise ValueError(
                                        "record without fingerprint")
                            except Exception:
                                # A skipped line is a forgotten
                                # settled payment = replay. Keep
                                # loading the rest, but fail
                                # closed on the payment path.
                                self.degraded = (
                                    "corrupt used_settlements "
                                    f"line {lineno}")
                                continue
                            self._index_record(rec)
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
                cpath = os.path.join(
                    cand, "receipt_recovery_challenges.jsonl")
                if os.path.exists(cpath):
                    with open(cpath, "r", encoding="utf-8") as f:
                        for lineno, line in enumerate(f, 1):
                            line = line.strip()
                            if not line:
                                continue
                            try:
                                ev = json.loads(line)
                                if ev.get("op") == "issue" and \
                                        isinstance(
                                            ev.get("challenge"), dict):
                                    ch = ev["challenge"]
                                    self._challenges[
                                        ch["challenge_id"]] = ch
                                elif ev.get("op") == "consume":
                                    ch = self._challenges.get(
                                        ev.get("challenge_id"))
                                    if ch is not None:
                                        ch["used"] = True
                                else:
                                    raise ValueError(
                                        "unknown challenge event")
                            except Exception:
                                # A skipped consume event would
                                # resurrect a single-use
                                # challenge; fail closed for
                                # recovery issue/redeem.
                                self.challenges_degraded = (
                                    "corrupt recovery-challenges "
                                    f"line {lineno}")
                                continue
                with open(cpath, "a", encoding="utf-8"):
                    pass
                self.challenges_path = cpath
                self.storage = ("fly-volume:" + cand if cand == "/data"
                                or cand == env_dir else
                                "machine-local:" + cand)
                break
            except Exception as exc:
                if env_dir:
                    self.degraded = (
                        f"RECEIPTS_DIR unusable: {exc!r}")
                continue
        if self.path is None and self.degraded is None:
            self.degraded = "no writable settlement store"
        if self.challenges_path is None and \
                self.challenges_degraded is None:
            self.challenges_degraded = \
                "no writable challenge store"

    def _index_record(self, rec):
        self._by_fp[rec["fingerprint"]] = rec
        for alias in rec.get("aliases") or []:
            if isinstance(alias, str) and alias:
                self._by_fp.setdefault(alias, rec)
        # First record wins for tx/call indexes: a later record
        # must not hijack another settlement's lookup keys.
        if rec.get("settlement_hash"):
            self._by_tx.setdefault(rec["settlement_hash"], rec)
        if rec.get("call_id"):
            self._by_call.setdefault(rec["call_id"], rec)

    def is_used(self, fingerprint):
        return fingerprint in self._by_fp

    def tx_known(self, tx_hash):
        return tx_hash in self._by_tx

    def record(self, rec):
        """Record a settled payment durably BEFORE the paid
        response is served. Returns False if already recorded
        (replay). Raises ReplayStoreUnavailable when the record
        cannot be persisted locally or written through to a
        configured shared registry — the caller must withhold the
        paid response (fail closed). The in-memory index is kept
        either way, so this machine keeps refusing the payment,
        and a failed shared write is queued in
        _PENDING_SHARED_RECORDS and retried before any later
        payment check is allowed through."""
        with self._lock:
            if rec["fingerprint"] in self._by_fp:
                return False
            self._index_record(rec)
            local_error = None
            if not self.path:
                local_error = "no writable settlement store"
            else:
                try:
                    with open(self.path, "a", encoding="utf-8") as f:
                        f.write(json.dumps(rec, separators=(",", ":"),
                                           sort_keys=True) + "\n")
                        f.flush()
                        os.fsync(f.fileno())
                except Exception as exc:
                    local_error = f"settlement append failed: {exc!r}"
            if local_error:
                self.degraded = local_error
                raise ReplayStoreUnavailable(local_error)
            if self.degraded:
                raise ReplayStoreUnavailable(self.degraded)
            if _shared_cfg():
                if not _shared_record_sync(dict(rec)):
                    _pending_shared_add(dict(rec))
                    raise ReplayStoreUnavailable(
                        "shared registry record write failed")
            return True

    def lookup(self, key):
        """Settled record by payment fingerprint, call ID or
        settlement hash; None when unknown."""
        if not key:
            return None
        hits = [r for r in (self._by_fp.get(key),
                            self._by_call.get(key),
                            self._by_tx.get(key)) if r is not None]
        if not hits:
            return None
        if len({r.get("fingerprint") for r in hits}) > 1:
            return None  # ambiguous key: fail closed, no oracle
        return hits[0]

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

    # -- payer-bound recovery challenges (Dec 21, 2026) --
    # Persisted as append-only issue/consume events next to the
    # settlement registry, following the attempts-file pattern.
    # Signatures are NEVER stored or logged here.

    def _persist_challenge_event(self, ev):
        if not self.challenges_path:
            self.challenges_degraded = "no writable challenge store"
            raise ReplayStoreUnavailable(self.challenges_degraded)
        try:
            with open(self.challenges_path, "a",
                      encoding="utf-8") as f:
                f.write(json.dumps(ev, separators=(",", ":"),
                                   sort_keys=True) + "\n")
                f.flush()
                os.fsync(f.fileno())
        except Exception as exc:
            self.challenges_degraded = (
                f"challenge append failed: {exc!r}")
            raise ReplayStoreUnavailable(self.challenges_degraded)

    def recovery_rate_ok(self, kind, key, limit, window):
        """Sliding-window rate limit for recovery operations,
        mirroring the first-presentation counting style of
        note_attempt(): in-memory events, pruned on check."""
        now = time.time()
        with self._lock:
            self._recovery_events = [
                e for e in self._recovery_events
                if now - e[2] < window]
            n = sum(1 for e in self._recovery_events
                    if e[0] == kind and e[1] == key)
            if n >= limit:
                return False
            if len(self._recovery_events) >= 10000:
                return False
            self._recovery_events.append((kind, key, now))
            return True

    def issue_challenge(self, challenge):
        with self._lock:
            if self.challenges_degraded:
                raise ReplayStoreUnavailable(
                    self.challenges_degraded)
            self._challenges[challenge["challenge_id"]] = challenge
            self._persist_challenge_event(
                {"op": "issue", "challenge": challenge})

    def consume_challenge(self, challenge_id):
        """Mark a challenge used and return it (or None). Consumption
        happens BEFORE signature verification, so a challenge is
        single-use on success AND on failure."""
        with self._lock:
            if self.challenges_degraded:
                raise ReplayStoreUnavailable(
                    self.challenges_degraded)
            ch = self._challenges.get(challenge_id)
            if ch is None:
                return None
            out = dict(ch)
            if ch.get("used"):
                out["replayed"] = True
                return out
            ch["used"] = True
            out["used"] = True
            out["replayed"] = False
            self._persist_challenge_event(
                {"op": "consume", "challenge_id": challenge_id})
            return out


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
# Settled records whose synchronous shared write failed; retried
# (and required to land) before any later payment check passes.
_PENDING_SHARED_RECORDS = {}  # fingerprint -> record
_PENDING_SHARED_LOCK = threading.Lock()


def _shared_cfg():
    global _SHARED_CFG
    if _SHARED_CFG is None:
        url = os.environ.get("REGISTRY_URL", "").strip().rstrip("/")
        secret = os.environ.get("REGISTRY_SECRET", "").strip()
        rail = os.environ.get("REGISTRY_RAIL", "").strip() or None
        _SHARED_CFG = (url, secret, rail) if url and secret else False
    return _SHARED_CFG or None


def _shared_misconfigured():
    """Exactly one of REGISTRY_URL / REGISTRY_SECRET set: the
    shared registry was clearly intended but cannot be consulted.
    On the payment path that is a store error (fail closed), not
    a silent downgrade to per-machine checks."""
    url = os.environ.get("REGISTRY_URL", "").strip()
    secret = os.environ.get("REGISTRY_SECRET", "").strip()
    return bool(url) != bool(secret)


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
                elif kind == "event":
                    out = _shared_call("POST", "/events", payload,
                                       timeout=5.0)
                elif kind == "hit":
                    out = _shared_call("POST", "/hits", payload,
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
        elif kind == "hit":
            # Request-side attribution (Dec 21, 2026): one row per
            # request to a paid endpoint, counted centrally at the
            # shared registry (its /attribution endpoint) for the
            # daily digest. Older registry deployments answer 404
            # here; the worker's retry-then-drop semantics make
            # that harmless.
            payload = {"src": payload.get("src"),
                       "endpoint": payload.get("endpoint"),
                       "payer": payload.get("payer"),
                       "rail": payload.get("rail") or shared_rail()}
        elif kind == "event":
            # Observability events (Dec 21, 2026): pending_sync
            # observations and recovery challenge/redeem outcomes,
            # counted centrally at the shared registry (its
            # /observability endpoint) for the daily digest. Older
            # registry deployments answer 404 here; the worker's
            # retry-then-drop semantics make that harmless.
            payload = {"kind": payload.get("kind"),
                       "reason": payload.get("reason"),
                       "rail": payload.get("rail") or shared_rail(),
                       "fingerprint": payload.get("fingerprint")}
        _SHARED_Q.put_nowait((kind, payload))
    except Exception:
        pass


def _shared_note_event(kind, reason=None, fingerprint=None,
                       stage=None, facilitator=None, wording=None):
    """Queue an observability event for the shared registry.
    Fire-and-forget, following the write-through pattern: never
    blocks, never raises, silently dropped when no shared
    registry is configured."""
    _shared_enqueue(("event", {
        "kind": kind, "reason": reason, "fingerprint": fingerprint,
        "stage": stage, "facilitator": facilitator,
        "wording": wording}))


def _shared_backfill_worker():
    # Each POST is retried once: a single transient failure must
    # not silently drop a record from the backfill (observed live
    # Dec 19, 2026: 7 of 8 Base records landed). Inserts are
    # idempotent at the registry, so retries are harmless.
    try:
        reg = _registry()
        for rec in reg.records():
            landed = False
            for _try in range(2):
                if _shared_call("POST", "/records", rec,
                                timeout=5.0) is not None:
                    landed = True
                    break
                time.sleep(1.0)
            if not landed:
                # Not dropped: _flush_pending_shared() must land
                # it before a later payment check passes.
                _pending_shared_add(dict(rec))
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


def _shared_call_status(method, path, payload=None, timeout=3.0):
    """Like _shared_call but returns (http_status, parsed dict);
    (None, None) on transport failure, so callers can distinguish
    'registry answered' from 'registry unreachable'."""
    cfg = _shared_cfg()
    if not cfg:
        return None, None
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
            return resp.status, out if isinstance(out, dict) else None
    except urllib.error.HTTPError as e:
        try:
            out = json.loads(e.read().decode("utf-8"))
        except Exception:
            out = None
        return e.code, out if isinstance(out, dict) else None
    except Exception:
        return None, None


def _shared_store_challenge(challenge):
    """Write a recovery challenge through to the shared registry
    (the rails are multi-machine; a challenge must be redeemable
    exactly once on ANY machine). True when the registry stored
    it. Never raises."""
    code, out = _shared_call_status(
        "POST", "/challenges", challenge, timeout=3.0)
    return bool(out and out.get("stored"))


def _shared_consume_challenge(challenge_id):
    """Atomically consume a challenge in the shared registry.
    Returns (challenge, replayed), or None when the registry is
    unreachable (transport failure) — an answered 404 returns
    (None, False): the registry is authoritative when it answers."""
    code, out = _shared_call_status(
        "POST", "/challenges/consume",
        {"challenge_id": challenge_id}, timeout=3.0)
    if code is None:
        return None
    if code == 404 or not out or not isinstance(
            out.get("challenge"), dict):
        return None, False
    return out["challenge"], bool(out.get("replayed"))


def _shared_lookup(key):
    """Settled record from the shared registry by fingerprint, call
    ID or settlement hash; None when unknown or unreachable."""
    out = _shared_call(
        "GET", "/records?key=" + urllib.parse.quote(key, safe=""),
        timeout=2.0)
    if out and isinstance(out.get("record"), dict):
        return out["record"]
    return None


def _shared_record_sync(rec):
    """Synchronous write-through of one settled record to the
    shared registry (one retry). True only on an HTTP 200 dict
    answer; anything else is a store error for the caller."""
    for attempt in range(2):
        code, out = _shared_call_status(
            "POST", "/records", rec, timeout=5.0)
        if code == 200 and isinstance(out, dict):
            return True
        if attempt == 0:
            time.sleep(0.5)
    return False


def _pending_shared_add(rec):
    fp = rec.get("fingerprint")
    if fp:
        with _PENDING_SHARED_LOCK:
            _PENDING_SHARED_RECORDS[fp] = rec


def _flush_pending_shared():
    """Land every queued shared-record write; raise
    ReplayStoreUnavailable if any still cannot land, so a payment
    check never passes while a settled record is missing from
    the shared store other machines consult."""
    with _PENDING_SHARED_LOCK:
        pending = list(_PENDING_SHARED_RECORDS.values())
    for rec in pending:
        if _shared_record_sync(rec):
            with _PENDING_SHARED_LOCK:
                _PENDING_SHARED_RECORDS.pop(
                    rec.get("fingerprint"), None)
        else:
            raise ReplayStoreUnavailable(
                "shared registry record write still failing")


def _shared_is_used(fingerprint):
    """Shared-registry replay check on a local miss. FAILS CLOSED:
    a configured registry that is unreachable, answers non-200,
    or answers without a boolean 'used' raises
    ReplayStoreUnavailable instead of reading as "not used". No
    negative caching: a cached "not used" would let a payment
    settled on another machine replay here inside the TTL."""
    if fingerprint in _SHARED_USED:
        return True
    code, out = _shared_call_status(
        "GET",
        "/used?fingerprint=" + urllib.parse.quote(fingerprint,
                                                  safe=""),
        timeout=1.5)
    if code != 200 or not isinstance(out, dict) or \
            not isinstance(out.get("used"), bool):
        raise ReplayStoreUnavailable(
            f"shared registry /used check failed (status={code})")
    if out["used"]:
        _SHARED_USED.add(fingerprint)
        return True
    return False


def claim_sample(wallet, day):
    """Atomically claim a wallet's free daily sample in the shared
    registry (rails are multi-machine; the (day, wallet) primary
    key there is what makes the cap hold across machines).
    True = claimed, False = already claimed today, None = registry
    unreachable/unconfigured (caller falls back to its local cap).
    Never raises. Solana pubkeys are base58 and case-sensitive, so
    the wallet string is sent as-is (the EVM rails lowercase)."""
    cfg = _shared_cfg()
    if not cfg:
        return None
    out = _shared_call(
        "POST", "/sample-claim",
        {"day": str(day), "wallet": str(wallet),
         "rail": cfg[2]},
        timeout=3.0)
    if out is None or "claimed" not in out:
        return None
    return bool(out["claimed"])


def release_sample(wallet, day):
    """Release a wallet's free-sample claim in the shared registry
    (Dec 24, 2026): a sample that served no data (error response)
    is refunded, and rails are multi-machine, so the shared claim
    must be deleted or a retry on another machine stays blocked.
    True = released, False = no such claim, None = registry
    unreachable/unconfigured (caller keeps its local refund).
    Never raises. Solana pubkeys are base58 and case-sensitive, so
    the wallet string is sent as-is (the EVM rails lowercase)."""
    cfg = _shared_cfg()
    if not cfg:
        return None
    out = _shared_call(
        "POST", "/sample-release",
        {"day": str(day), "wallet": str(wallet),
         "rail": cfg[2]},
        timeout=3.0)
    if out is None or "released" not in out:
        return None
    return bool(out["released"])

# ===== canonical payment fingerprint (v2, Dec 27, 2026) =====
# The pre-v2 fingerprint hashed the exact header string, so the
# same settled payment re-encoded — JSON keys reordered, whitespace
# added, \uXXXX escapes, 1 vs 1.0 vs 1e0, base64 padding dropped or
# urlsafe alphabet, hex signature case flipped — produced a fresh
# fingerprint and evaded the replay check. V2 decodes the payload
# envelope and hashes a canonical, type-tagged serialization:
# sorted NFC-normalized keys, NFC strings, numbers normalized via
# Decimal (1 == 1.0 == 1e0, -0 == 0, big integers exact), 0x-hex
# values lowercased, and known binary fields (signed transaction /
# blob) normalized across hex-case and base64 padding/alphabet
# variants. Duplicate JSON keys collapse last-wins, matching the
# JSON.parse semantics facilitators settle under. A header that
# does not decode to JSON falls back to a domain-separated hash of
# its stripped raw value (exact replay still caught). The legacy
# exact-header fingerprint is computed alongside and checked too,
# so payments settled before v2 stay refused.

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

def _parse_payment_json(raw):
    """Parse JSON bytes/str with exact numbers (Decimal for both
    int and float, so 1 / 1.0 / 1e0 canonicalize identically and
    big integers stay exact). Raises on invalid input."""
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw)
        if raw.startswith(b"\xef\xbb\xbf"):
            raw = raw[3:]
    if _json_too_deep(raw):
        raise ValueError("JSON nested too deeply")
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
        canon = None  # e.g. nesting depth: raw-hash fallback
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


def _payment_header_values(headers):
    values = []
    for name in ("payment-signature", "x-payment"):
        try:
            value = headers.get(name)
        except Exception:
            value = None
        if value and str(value).strip():
            values.append(str(value))
    return values


def payment_header_ambiguous(headers):
    """True when BOTH payment headers are present carrying
    different payments: which one a facilitator would settle is
    ambiguous, so the rail must refuse rather than check one and
    settle the other."""
    values = _payment_header_values(headers)
    if len(values) < 2:
        return False
    fps = {canonical_payment_fingerprint(v) for v in values}
    return len(fps) > 1


def fingerprints_from_headers(headers):
    """[canonical, legacy] fingerprints for the presented payment
    header(s), deduplicated; [] when no payment header present.
    The replay check must consult ALL of them."""
    out = []
    for value in _payment_header_values(headers):
        for fp in (canonical_payment_fingerprint(value),
                   legacy_payment_fingerprint(value)):
            if fp not in out:
                out.append(fp)
    return out


def fingerprint_from_headers(headers):
    """Canonical (v2) fingerprint of the presented payment, or
    None when no payment header is present."""
    values = _payment_header_values(headers)
    if not values:
        return None
    return canonical_payment_fingerprint(values[0])


# ===== request-side attribution (Dec 21, 2026, Item 2) =====
#
# Discovery-surface tags carried as a ``src`` query parameter on
# endpoint URLs. The tag is OBSERVABILITY ONLY: it is parsed after
# the response is produced, logged fire-and-forget to the shared
# registry, and never consulted by payment validation, pricing or
# the 402 response construction, so a tagged and an untagged
# request produce byte-identical payment requirements.
SRC_TAGS = frozenset({
    "idx402", "sml", "agentpay", "hive402", "402radar",
    "market402", "mcp", "direct-catalog", "forum", "unknown",
    "free-sample", "qavvi", "agentbazaar",
})


def normalize_src(value):
    """Map a raw ``src`` query value to the logged tag: a known
    tag passes through, an absent/empty value is ``none``, and
    anything else is ``unknown`` (never echoed back raw, so a
    caller cannot inject arbitrary strings into the log)."""
    if not value or not str(value).strip():
        return "none"
    v = str(value).strip().lower()
    return v if v in SRC_TAGS else "unknown"


def payer_from_headers(headers):
    """Best-effort payer identity from a presented payment header
    (payment-signature / x-payment), for attribution correlation.
    Decodes the x402 payload envelope and reads the payer field
    each scheme carries: EVM exact -> payload.authorization.from;
    generic envelopes -> payload.payer / from / account / source.
    Solana SVM payloads carry a signed transaction, decoded with
    the x402 SVM helpers when importable (the Solana rail image).
    Returns None when no payer can be read. Never raises."""
    try:
        raw = None
        for name in ("payment-signature", "x-payment"):
            try:
                raw = headers.get(name)
            except Exception:
                raw = None
            if raw:
                break
        if not raw:
            return None
        obj = None
        try:
            obj = json.loads(raw)
        except Exception:
            try:
                obj = json.loads(base64.b64decode(raw))
            except Exception:
                obj = None
        if not isinstance(obj, dict):
            return None
        payload = obj.get("payload")
        if not isinstance(payload, dict):
            payload = obj
        auth = payload.get("authorization")
        if isinstance(auth, dict) and auth.get("from"):
            return str(auth["from"])
        for key in ("payer", "from", "account", "source", "address"):
            if payload.get(key):
                return str(payload[key])
        inner = payload.get("payload")
        if isinstance(inner, dict):
            for key in ("payer", "from", "account", "source"):
                if inner.get(key):
                    return str(inner[key])
        # Solana SVM: payload.payload.transaction (signed tx).
        try:
            from x402.mechanisms.svm.types import ExactSvmPayload
            from x402.mechanisms.svm.utils import (
                decode_transaction_from_payload,
                get_token_payer_from_transaction)
            svm_raw = payload.get("payload") or payload
            svm_payload = (ExactSvmPayload.from_dict(svm_raw)
                           if isinstance(svm_raw, dict) else svm_raw)
            tx = decode_transaction_from_payload(svm_payload)
            payer = get_token_payer_from_transaction(tx)
            if payer:
                return str(payer)
        except Exception:
            pass
        return None
    except Exception:
        return None


# ===== Cardano payer capture (receipts-1.3.6) =====
#
# The Cardano Foundation facilitator's settle response carries no
# payer (its verify path resolves one — the owner of the payment's
# nonce UTxO — but the settle JSON omits it), so before 1.3.6 every
# Cardano settlement was recorded with payer null and payer-bound
# recovery answered 501 unsupported_no_payer_recorded. From 1.3.6
# the Cardano rail captures the payer at settlement time from the
# payment header the buyer presented: the payload's nonce UTxO ref
# is resolved through Koios /utxo_info — the same definition the
# facilitator itself uses (payer = owner of the nonce UTxO) — and
# the owner's bech32 address is what gets stored, the form
# _cardano_payment_credential reads the blake2b-224 payment
# credential from. Records settled before the fix are untouched:
# they keep payer null and keep answering
# unsupported_no_payer_recorded; a signed receipt is never
# rewritten. Any failure (undecodable payload, Koios unreachable,
# unexpected shape) returns None and the settlement records
# exactly as before — capture can never take a settlement down.

_KOIOS_BASE = os.environ.get(
    "KOIOS_BASE_URL", "https://api.koios.rest/api/v1").rstrip("/")


def _cardano_payer_from_headers(headers):
    """Payer (bech32 address) for a Cardano payment, captured from
    the presented payment header: decode the x402 envelope, take
    the payload's nonce UTxO ref, and resolve its owner address
    via Koios /utxo_info. Returns None on any failure. Never
    raises."""
    try:
        raw = None
        for name in ("payment-signature", "x-payment"):
            try:
                raw = headers.get(name)
            except Exception:
                raw = None
            if raw:
                break
        if not raw:
            return None
        envelope = None
        try:
            envelope = json.loads(base64.b64decode(raw))
        except Exception:
            try:
                envelope = json.loads(raw)
            except Exception:
                envelope = None
        if not isinstance(envelope, dict):
            return None
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            return None
        nonce = payload.get("nonce")
        if not isinstance(nonce, str) or "#" not in nonce:
            return None
        body = json.dumps({"_utxo_refs": [nonce],
                           "_extended": False}).encode("utf-8")
        req = urllib.request.Request(
            _KOIOS_BASE + "/utxo_info", data=body,
            headers={"Content-Type": "application/json",
                     "User-Agent": "manteclaw-x402-receipts/1.3.6"},
            method="POST")
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            rows = json.loads(resp.read().decode("utf-8"))
        if not isinstance(rows, list) or not rows:
            return None
        row = rows[0]
        addr = row.get("address")
        if not addr:
            pa = row.get("payment_addr")
            if isinstance(pa, dict):
                addr = pa.get("bech32")
        if isinstance(addr, str) and addr.startswith("addr1"):
            return addr
        return None
    except Exception:
        return None


def note_hit(src, endpoint, payer=None):
    """Queue a request hit for the shared registry (attribution
    table). Fire-and-forget like every write-through here: never
    blocks, never raises, silently dropped when no shared
    registry is configured."""
    try:
        _shared_enqueue(("hit", {
            "src": normalize_src(src),
            "endpoint": str(endpoint or "")[:256],
            "payer": str(payer)[:128] if payer else None,
        }))
    except Exception:
        pass

def is_used(fingerprint):
    """True when this fingerprint already settled a paid call.
    FAILS CLOSED (raises ReplayStoreUnavailable) when the local
    registry is degraded, the shared registry is half-configured,
    a queued shared-record write still cannot land, or a
    configured shared registry cannot answer authoritatively."""
    reg = _registry()
    if reg.degraded:
        raise ReplayStoreUnavailable(reg.degraded)
    if reg.is_used(fingerprint):
        return True
    if _shared_misconfigured():
        raise ReplayStoreUnavailable(
            "shared registry half-configured "
            "(REGISTRY_URL/REGISTRY_SECRET)")
    if _shared_cfg():
        _flush_pending_shared()
        return _shared_is_used(fingerprint)
    return False


def is_any_used(fingerprints):
    """is_used() over every fingerprint variant of one presented
    payment (canonical + legacy). Local hits answer first; store
    errors propagate (fail closed)."""
    reg = _registry()
    if reg.degraded:
        raise ReplayStoreUnavailable(reg.degraded)
    for fp in fingerprints:
        if reg.is_used(fp):
            return True
    for fp in fingerprints:
        if is_used(fp):
            return True
    return False


def note_attempt(fingerprint):
    _registry().note_attempt(fingerprint)


def _verification_neighbour(receipt):
    """Verification neighbour for retrieval responses (Dec 25,
    2026): dated, beside the receipt, never inside it. Re-checks
    the stored receipt's signature against the current public key
    at retrieval time. Never raises."""
    now = datetime.fromtimestamp(time.time(), tz=timezone.utc)
    out = {
        "verified_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "verified_date": now.strftime("%Y-%m-%d"),
        "convention_dated": "2026-12-25",
        "key_id": None,
        "key_fingerprint": None,
        "receipt_format_version": None,
        "signature_valid": None,
        "note": (
            "Checked by this server at retrieval time; verify "
            "independently with the public key at "
            "/.well-known/receipt-key. The signed receipt itself "
            "is unchanged by retrieval."),
    }
    try:
        s = _load_signer()
        if s:
            out["key_fingerprint"] = (
                "sha256:" + hashlib.sha256(s[1]).hexdigest())
            out["key_id"] = key_id()
        if isinstance(receipt, dict):
            out["receipt_format_version"] = receipt.get("version")
            if receipt.get("key_id"):
                out["key_id"] = receipt["key_id"]
            if s and receipt.get("signature"):
                r = {k: v for k, v in receipt.items()
                     if k != "signature"}
                if r.get("version") == 1:
                    data = json.dumps(
                        r, sort_keys=True, separators=(",", ":"),
                        ensure_ascii=False).encode("utf-8")
                else:
                    data = json.dumps(
                        r, separators=(",", ":"),
                        ensure_ascii=False).encode("utf-8")
                try:
                    sig = base64.b64decode(receipt["signature"])
                    out["signature_valid"] = bool(
                        _ed25519_verify(s[1], data, sig))
                except Exception:
                    out["signature_valid"] = False
    except Exception:
        pass
    return out


def _client_reference_echo(receipt):
    """Presence + hash of the optional signed client reference
    (Dec 25, 2026). The raw reference is never stored."""
    ref = (receipt.get("client_reference_sha256")
           if isinstance(receipt, dict) else None)
    return {
        "present": bool(ref),
        "client_reference_sha256": ref,
        "signed": bool(ref),
        "dated": "2026-12-25",
        "note": (
            "Bound inside the signed receipt at issuance when "
            "the payer sent X-Manteclaw-Reference / X-Reference; "
            "absent on receipts issued without one."
            if ref else
            "No client reference was bound to this receipt "
            "(optional X-Manteclaw-Reference header, built "
            "2026-12-25)."),
    }


def retrieve(key, request_headers):
    """Caller-facing receipt retrieval (advisement item 1).

    ``key`` is a call ID, payment fingerprint or settlement hash.
    Authentication is from the payer side: the caller presents the
    original payment header on the retrieval request, and its
    SHA-256 must equal the settled record's fingerprint. The key
    alone never suffices. Returns (status, payload) with status one
    of: ok, legacy, not_found, auth_required, forbidden."""
    # Existence oracle guard: without a presented payment header
    # the answer is auth_required whether or not the key exists;
    # with one, unknown and mismatched keys answer identically.
    presented = fingerprints_from_headers(request_headers)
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
    rec = _registry().lookup(key)
    source = "local" if rec is not None else None
    if rec is None and _shared_cfg():
        # Local miss: the call may have settled on another machine
        # of this rail. The shared registry holds every machine's
        # records; the payer-side authentication below is applied
        # to the shared record exactly as to a local one.
        rec = _shared_lookup(key)
        source = "shared" if rec is not None else None
    if rec is None or (rec["fingerprint"] not in presented
                       and not (set(rec.get("aliases") or [])
                                & set(presented))):
        return "forbidden", {
            "error": "payment_header_mismatch",
            "message": (
                "The presented payment header does not match a "
                "settled payment for that key on this service. "
                "Only the payer can retrieve a call's receipt."),
        }
    temporal = _temporal_fields(rec, source)
    if rec.get("receipt"):
        try:
            receipt = json.loads(base64.b64decode(rec["receipt"]))
        except Exception:
            receipt = None
        if isinstance(receipt, dict):
            payload = {
                "receipt": receipt,
                "receipt_header": rec["receipt"],
                "receipt_header_name": "X-MANTECLAW-RECEIPT",
                "next_call": next_call_suggestion(receipt),
            }
            payload.update(temporal)
            payload["verification_neighbour"] = \
                _verification_neighbour(receipt)
            payload["client_reference"] = \
                _client_reference_echo(receipt)
            return "ok", payload
    payload = {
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
    payload.update(temporal)
    payload["settlement_record"]["settlement_time"] = \
        temporal["settlement_time"]
    payload["verification_neighbour"] = _verification_neighbour(None)
    payload["client_reference"] = _client_reference_echo(None)
    return "legacy", payload


def _settlement_time_of(rec):
    """The settlement timestamp for a record: the explicit
    settlement_time field when present (records written from
    Dec 21, 2026), else the record's ts (the receipt's issued_at,
    which has always been the settlement time)."""
    return rec.get("settlement_time") or rec.get("ts")


def _temporal_fields(rec, source):
    """Temporal / sync metadata for a found record (Dec 21, 2026,
    Item 1). Lets a caller distinguish 'settled, write-through /
    backfill pending' from 'fully synced': a local hit is confirmed
    against the shared registry; a shared hit is synced by
    construction; with no shared registry configured the record is
    local_only. Never raises."""
    if source == "shared":
        status, confirmed = "synced", True
    elif _shared_cfg():
        shared = _shared_lookup(rec.get("fingerprint") or "")
        if shared is not None:
            status, confirmed = "synced", True
        else:
            status, confirmed = "pending_sync", False
            # Observability (Dec 21, 2026): a pending_sync state was
            # previously visible only in this one response and logged
            # nowhere; count the observation at the shared registry
            # so the daily digest can report how often it happens.
            _shared_note_event(
                "pending_sync", fingerprint=rec.get("fingerprint"))
    else:
        status, confirmed = "local_only", False
    return {
        "settlement_time": _settlement_time_of(rec),
        "sync_status": status,
        "shared_registry_confirmed": confirmed,
        "last_write_through": (
            "confirmed" if confirmed else
            "pending" if status == "pending_sync" else
            "not_configured"),
    }


def _find_record(key):
    """(record, source) by fingerprint / call ID / settlement hash:
    local registry first, then the shared registry. (None, None)
    when unknown in both."""
    rec = _registry().lookup(key)
    if rec is not None:
        return rec, "local"
    if _shared_cfg():
        rec = _shared_lookup(key)
        if rec is not None:
            return rec, "shared"
    return None, None


def _receipt_of(rec):
    if rec and rec.get("receipt"):
        try:
            r = json.loads(base64.b64decode(rec["receipt"]))
            return r if isinstance(r, dict) else None
        except Exception:
            return None
    return None


def _payer_of(rec):
    """The payer identity stored for a settlement: the record's
    payer field (written from Dec 21, 2026) or, for older records,
    the payer bound inside the stored signed receipt."""
    if rec.get("payer"):
        return rec["payer"]
    receipt = _receipt_of(rec)
    return receipt.get("payer") if receipt else None


def _rail_of(rec):
    receipt = _receipt_of(rec)
    if receipt and receipt.get("rail"):
        return receipt["rail"]
    return rail_for_network(rec.get("network"), shared_rail())


# ===== payer-bound receipt recovery (Dec 21, 2026, Item 2) =====
#
# An ADDITIONAL retrieval auth path; the payment-header path above
# is untouched. Flow: POST /receipt-recovery/challenge names a
# settled call (call_id / fingerprint / settlement_hash) and gets a
# single-use, 5-minute challenge whose canonical message binds that
# call; the payer signs the message with the settlement wallet;
# POST /receipt-recovery/redeem verifies the signature against the
# payer stored in the settlement record and only then returns the
# receipt. Challenges are consumed on FIRST use — success or
# failure — and signatures are never stored or logged.
#
# Rail support, decided from what the record actually stores:
#   base / polygon — payer is an EVM address; EIP-191 personal_sign
#     recovery must equal it (case-insensitive, checksum-normalized).
#   solana — payer is a base58 Ed25519 pubkey; the signature must
#     verify against it.
#   xrpl / cardano (receipts-1.3.5) — the record stores only a
#     HASHED payer identity (XRPL classic address; Cardano bech32
#     address whose payment credential is a key hash) and no
#     public key, so the claimant SUPPLIES their public key in the
#     redeem request. The server derives the payer identity from
#     the supplied key and requires an EXACT match with the stored
#     record BEFORE any signature check (XRPL: account ID =
#     HASH160(pubkey) encoded as the classic address; Cardano:
#     key hash = blake2b-224(pubkey) vs the stored payment
#     credential). Only then is the challenge signature verified
#     with that supplied key. Hash mismatch and bad signature both
#     fail closed with the same 403 signature_mismatch. No new
#     payer data is stored anywhere.

_RECOVERY_TTL = 300.0          # challenge lifetime, seconds (<=5 min)
_RECOVERY_RAILS_EVM = ("base", "polygon")
_RECOVERY_RAILS_SOL = ("solana",)
_RECOVERY_RAILS_XRPL = ("xrpl",)
_RECOVERY_RAILS_ADA = ("cardano",)
_RECOVERY_RAILS_ALL = (_RECOVERY_RAILS_EVM + _RECOVERY_RAILS_SOL
                       + _RECOVERY_RAILS_XRPL + _RECOVERY_RAILS_ADA)
_RECOVERY_UNSUPPORTED = ()

_B58_ALPHABET = \
    "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _b58decode(text):
    if not isinstance(text, str) or len(text) > 256:
        raise ValueError("base58 input too large")
    n = 0
    for ch in text.strip():
        idx = _B58_ALPHABET.find(ch)
        if idx < 0:
            raise ValueError("bad base58")
        n = n * 58 + idx
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(text) - len(text.lstrip("1"))
    return b"\x00" * pad + raw


def _b58encode(raw):
    pad = len(raw) - len(raw.lstrip(b"\x00"))
    n = int.from_bytes(raw, "big") if raw.strip(b"\x00") else 0
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _B58_ALPHABET[r] + out
    return "1" * pad + out


def _sig_bytes(value):
    """Decode a client signature given as 0x-hex, hex, base64 or
    base58. Returns bytes or None."""
    if not isinstance(value, str) or not value.strip() \
            or len(value) > 4096:
        return None
    v = value.strip()
    try:
        if v.startswith(("0x", "0X")):
            return bytes.fromhex(v[2:])
        if len(v) % 2 == 0 and all(
                c in "0123456789abcdefABCDEF" for c in v):
            return bytes.fromhex(v)
    except Exception:
        pass
    try:
        return base64.b64decode(v, validate=True)
    except Exception:
        pass
    try:
        return _b58decode(v)
    except Exception:
        return None


# -- pure-python Keccak-256 + secp256k1 recovery (fallback when
# eth-account is unavailable, e.g. the XRPL/Cardano hosts; the EVM
# hosts use eth-account when importable). Keccak here is the
# original Keccak padding (0x01), NOT NIST SHA3 (0x06).

_KECCAK_RC = [
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A,
    0x8000000080008000, 0x000000000000808B, 0x0000000080000001,
    0x8000000080008081, 0x8000000000008009, 0x000000000000008A,
    0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089,
    0x8000000000008003, 0x8000000000008002, 0x8000000000000080,
    0x000000000000800A, 0x800000008000000A, 0x8000000080008081,
    0x8000000000008080, 0x0000000080000001, 0x8000000080008008]
_KECCAK_R = [
    [0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61],
    [28, 55, 25, 21, 56], [27, 20, 39, 8, 14]]
_MASK64 = (1 << 64) - 1


def _keccak256(data):
    def rol(x, n):
        return ((x << n) | (x >> (64 - n))) & _MASK64 if n else x

    rate = 136
    padded = bytearray(data)
    padded.append(0x01)
    while len(padded) % rate != rate - 1:
        padded.append(0x00)
    padded.append(0x80)
    state = [[0] * 5 for _ in range(5)]
    for off in range(0, len(padded), rate):
        block = padded[off:off + rate]
        for i in range(rate // 8):
            lane = int.from_bytes(block[i * 8:(i + 1) * 8], "little")
            state[i % 5][i // 5] ^= lane
        for rc in _KECCAK_RC:
            c = [state[x][0] ^ state[x][1] ^ state[x][2]
                 ^ state[x][3] ^ state[x][4] for x in range(5)]
            d = [c[(x - 1) % 5] ^ rol(c[(x + 1) % 5], 1)
                 for x in range(5)]
            for x in range(5):
                for y in range(5):
                    state[x][y] ^= d[x]
            b = [[0] * 5 for _ in range(5)]
            for x in range(5):
                for y in range(5):
                    b[y][(2 * x + 3 * y) % 5] = rol(
                        state[x][y], _KECCAK_R[x][y])
            for x in range(5):
                for y in range(5):
                    state[x][y] = b[x][y] ^ (
                        (~b[(x + 1) % 5][y]) & b[(x + 2) % 5][y])
            state[0][0] ^= rc
    out = bytearray()
    for i in range(4):
        out += state[i % 5][i // 5].to_bytes(8, "little")
    return bytes(out[:32])


_SECP_P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
_SECP_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141


def _ec_add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2 and (y1 + y2) % _SECP_P == 0:
        return None
    if p1 == p2:
        m = (3 * x1 * x1) * pow(2 * y1, -1, _SECP_P) % _SECP_P
    else:
        m = (y2 - y1) * pow((x2 - x1) % _SECP_P, -1, _SECP_P) % _SECP_P
    x3 = (m * m - x1 - x2) % _SECP_P
    return x3, (m * (x1 - x3) - y1) % _SECP_P


def _ec_mul(k, point):
    result = None
    addend = point
    while k:
        if k & 1:
            result = _ec_add(result, addend)
        addend = _ec_add(addend, addend)
        k >>= 1
    return result


def _checksum_addr(addr_hex_lower):
    digest = _keccak256(addr_hex_lower.encode("ascii")).hex()
    out = "0x"
    for ch, h in zip(addr_hex_lower, digest):
        out += ch.upper() if int(h, 16) >= 8 else ch
    return out


def _evm_recover_pure(message, sig):
    if len(sig) != 65:
        return None
    r = int.from_bytes(sig[:32], "big")
    s = int.from_bytes(sig[32:64], "big")
    v = sig[64]
    if v >= 27:
        v -= 27
    if v not in (0, 1) or not (0 < r < _SECP_N and 0 < s < _SECP_N):
        return None
    digest = _keccak256(
        b"\x19Ethereum Signed Message:\n"
        + str(len(message)).encode("ascii") + message)
    z = int.from_bytes(digest, "big")
    x = r
    if x >= _SECP_P:
        return None
    alpha = (pow(x, 3, _SECP_P) + 7) % _SECP_P
    beta = pow(alpha, (_SECP_P + 1) // 4, _SECP_P)
    y = beta if (beta % 2) == v else _SECP_P - beta
    r_point = (x, y)
    if _ec_mul(_SECP_N, r_point) is not None:
        return None
    r_inv = pow(r, -1, _SECP_N)
    q = _ec_mul(r_inv, _ec_add(
        _ec_mul(s, r_point),
        _ec_mul((-z) % _SECP_N,
                (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
                 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8))))
    if q is None:
        return None
    pub = q[0].to_bytes(32, "big") + q[1].to_bytes(32, "big")
    return _checksum_addr(_keccak256(pub)[-20:].hex())


def _evm_recover(message, sig):
    """Recover the EIP-191 signer address of `message` (bytes) from
    a 65-byte signature; checksummed address or None."""
    try:
        from eth_account import Account
        from eth_account.messages import encode_defunct
        return Account.recover_message(
            encode_defunct(primitive=message),
            signature=sig)
    except Exception:
        pass
    try:
        return _evm_recover_pure(message, sig)
    except Exception:
        return None


def _sol_verify(payer_pubkey_b58, message, sig):
    if len(sig) != 64:
        return False
    try:
        pub = _b58decode(payer_pubkey_b58)
    except Exception:
        return False
    if len(pub) != 32:
        return False
    # Strict small-order gate first (defined below; resolved at
    # call time), then the shared verifier -- a backend that
    # rejects must not fall through to a laxer one.
    return _ed25519_verify(pub, message, sig)


# ===== supplied-key recovery for hashed-payer rails (1.3.5) =====
#
# XRPL signature construction: the signature is over the EXACT
# canonical recovery message bytes (UTF-8), the same bytes every
# rail uses. Ed25519 keys (33-byte key, 0xED prefix + 32-byte key):
# a plain Ed25519 signature over those bytes, verified with the
# key bytes after the prefix. secp256k1 keys (33-byte compressed
# key, 0x02/0x03 prefix): an ECDSA signature (DER-encoded, as
# XRPL tooling emits, or raw r || s) whose ECDSA digest is
# SHA512Half(message bytes) — exactly the construction xrpl-py
# signs/verifies with (the message is SHA512-halved and that
# half is the ECDSA digest), so standard XRPL wallet tooling
# produces verifiable signatures — verified against the
# decompressed key.
#
# Cardano signature construction (CIP-30-style, as implemented
# here): a plain Ed25519 signature over the EXACT canonical
# recovery message bytes (UTF-8) — i.e. the data-signing payload
# is the raw challenge message itself, NOT a COSE_Sign1 envelope
# and NOT hashed first; the 32-byte Ed25519 payment public key is
# supplied raw in the redeem request. Identity: blake2b-224 of
# that key must equal the payment credential (bytes 1..29 of the
# bech32-decoded stored address).

_XRPL_B58 = "rpshnaf39wBUDNEGHJKLM4PQRST7VWXYZ2bcdeCg65jkm8oFqi1tuvAxyz"


def _ripemd160(data):
    try:
        h = hashlib.new("ripemd160")
        h.update(data)
        return h.digest()
    except Exception:
        return _ripemd160_pure(data)


def _ripemd160_pure(data):
    # Pure-python RIPEMD-160 (fallback: OpenSSL 3 slim images may
    # not offer ripemd160). Standard spec constants.
    rl = [0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,7,4,13,1,10,6,15,3,
          12,0,9,5,2,14,11,8,3,10,14,4,9,15,8,1,2,7,0,6,13,11,5,
          12,1,9,11,10,0,8,12,4,13,3,7,15,14,5,6,2,4,0,5,9,7,12,
          2,10,14,1,3,8,11,6,15,13]
    rr = [5,14,7,0,9,2,11,4,13,6,15,8,1,10,3,12,6,11,3,7,0,13,5,10,
          14,15,8,12,4,9,1,2,15,5,1,3,7,14,6,9,11,8,12,2,10,0,4,
          13,8,6,4,1,3,11,15,0,5,12,2,13,9,7,10,14,12,15,10,4,1,5,
          8,7,6,2,13,14,0,3,9,11]
    sl = [11,14,15,12,5,8,7,9,11,13,14,15,6,7,9,8,7,6,8,13,11,9,7,
          15,7,12,15,9,11,7,13,12,11,13,6,7,14,9,13,15,14,8,13,6,
          5,12,7,5,11,12,14,15,14,15,9,8,9,14,5,6,8,6,5,12,9,15,5,
          11,6,8,13,12,5,12,13,14,11,8,5,6]
    sr = [8,9,9,11,13,15,15,5,7,7,8,11,14,14,12,6,9,13,15,7,12,8,
          9,11,7,7,12,7,6,15,13,11,9,7,15,11,8,6,6,14,12,13,5,14,
          13,13,7,5,15,5,8,11,14,14,6,14,6,9,12,9,12,5,15,8,8,5,
          12,9,12,5,14,6,8,13,6,5,15,13,11,11]
    kl = [0x00000000, 0x5A827999, 0x6ED9EBA1, 0x8F1BBCDC, 0xA953FD4E]
    kr = [0x50A28BE6, 0x5C4DD124, 0x6D703EF3, 0x7A6D76E9, 0x00000000]
    M = 0xFFFFFFFF
    def f(j, x, y, z):
        if j < 16: return x ^ y ^ z
        if j < 32: return (x & y) | (~x & z)
        if j < 48: return (x | ~y) ^ z
        if j < 64: return (x & z) | (y & ~z)
        return x ^ (y | ~z)
    def rol(x, n): return ((x << n) | (x >> (32 - n))) & M
    msg = bytearray(data)
    bitlen = (len(msg) * 8) & 0xFFFFFFFFFFFFFFFF
    msg.append(0x80)
    while len(msg) % 64 != 56: msg.append(0)
    msg += bitlen.to_bytes(8, "little")
    h = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0]
    for off in range(0, len(msg), 64):
        x = [int.from_bytes(msg[off+4*i:off+4*i+4], "little")
             for i in range(16)]
        al, bl, cl, dl, el = h
        ar, br, cr, dr, er = h
        for j in range(80):
            t = (rol((al + f(j, bl, cl, dl) + x[rl[j]] + kl[j//16])
                     & M, sl[j]) + el) & M
            al, el, dl, cl, bl = el, dl, rol(cl, 10), bl, t
            t = (rol((ar + f(79-j, br, cr, dr) + x[rr[j]] + kr[j//16])
                     & M, sr[j]) + er) & M
            ar, er, dr, cr, br = er, dr, rol(cr, 10), br, t
        t = (h[1] + cl + dr) & M
        h[1] = (h[2] + dl + er) & M
        h[2] = (h[3] + el + ar) & M
        h[3] = (h[4] + al + br) & M
        h[4] = (h[0] + bl + cr) & M
        h[0] = t
    return b"".join(v.to_bytes(4, "little") for v in h)


def _xrpl_classic_address(pubkey):
    """Classic address for a 33-byte XRPL public key, or None."""
    if not pubkey or len(pubkey) != 33 or pubkey[0] not in (
            0xED, 0x02, 0x03):
        return None
    account_id = _ripemd160(hashlib.sha256(pubkey).digest())
    payload = b"\x00" + account_id
    checksum = hashlib.sha256(
        hashlib.sha256(payload).digest()).digest()[:4]
    raw = payload + checksum
    n = int.from_bytes(raw, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _XRPL_B58[r] + out
    pad = len(raw) - len(raw.lstrip(b"\x00"))
    return _XRPL_B58[0] * pad + out


_BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _bech32_decode(addr):
    """Bech32 (BIP-173) decode -> payload bytes (5->8 bit regroup,
    no padding), or None."""
    if not isinstance(addr, str) or not addr or len(addr) > 1023:
        return None
    if addr != addr.lower() and addr != addr.upper():
        return None  # mixed case is invalid bech32
    addr = addr.strip().lower()
    pos = addr.rfind("1")
    if pos < 1 or pos + 7 > len(addr):
        return None
    hrp = addr[:pos]
    if any(ord(c) < 33 or ord(c) > 126 for c in hrp):
        return None
    try:
        data = [_BECH32_CHARSET.index(c) for c in addr[pos+1:]]
    except ValueError:
        return None
    if len(data) < 6:
        return None
    # BIP-173 checksum (polymod == 1); previously the checksum
    # was dropped unverified, so a corrupted address decoded to
    # a wrong payment credential.
    chk = 1
    for c in hrp:
        chk = _bech32_polymod_step(chk, ord(c) >> 5)
    chk = _bech32_polymod_step(chk, 0)
    for c in hrp:
        chk = _bech32_polymod_step(chk, ord(c) & 31)
    for v in data:
        chk = _bech32_polymod_step(chk, v)
    if chk != 1:
        return None
    data = data[:-6]
    acc, bits, out = 0, 0, bytearray()
    for v in data:
        acc = (acc << 5) | v
        bits += 5
        while bits >= 8:
            bits -= 8
            out.append((acc >> bits) & 0xFF)
    if bits >= 5 or ((acc << (8 - bits)) & 0xFF):
        return None  # non-zero / oversize padding
    return bytes(out)


def _bech32_polymod_step(chk, v):
    top = chk >> 25
    chk = ((chk & 0x1FFFFFF) << 5) ^ v
    for i, gen in enumerate((0x3B6A57B2, 0x26508E6D, 0x1EA119FA,
                             0x3D4233DD, 0x2A1462B3)):
        if (top >> i) & 1:
            chk ^= gen
    return chk


def _cardano_payment_credential(stored_payer):
    """The stored payment credential (28-byte key hash) from a
    stored Cardano payer: a bech32 address (credential = payload
    bytes 1..29) or a bare 56-hex-char key hash. None otherwise."""
    if not isinstance(stored_payer, str) or not stored_payer:
        return None
    p = stored_payer.strip()
    if len(p) == 56 and all(c in "0123456789abcdefABCDEF"
                            for c in p):
        return bytes.fromhex(p)
    raw = _bech32_decode(p)
    if raw and len(raw) >= 29:
        return raw[1:29]
    return None


_ED_Q = 2**255 - 19
_ED_L = 2**252 + 27742317777372353535851937790883648493


def _ed25519_verify_pure(pub, message, sig):
    if len(pub) != 32 or len(sig) != 64:
        return False
    try:
        def inv(x): return pow(x, _ED_Q - 2, _ED_Q)
        d = -121665 * inv(121666) % _ED_Q
        def decode_point(bts):
            y = int.from_bytes(bts, "little") & (2**255 - 1)
            sign = (bts[31] >> 7) & 1
            if y >= _ED_Q: return None
            xx = (y*y - 1) * inv(d*y*y + 1) % _ED_Q
            x = pow(xx, (_ED_Q + 3)//8, _ED_Q)
            if (x*x - xx) % _ED_Q != 0:
                x = x * pow(2, (_ED_Q - 1)//4, _ED_Q) % _ED_Q
            if (x*x - xx) % _ED_Q != 0: return None
            if x & 1 != sign: x = _ED_Q - x
            return (x, y)
        def add(P, Q):
            x1, y1 = P; x2, y2 = Q
            t = d * x1 * x2 * y1 * y2 % _ED_Q
            return ((x1*y2 + x2*y1) * inv(1 + t) % _ED_Q,
                    (y1*y2 + x1*x2) * inv(1 - t) % _ED_Q)
        def mul(P, e):
            Q = (0, 1)
            while e:
                if e & 1: Q = add(Q, P)
                P = add(P, P); e >>= 1
            return Q
        gy = 4 * inv(5) % _ED_Q
        gxx = (gy*gy - 1) * inv(d*gy*gy + 1) % _ED_Q
        gx = pow(gxx, (_ED_Q + 3)//8, _ED_Q)
        if (gx*gx - gxx) % _ED_Q != 0:
            gx = gx * pow(2, (_ED_Q - 1)//4, _ED_Q) % _ED_Q
        if gx & 1: gx = _ED_Q - gx
        base = (gx, gy)
        a_point = decode_point(pub)
        r_point = decode_point(sig[:32])
        if a_point is None or r_point is None: return False
        s_val = int.from_bytes(sig[32:], "little")
        if s_val >= _ED_L: return False
        h = int.from_bytes(hashlib.sha512(
            sig[:32] + pub + message).digest(), "little")
        return mul(base, s_val) == add(r_point, mul(a_point, h))
    except Exception:
        return False


def _ed25519_point_strict(data):
    """True iff data is a canonical Ed25519 point encoding of a
    prime-order-subgroup point: on-curve, y < q, x=0 sign bit 0,
    and [8]P != identity (rejects small-order / weak keys and R
    values, against which cofactorless verification is forgeable
    regardless of which crypto backend runs)."""
    if len(data) != 32:
        return False
    try:
        def inv(x): return pow(x, _ED_Q - 2, _ED_Q)
        d = -121665 * inv(121666) % _ED_Q
        y = int.from_bytes(data, "little") & (2**255 - 1)
        sign = (data[31] >> 7) & 1
        if y >= _ED_Q:
            return False
        xx = (y*y - 1) * inv(d*y*y + 1) % _ED_Q
        x = pow(xx, (_ED_Q + 3)//8, _ED_Q)
        if (x*x - xx) % _ED_Q != 0:
            x = x * pow(2, (_ED_Q - 1)//4, _ED_Q) % _ED_Q
        if (x*x - xx) % _ED_Q != 0:
            return False
        if x == 0 and sign:
            return False
        if x & 1 != sign:
            x = _ED_Q - x
        def add(P, Q):
            x1, y1 = P; x2, y2 = Q
            t = d * x1 * x2 * y1 * y2 % _ED_Q
            return ((x1*y2 + x2*y1) * inv(1 + t) % _ED_Q,
                    (y1*y2 + x1*x2) * inv(1 - t) % _ED_Q)
        p = (x, y)
        for _ in range(3):
            p = add(p, p)
        return p != (0, 1)
    except Exception:
        return False


def _ed25519_verify(pub, message, sig):
    if len(sig) != 64 or len(pub) != 32:
        return False
    if not _ed25519_point_strict(pub) \
            or not _ed25519_point_strict(sig[:32]):
        return False
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey)
        Ed25519PublicKey.from_public_bytes(pub).verify(sig, message)
        return True
    except ImportError:
        pass
    except Exception:
        return False
    try:
        from nacl.signing import VerifyKey
        VerifyKey(pub).verify(message, sig)
        return True
    except ImportError:
        pass
    except Exception:
        return False
    return _ed25519_verify_pure(pub, message, sig)


def _secp256k1_verify(pubkey33, digest, sig):
    """ECDSA verify over a 32-byte digest against a 33-byte
    compressed secp256k1 key, using the pure EC helpers. The
    signature may be raw r||s (64 bytes) or DER-encoded (the
    XRPL tooling default)."""
    if len(pubkey33) != 33 or pubkey33[0] not in (0x02, 0x03) \
            or len(digest) != 32 or not (64 <= len(sig) <= 128):
        return False
    if len(sig) != 64:
        # DER: SEQUENCE { INTEGER r, INTEGER s }
        try:
            if sig[0] != 0x30:
                return False
            pos = 2 if sig[1] < 0x80 else 3
            if sig[pos] != 0x02:
                return False
            rlen = sig[pos + 1]
            r = int.from_bytes(
                sig[pos + 2:pos + 2 + rlen], "big")
            pos += 2 + rlen
            if sig[pos] != 0x02:
                return False
            slen = sig[pos + 1]
            s_int = int.from_bytes(
                sig[pos + 2:pos + 2 + slen], "big")
            sig = (r.to_bytes(32, "big")
                   + s_int.to_bytes(32, "big"))
        except Exception:
            return False
    try:
        x = int.from_bytes(pubkey33[1:], "big")
        if x >= _SECP_P: return False
        alpha = (pow(x, 3, _SECP_P) + 7) % _SECP_P
        beta = pow(alpha, (_SECP_P + 1)//4, _SECP_P)
        y = beta if (beta % 2) == (pubkey33[0] & 1) else _SECP_P - beta
        if (y*y - alpha) % _SECP_P != 0: return False
        q = (x, y)
        r = int.from_bytes(sig[:32], "big")
        s = int.from_bytes(sig[32:], "big")
        if not (0 < r < _SECP_N and 0 < s < _SECP_N): return False
        z = int.from_bytes(digest, "big")
        w = pow(s, -1, _SECP_N)
        point = _ec_add(_ec_mul(z * w % _SECP_N,
                        (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
                         0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)),
                        _ec_mul(r * w % _SECP_N, q))
        return point is not None and point[0] % _SECP_N == r
    except Exception:
        return False


def _xrpl_verify(pubkey, message, sig):
    if not pubkey or len(pubkey) != 33:
        return False
    if pubkey[0] == 0xED:
        return _ed25519_verify(pubkey[1:], message, sig)
    if pubkey[0] in (0x02, 0x03):
        return _secp256k1_verify(
            pubkey, hashlib.sha512(message).digest()[:32], sig)
    return False



def _recovery_challenge_impl(key):
    """Issue a single-use payer-bound recovery challenge for the
    settled call identified by `key`. Returns (status, payload)
    with status one of: ok, not_found, unsupported_on_this_rail,
    unsupported_no_payer, rate_limited."""
    rec, _source = _find_record(key)
    if rec is None:
        return "not_found", {
            "error": "receipt_not_found",
            "message": (
                "No settled call matches that call_id, fingerprint "
                "or settlement_hash on this service."),
        }
    rail = _rail_of(rec)
    if rail in _RECOVERY_UNSUPPORTED or (
            rail not in _RECOVERY_RAILS_ALL):
        return "unsupported_on_this_rail", {
            "error": "unsupported_on_this_rail",
            "rail": rail,
            "message": (
                "Payer-bound signature recovery is not supported on "
                "this rail. Use the original payment-header "
                "retrieval (GET /receipt)."),
        }
    payer = _payer_of(rec)
    if not payer:
        return "unsupported_no_payer", {
            "error": "unsupported_no_payer_recorded",
            "rail": rail,
            "message": (
                "This settlement record carries no payer identity, "
                "so there is nothing to verify a signature against. "
                "Use the original payment-header retrieval."),
        }
    reg = _registry()
    if not reg.recovery_rate_ok(
            "challenge", rec["fingerprint"], 20, 600.0):
        return "rate_limited", {
            "error": "rate_limited",
            "message": (
                "Too many recovery challenges for this call; "
                "try again later."),
        }
    now = time.time()
    expires = now + _RECOVERY_TTL
    nonce = secrets.token_hex(32)
    challenge_id = str(uuid.uuid4())
    expires_iso = datetime.fromtimestamp(
        expires, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    message = "\n".join([
        "manteclaw-receipt-recovery/v1",
        "rail: " + str(rail),
        "call_id: " + str(rec.get("call_id")),
        "payment_fingerprint: " + str(rec.get("fingerprint")),
        "nonce: " + nonce,
        "expires_at: " + expires_iso,
    ])
    challenge = {
        "challenge_id": challenge_id,
        "nonce": nonce,
        "fingerprint": rec.get("fingerprint"),
        "call_id": rec.get("call_id"),
        "rail": rail,
        "payer": payer,
        "message": message,
        "expires_epoch": expires,
        "used": False,
    }
    try:
        reg.issue_challenge(challenge)
    except ReplayStoreUnavailable:
        return "store_unavailable", {
            "error": "challenge_store_unavailable",
            "message": (
                "The recovery-challenge store is unavailable; "
                "no challenge was issued. Retry later."),
        }
    shared_stored = False
    if _shared_cfg():
        # Multi-machine rails: the redeem may land on another
        # machine, so the challenge must live in the shared
        # registry too (its consume is atomic and central).
        # FAIL CLOSED: if the shared store cannot take it, burn
        # the local challenge and refuse — a local-only challenge
        # could be redeemed once per machine.
        shared_stored = _shared_store_challenge(challenge)
        if not shared_stored:
            try:
                reg.consume_challenge(challenge_id)
            except ReplayStoreUnavailable:
                pass
            return "store_unavailable", {
                "error": "challenge_store_unavailable",
                "message": (
                    "The shared recovery-challenge store is "
                    "unavailable; no challenge was issued. "
                    "Retry later."),
            }
    challenge_stored = "shared" if shared_stored else "local"
    return "ok", {
        "challenge_id": challenge_id,
        "nonce": nonce,
        "message": message,
        "sign_with": (
            "personal_sign (EIP-191) over the exact message text"
            if rail in _RECOVERY_RAILS_EVM else
            "Ed25519 signature over the exact message bytes (UTF-8)"
            if rail in _RECOVERY_RAILS_SOL + _RECOVERY_RAILS_ADA else
            "signature over the exact message bytes (UTF-8) with "
            "the account key (Ed25519 or secp256k1); redeem must "
            "also carry public_key (hex) — the derived classic "
            "address must match the stored payer"),
        "expires_at": expires_iso,
        "expires_in_seconds": int(_RECOVERY_TTL),
        "single_use": True,
        "challenge_store": challenge_stored,
    }


def recovery_challenge(key):
    """Public entry point: _recovery_challenge_impl plus
    observability counting (Dec 21, 2026). Challenge outcomes —
    issued, or rejected with the reason — were previously returned
    to the caller only and logged nowhere; they are now counted
    at the shared registry for the daily digest. Counting is
    fire-and-forget and never changes the outcome."""
    status, payload = _recovery_challenge_impl(key)
    if status == "ok":
        _shared_note_event("recovery_challenge", "issued")
    else:
        _shared_note_event("recovery_challenge_rejected", status)
    return status, payload


def _recovery_redeem_impl(challenge_id, signature, public_key=None):
    """Redeem a recovery challenge: the challenge is consumed on
    first use (success or failure), the signature must verify
    against the payer stored in the settlement record, and only
    then is the receipt returned (with the Item-1 temporal
    metadata). Returns (status, payload)."""
    reg = _registry()
    ch = None
    if challenge_id and _shared_cfg():
        # The shared registry is the authority: its consume is
        # atomic across all machines of all rails. FAIL CLOSED
        # when it cannot answer — falling back to this machine's
        # local store would let a challenge consumed on another
        # machine redeem again here.
        shared = _shared_consume_challenge(challenge_id)
        if shared is None:
            return "store_unavailable", {
                "error": "challenge_store_unavailable",
                "message": (
                    "The shared recovery-challenge store is "
                    "unavailable; the challenge was not "
                    "consumed. Retry later."),
            }
        sch, sreplayed = shared
        if sch is None:
            return "challenge_not_found", {
                "error": "challenge_not_found",
                "message": "Unknown recovery challenge.",
            }
        ch = dict(sch)
        ch["replayed"] = sreplayed
        # Mirror the consumption locally (best effort; the shared
        # consume above is authoritative).
        try:
            reg.consume_challenge(challenge_id)
        except ReplayStoreUnavailable:
            pass
    if ch is None:
        try:
            ch = reg.consume_challenge(challenge_id) \
                if challenge_id else None
        except ReplayStoreUnavailable:
            return "store_unavailable", {
                "error": "challenge_store_unavailable",
                "message": (
                    "The recovery-challenge store is "
                    "unavailable; the challenge was not "
                    "consumed. Retry later."),
            }
    if ch is None:
        return "challenge_not_found", {
            "error": "challenge_not_found",
            "message": "Unknown recovery challenge.",
        }
    if ch.get("replayed"):
        return "challenge_consumed", {
            "error": "challenge_already_used",
            "message": (
                "This challenge was already used. Challenges are "
                "single-use; request a new one."),
        }
    if time.time() > float(ch.get("expires_epoch") or 0):
        return "challenge_expired", {
            "error": "challenge_expired",
            "message": "This recovery challenge has expired.",
        }
    rec, source = _find_record(ch.get("fingerprint"))
    if rec is None:
        return "not_found", {
            "error": "receipt_not_found",
            "message": "The settled record for this challenge "
                       "could not be found.",
        }
    sig = _sig_bytes(signature)
    payer = ch.get("payer") or ""
    ok = False
    if sig is not None:
        message = (ch.get("message") or "").encode("utf-8")
        if ch.get("rail") in _RECOVERY_RAILS_XRPL + _RECOVERY_RAILS_ADA:
            # Supplied-key rails: derive the payer identity from the
            # claimant-supplied public key and require an EXACT
            # match with the stored record BEFORE any signature
            # check. Mismatch fails closed as signature_mismatch.
            pub = _sig_bytes(public_key)
            if ch.get("rail") in _RECOVERY_RAILS_XRPL:
                derived = _xrpl_classic_address(pub) if pub else None
                if derived is not None and derived == payer:
                    ok = _xrpl_verify(pub, message, sig)
            else:
                cred = _cardano_payment_credential(payer)
                if (pub is not None and len(pub) == 32
                        and cred is not None
                        and hashlib.blake2b(pub, digest_size=28)
                        .digest() == cred):
                    ok = _ed25519_verify(pub, message, sig)
        elif ch.get("rail") in _RECOVERY_RAILS_EVM:
            recovered = _evm_recover(message, sig)
            if recovered:
                try:
                    ok = _checksum_addr(
                        recovered[2:].lower()) == _checksum_addr(
                        payer[2:].lower())
                except Exception:
                    ok = recovered.lower() == payer.lower()
        elif ch.get("rail") in _RECOVERY_RAILS_SOL:
            ok = _sol_verify(payer, message, sig)
    if not ok:
        return "forbidden", {
            "error": "signature_mismatch",
            "message": (
                "The signature does not match the payer stored in "
                "the settlement record. Only the payer can recover "
                "this receipt. The challenge has been consumed."),
        }
    receipt = _receipt_of(rec)
    if receipt is None:
        return "legacy", {
            "error": "receipt_not_stored",
            "message": (
                "This call settled before receipts were persisted "
                "for retrieval, so the original signed receipt "
                "cannot be re-issued."),
            "settlement_record": {
                "call_id": rec.get("call_id"),
                "settlement_hash": rec.get("settlement_hash"),
                "payment_fingerprint": rec.get("fingerprint"),
                "network": rec.get("network"),
                "resource": rec.get("resource"),
                "settled_at": rec.get("ts"),
            },
            **_temporal_fields(rec, source),
        }
    payload = {
        "receipt": receipt,
        "receipt_header": rec["receipt"],
        "receipt_header_name": "X-MANTECLAW-RECEIPT",
        "recovered_via": "payer_signature",
    }
    payload.update(_temporal_fields(rec, source))
    payload["verification_neighbour"] = \
        _verification_neighbour(receipt)
    payload["client_reference"] = _client_reference_echo(receipt)
    return "ok", payload


# Redeem outcome -> observability reason. "ok" and "legacy" both
# mean the payer proved ownership (legacy: the record predates
# stored receipts, so the settlement record — not the receipt —
# is what comes back); every other status is a rejection, counted
# under a stable reason name.
_REDEEM_REASONS = {
    "challenge_not_found": "challenge_not_found",
    "challenge_consumed": "challenge_already_used",
    "challenge_expired": "challenge_expired",
    "not_found": "receipt_not_found",
    "forbidden": "signature_mismatch",
}


def recovery_redeem(challenge_id, signature, public_key=None):
    """Public entry point: _recovery_redeem_impl plus observability
    counting (Dec 21, 2026), same pattern as recovery_challenge:
    redeemed vs rejected-by-reason, counted at the shared registry,
    never affecting the outcome."""
    status, payload = _recovery_redeem_impl(
        challenge_id, signature, public_key)
    if status in ("ok", "legacy"):
        _shared_note_event("recovery_redeem", "redeemed")
    else:
        _shared_note_event(
            "recovery_redeem_rejected",
            _REDEEM_REASONS.get(status, status))
    return status, payload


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


def replay_unavailable_body():
    """HTTP 503 body for a payment-presenting request refused
    because the replay store could not prove the payment unused
    (fail closed). Nothing was verified, settled or charged."""
    return {
        "x402Version": 2,
        "error": "payment_replay_check_unavailable",
        "message": (
            "The payment replay registry is temporarily "
            "unavailable, so this payment was not verified, "
            "settled or charged. Retry the same payment later; "
            "do not sign a second payment for this call until "
            "the retry answers."),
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
        if not value or len(str(value)) > 262144:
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
        return str(value) if value.bit_length() <= 512 else None
    text = str(value).strip()
    if len(text) > 128:
        return None
    try:
        d = Decimal(text)
    except (InvalidOperation, ValueError, AttributeError):
        return text[:128]
    if not d.is_finite() or (d and (d.adjusted() > 100
                                    or d.as_tuple().exponent < -100)):
        return None  # exponent expansion (1e1000000) refused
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



def offer_terms_hash(*, resource, network, asset, pay_to, amount):
    """sha256 of canonical offered terms (mark ask Dec 31 2026).
    Binds receipt to offered terms; amount decimal-string normalized."""
    terms={"resource":resource,"scheme":"exact","network":network,
           "asset":asset,"payTo":pay_to,"amount":_decimal_string(amount)}
    blob=json.dumps(terms,sort_keys=True,separators=(",",":")).encode()
    return terms, hashlib.sha256(blob).hexdigest()

def issue_receipt(*, rail_default, network_hint, resource, method,
                  response_body, settle, accepted, fingerprint,
                  pay_to_default, req_digest=None,
                  client_reference_sha256=None, asset_default=None):
    s = _load_signer()
    if not s:
        return None
    sign, pub = s
    # Signed terms come from the facilitator settle result or
    # server-side defaults ONLY. `accepted` is client-presented
    # (its asset/payTo/amount/network are not covered by the
    # payment signature), so echoing it into a signed receipt
    # would let a payer mint a receipt claiming another asset,
    # payee or amount. Missing server-side values sign as null.
    network = settle.get("network") or network_hint
    _offer_terms,_offer_hash=offer_terms_hash(resource=resource,network=network,asset=settle.get("asset") or asset_default,pay_to=pay_to_default,amount=settle.get("amount"))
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
        "amount": _decimal_string(settle.get("amount")),
        "asset": settle.get("asset") or asset_default,
        "pay_to": pay_to_default,
        "payer": settle.get("payer"),
        "settlement_hash": settle.get("transaction"),
        "request_sha256": req_digest,
        "response_sha256": hashlib.sha256(response_body).hexdigest(),
        "payment_fingerprint": fingerprint,
        **({"client_reference_sha256": client_reference_sha256}
           if client_reference_sha256 else {}),
        # Native-vs-backfilled verdict label (Dec 29, 2026,
        # kerrigan ask): "native" is bound inside the signed
        # object at issuance, so a verifier can tell the label
        # itself was attested when the receipt was issued.
        # Receipts without this field predate the label and read
        # as "backfilled" (see public_material reading rule) --
        # their bound fields are still signature-valid, but no
        # issuance-time provenance was attested.
        "verdict_label": "native",
        "offer_terms": _offer_terms,
        "offer_sha256": _offer_hash,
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


def next_call_suggestion(receipt):
    """Unsigned next-call suggestion that rides BESIDE a signed
    receipt (Dec 23, 2026, Alex approved): in the
    X-Manteclaw-Next-Call response header on the paid call and as
    the "next_call" field of a /receipt retrieval. It is never
    part of the signed receipt object, so receipt verification is
    unchanged. The price quoted is the settled call's own
    amount/asset exactly as recorded in the receipt (smallest
    unit); a fresh 402 lists current terms before any new
    payment. No deadline, discount or scarcity claim."""
    if not isinstance(receipt, dict):
        return None
    return {
        "route": receipt.get("resource"),
        "price": {
            "amount": receipt.get("amount"),
            "asset": receipt.get("asset"),
            "network": receipt.get("network"),
            "note": (
                "Same amount/asset as this settled call, in "
                "the asset's smallest unit as recorded in "
                "the signed receipt; request the route "
                "without payment to see a fresh 402 with "
                "current terms before paying."),
        },
        "how": (
            "Optional: repeat the call with a new x402 "
            "payment (payments are single-use, so this "
            "settled payment cannot be replayed)."),
        "catalog": "/catalog",
        "signed": False,
    }


def _next_call_header(receipt):
    import re as _re
    route = _re.sub(r"[^A-Za-z0-9/._~%+\-]", "_",
                    str(receipt.get("resource") or ""))[:200]
    amount = _re.sub(r"[^A-Za-z0-9.]", "_",
                     str(receipt.get("amount") or ""))[:40]
    asset = _re.sub(r"[^A-Za-z0-9.]", "_",
                    str(receipt.get("asset") or ""))[:80]
    return (f"repeat {route} with a new x402 payment at the "
            f"same price as this call (amount {amount} asset "
            f"{asset}); catalog /catalog")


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
                 pay_to_default=None, asset_default=None):
    """Record a settled paid response in the used-settlement
    registry and attach its signed receipt. Recording no longer
    depends on the signing key: a settlement is recorded even
    when receipts cannot be signed. FAILS CLOSED once a
    settlement is evident (payment-response header on a 200):
    if the settlement cannot be recorded durably, the paid
    response is withheld with HTTP 503 instead of served
    unrecorded (which would reopen replay); a settlement hash
    or fingerprint already recorded is refused as a replay.
    Responses with no settlement evidence (free/sample/browse)
    pass through untouched."""
    settled = False
    try:
        pr = (response.headers.get("payment-response")
              or response.headers.get("x-payment-response"))
        if not pr:
            return response
        try:
            settle = json.loads(_b64_decode_flexible(pr))
        except Exception:
            settle = None
        if isinstance(settle, dict) and \
                not settle.get("success", True):
            return response  # settle failed: nothing to record
        settled = True
        if not isinstance(settle, dict):
            # Non-JSON settlement evidence (e.g. the AWS scheme's
            # bare payment id): still record the fingerprint so
            # the payment cannot be re-presented here.
            settle = {"transaction": "sha256:" + hashlib.sha256(
                str(pr).encode("utf-8")).hexdigest()}
        tx_hash = settle.get("transaction")
        fingerprints = fingerprints_from_headers(request.headers)
        if not fingerprints:
            # Settled but no payment header to fingerprint: cannot
            # record it, so do not serve it unrecorded.
            from starlette.responses import JSONResponse as _JR
            return _JR(replay_unavailable_body(), status_code=503)
        fingerprint = fingerprints[0]
        reg = _registry()
        if reg.tx_known(tx_hash) or reg.is_used(fingerprint):
            from starlette.responses import JSONResponse as _JR
            return _JR(replay_body(fingerprint), status_code=402)
        body = await _read_body(response)
        accepted = _accepted_terms(request.headers)
        if not settle.get("payer") and rail_for_network(
                settle.get("network") or accepted.get("network")
                or network_hint, rail_default) == "cardano":
            # receipts-1.3.6: capture the Cardano payer from the
            # payment header the buyer presented — the
            # facilitator's settle response carries none.
            # Fail-soft: no capture, no change (see
            # _cardano_payer_from_headers).
            _captured_payer = _cardano_payer_from_headers(
                request.headers)
            if _captured_payer:
                settle = dict(settle, payer=_captured_payer)
        receipt = None
        if signer_ready():
            req_body = getattr(request, "_body", None)
            if req_body is None:
                try:
                    req_body = await request.body()
                except Exception:
                    req_body = b""
            req_digest = request_digest(
                request.method, request.url.path,
                request.url.query or "", req_body)
            _ref_raw = None
            for _ref_name in ("x-manteclaw-reference", "x-reference"):
                try:
                    _ref_raw = request.headers.get(_ref_name)
                except Exception:
                    _ref_raw = None
                if _ref_raw:
                    break
            _ref_hash = None
            if _ref_raw and str(_ref_raw).strip():
                _ref_hash = "sha256:" + hashlib.sha256(
                    str(_ref_raw).strip()[:512].encode("utf-8")
                ).hexdigest()
            receipt = issue_receipt(
                rail_default=rail_default,
                network_hint=network_hint,
                resource=request.url.path, method=request.method,
                response_body=body, settle=settle,
                accepted=accepted, fingerprint=fingerprint,
                pay_to_default=pay_to_default,
                asset_default=asset_default,
                req_digest=req_digest,
                client_reference_sha256=_ref_hash)
        now_iso = datetime.fromtimestamp(
            time.time(), tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
        recorded = reg.record({
            "fingerprint": fingerprint,
            "aliases": fingerprints[1:],
            "settlement_hash": tx_hash,
            "call_id": (receipt["call_id"] if receipt
                        else str(uuid.uuid4())),
            "ts": receipt["issued_at"] if receipt else now_iso,
            "settlement_time": (receipt["issued_at"] if receipt
                                else now_iso),
            "payer": (receipt.get("payer") if receipt
                      else settle.get("payer")),
            "network": (receipt["network"] if receipt else
                        settle.get("network")
                        or network_hint),
            "resource": request.url.path,
            "receipt": header_value(receipt) if receipt else None,
        })
        if not recorded:
            from starlette.responses import JSONResponse as _JR
            return _JR(replay_body(fingerprint), status_code=402)
        if receipt is None:
            return response
        from starlette.responses import Response as _Resp
        headers = {k: v for k, v in response.headers.items()
                   if k.lower() not in ("content-length",)}
        headers[RECEIPT_HEADER] = header_value(receipt)
        headers["x-manteclaw-next-call"] = \
            _next_call_header(receipt)
        if receipt.get("client_reference_sha256"):
            headers["x-manteclaw-reference-sha256"] = \
                receipt["client_reference_sha256"]
        return _Resp(content=body, status_code=response.status_code,
                     headers=headers,
                     media_type=response.media_type)
    except ReplayStoreUnavailable:
        from starlette.responses import JSONResponse as _JR
        return _JR(replay_unavailable_body(), status_code=503)
    except Exception:
        if settled:
            # Unknown failure after settlement evidence: withhold
            # rather than serve a possibly-unrecorded paid call.
            from starlette.responses import JSONResponse as _JR
            return _JR(replay_unavailable_body(), status_code=503)
        return response


# ===== facilitator failure classification + transaction-proof =====
# Dec 21, 2026 (Alex-approved Idea, prepared for approval — not live
# until deployed): x402 spec section 9 gained
# invalid_exact_evm_facilitator_insufficient_balance (merged Dec
# 15-16, 2026, PRs #4605/#4708; unreleased in published SDKs as of
# Dec 21): "The facilitator's own native balance cannot cover the
# gas for the settlement transaction. The payment itself is valid.
# Clients SHOULD NOT re-sign the payment; retrying later or using
# another facilitator may succeed." Such a failure is a facilitator
# gas problem — never a buyer error. Rails classify it here, alert,
# and retry/fail over with the SAME payment; a valid payment is
# never sent back for re-signing.
#
# Transaction-proof (exact scheme, spec PR #4545, Dec 1, 2026;
# spec-only, no SDK implementation as of Dec 21): the client
# broadcasts its own transfer and presents the transaction hash.
# No Manteclaw rail advertises or accepts it yet, so rails answer
# explicitly (transaction_proof_unsupported_body) instead of
# failing silently. claim_transaction_proof() is the registry-
# backed once-only guard a future supported path must call before
# serving: consumption key network + ":" + transactionId, recorded
# exactly once, replay refused. No secrets in any log/alert/body.

FACILITATOR_GAS_ERROR_REASONS = frozenset({
    "invalid_exact_evm_facilitator_insufficient_balance",
    "facilitator_insufficient_balance",
})


def is_facilitator_gas_failure(result):
    """True when a settle result is a facilitator-gas failure: the
    payment is valid, the facilitator could not pay settlement gas,
    and nothing was broadcast. Defensive message match covers
    facilitators that still mislabel it as a transaction failure
    (the pre-Dec-15 behaviour the spec code replaced)."""
    try:
        if result is None or getattr(result, "success", False):
            return False
        reason = str(getattr(result, "error_reason", "") or "")
        if reason in FACILITATOR_GAS_ERROR_REASONS or \
                reason.endswith("facilitator_insufficient_balance"):
            return True
        message = str(getattr(result, "error_message", "") or "")
        return "insufficient funds for gas" in message.lower()
    except Exception:
        return False


def note_facilitator_gas(rail, facilitator_name, reason=None):
    """Alert on a facilitator-gas failure: stderr log line plus a
    digest-visible observability event at the shared registry.
    Carries no payment payload, payer, or secret."""
    code = reason or "invalid_exact_evm_facilitator_insufficient_balance"
    print(f"[facilitator-gas] ALERT rail={rail} "
          f"facilitator={facilitator_name} reason={code}: "
          f"facilitator cannot cover settlement gas; payment is "
          f"valid, retrying/failing over with the same payment "
          f"(no re-sign requested)", flush=True)
    _shared_note_event("facilitator_gas", reason=code)


_REJECTION_ID_RE = None


def _rejection_wording(wording):
    """Lokimuse rule (Dec 28, 2026): stage wording is persisted
    verbatim ONLY where it carries no identifier; where redaction
    would edit the wording, persist "redacted" and stage is
    not stated. Over-cap wording is redacted, never truncated
    (truncation breaks verbatim). Returns (wording, stage_ok)."""
    global _REJECTION_ID_RE
    if _REJECTION_ID_RE is None:
        import re as _re
        _REJECTION_ID_RE = _re.compile(
            r"0x[0-9a-fA-F]{16,}|[0-9a-fA-F]{32,}"
            r"|[1-9A-HJ-NP-Za-km-z]{32,}"
            r"|r[1-9A-HJ-NP-Za-km-z]{24,}"
            r"|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
            r"-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
            r"|[^\s@]+@[^\s@]+\.[^\s@]+|https?://|www\."
            r"|[\x00-\x1f\x7f]")
    if not wording or not isinstance(wording, str):
        return None, True
    if len(wording) > 200 or _REJECTION_ID_RE.search(wording):
        return "redacted", False
    return wording, True


def note_payment_rejection(stage, rail, facilitator,
                           reason_code=None, wording=None):
    """Persist a verify/settle rejection (Dec 28, 2026). No payer,
    fingerprint, payload or secret. Reason code persisted only if
    it is a plain code; wording per _rejection_wording. When
    wording is redacted the stage is withheld too
    (stage_not_stated), per the literal rule. Fire-and-forget."""
    import re as _re
    code = reason_code if (isinstance(reason_code, str)
                           and _re.fullmatch(
                               r"[a-z0-9_.\-]{1,64}", reason_code)
                           ) else "redacted"
    text, stage_ok = _rejection_wording(wording)
    _shared_note_event(
        "payment_rejected", reason=code, fingerprint=None,
        stage=stage if stage_ok else "stage_not_stated",
        facilitator=(facilitator if isinstance(facilitator, str)
                     and _re.fullmatch(r"[a-z0-9_.\-]{1,32}",
                                       facilitator) else None),
        wording=text)



def facilitator_gas_body():
    """Explicit client answer when every facilitator is gas-short:
    the payment is valid and must not be re-signed."""
    return {
        "x402Version": 2,
        "error": "invalid_exact_evm_facilitator_insufficient_balance",
        "message": (
            "The facilitator's own balance cannot cover the gas "
            "for the settlement transaction. Your payment itself "
            "is valid and nothing was charged. Do NOT re-sign or "
            "create a new payment; retry the same payment later "
            "or through another facilitator."),
    }


def transaction_proof_from_headers(headers):
    """Detect a transaction-proof payment presentation. Returns a
    small dict {network, transaction_id} or None. Detection only —
    no rail accepts the method yet."""
    try:
        for name in ("payment-signature", "x-payment"):
            value = None
            try:
                value = headers.get(name)
            except Exception:
                pass
            if not value:
                continue
            try:
                payload = json.loads(base64.b64decode(value))
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            accepted = payload.get("accepted") or {}
            extra = accepted.get("extra") or {}
            method = (extra.get("assetTransferMethod")
                      or payload.get("assetTransferMethod")
                      or (payload.get("payload") or {}).get(
                          "assetTransferMethod"))
            if method == "transaction-proof":
                inner = payload.get("payload") or {}
                return {
                    "network": accepted.get("network"),
                    "transaction_id": (
                        inner.get("transactionId")
                        or inner.get("transaction")
                        or payload.get("transactionId")),
                }
    except Exception:
        return None
    return None


def transaction_proof_unsupported_body(rail):
    """Explicit answer for a transaction-proof presentation on a
    rail that does not support it. Nothing is charged and no
    on-chain transfer should be made for this resource."""
    return {
        "x402Version": 2,
        "error": "transaction_proof_unsupported",
        "message": (
            f"This rail ({rail}) does not accept the "
            "transaction-proof asset transfer method. Do not "
            "broadcast a transfer for this resource; pay with "
            "the authorization method in the payment "
            "requirements instead. Nothing was charged."),
    }


def claim_transaction_proof(network, transaction_id, rail=None,
                            resource=None):
    """Registry-backed once-only claim for a transaction-proof
    settlement (consumption key network + ':' + transactionId).
    Returns (claimed, fingerprint): claimed=True exactly once per
    payment, False on any replay (including a hash already
    recorded via the authorization path). A supported
    transaction-proof path must claim BEFORE serving and refuse
    when claimed is False; the signed receipt then issues through
    the normal attach() path, whose tx_known guard keeps issuance
    to once. Raises ReplayStoreUnavailable when the store cannot
    prove the claim unused (fail closed). The consumption key
    canonicalizes network/transaction-id encoding (whitespace,
    hex case) so re-encoding the same proof cannot re-claim."""
    if not network or not transaction_id:
        return (False, None)
    net = unicodedata.normalize(
        "NFC", str(network)).strip().lower()
    tx = unicodedata.normalize(
        "NFC", str(transaction_id)).strip()
    if _HEX_VALUE_RE.match(tx):
        tx = "0x" + tx[2:].lower()
    elif len(tx) >= 32 and len(tx) % 2 == 0 and \
            _HEX_BARE_RE.match(tx):
        tx = tx.lower()
    fingerprint = "sha256:" + hashlib.sha256(
        f"transaction-proof/v2:{net}:{tx}".encode()).hexdigest()
    legacy = hashlib.sha256(
        f"transaction-proof:{network}:{transaction_id}"
        .encode()).hexdigest()
    reg = _registry()
    if reg.is_used(fingerprint) or reg.is_used(legacy) or \
            reg.tx_known(transaction_id) or reg.tx_known(tx):
        return (False, fingerprint)
    if is_any_used([fingerprint, legacy]):
        return (False, fingerprint)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    claimed = reg.record({
        "fingerprint": fingerprint,
        "aliases": [legacy],
        "settlement_hash": transaction_id,
        "call_id": None,
        "ts": now,
        "settlement_time": now,
        "payer": None,
        "network": network,
        "resource": resource,
        "method": "transaction-proof",
        "rail": rail,
    })
    return (bool(claimed), fingerprint)
