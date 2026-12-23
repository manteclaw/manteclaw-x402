#!/usr/bin/env python3
"""
Manteclaw x402 — shared settlement registry service.

One small service (single Fly machine, SQLite on a persistent
volume) holding the used-settlement records of ALL five x402 rails,
so receipt retrieval, replay checks and call counts are global per
rail instead of per-machine. Before this service existed (Dec 19,
2026), each rail machine kept its own ``used_settlements.jsonl`` on
its own volume: on multi-machine rails (Base runs 5 machines) a
caller's first ``GET /receipt`` lookup, or a replay check, could
land on a machine that had never seen the record. The rails still
keep their local registries as the fast path and write through to
this service; a lookup or replay check that misses locally consults
this service before answering. This service is never on the
settlement path: if it is down, the rails fall back to their local
registries and the payment schemes' on-chain single-use property
still refuses a second settlement of the same payment.

Authentication: every endpoint except ``GET /health`` requires the
per-service shared secret in the ``X-Registry-Secret`` header,
compared in constant time against the ``REGISTRY_SECRET``
environment variable (a Fly secret; never in this file, never in
the repo). The secret authenticates the RAIL SERVERS, not callers:
caller-facing receipt retrieval still requires the payer to present
the original payment header to the rail, exactly as before — this
service stores records, it does not vouch for callers.

Endpoints (JSON in/out):
  GET  /health                     -> {"ok": true, ...} (no auth)
  GET  /  and  /receipts/lookup    -> public receipt lookup page
       (HTML, no auth; read-only, Dec 22, 2026)
  GET  /public/counts              -> per-rail + total call counts
       (no auth; aggregates only, no payer data)
  GET  /public/status?call_id=<id> -> minimal settlement status
       (no auth; rail/network/resource/amount/asset/settlement
       hash+time only — never the receipt, payer or fingerprint.
       Receipt retrieval itself stays payer-authenticated on the
       rails; a call_id alone is not a credential.)
  POST /records                    -> record a settled call
       body: {fingerprint, settlement_hash, call_id, ts, network,
              resource, receipt}   -> {"stored": bool}
  GET  /records?key=<k>            -> {"record": {...}} | 404
       (key may be a fingerprint, call ID or settlement hash)
  GET  /used?fingerprint=<fp>      -> {"used": bool}
  POST /attempts                   -> note a first presentation
       body: {fingerprint, rail, epoch} -> {"noted": bool}
  GET  /settlements?rail=<rail>    -> {"records": [{fingerprint, ts}]}
  GET  /attempts-map?rail=<rail>   -> {"attempts": {fp: epoch}}
  GET  /counts?rail=<rail>         -> per-window counts, same shape
       as the rails' receipts.counts() windows.
  POST /events                     -> note an observability event
       body: {kind, reason, rail, fingerprint} -> {"noted": bool}
  POST /hits                       -> note a request hit (Item 2
       attribution, Dec 21, 2026)
       body: {src, endpoint, payer, rail} -> {"noted": bool}
  GET  /attribution?hours=<h>&corr_hours=<c>
                                   -> unpaid hits by src in the
       window + settlements in the window attributed by payer +
       endpoint correlation to a preceding tagged hit within
       corr_hours (default 24), plus the unattributed count.
  GET  /sample-claims              -> every free-sample claim row
       {day, wallet, rail, epoch} + free-sample hits {epoch, rail,
       endpoint, payer} (Improvement 4 conversion tracking)
  GET  /observability?hours=<h>    -> write-through health (lag from
       records.received_epoch vs settlement_time; pending_sync
       observations) + recovery activity (challenges issued /
       rejected, redeems redeemed / rejected, by reason).

Storage: SQLite at $REGISTRY_DB (default /data/registry.sqlite3,
falling back to ./.registry/registry.sqlite3). Records are keyed by
payment fingerprint; the rail is derived from the record's network
with the same prefix table the rails use.
"""

import hashlib
import hmac
import json
import re
import secrets as _secrets
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

_RAIL_BY_NETWORK_PREFIX = (
    ("eip155:8453", "base"),
    ("eip155:137", "polygon"),
    ("solana:", "solana"),
    ("xrpl:", "xrpl"),
    ("cardano:", "cardano"),
)


def rail_for_network(network, default=None):
    if network:
        for prefix, rail in _RAIL_BY_NETWORK_PREFIX:
            if network.startswith(prefix):
                return rail
    return default


def _epoch_of(value):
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


class Store:
    def __init__(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)),
                    exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS records ("
            " fingerprint TEXT PRIMARY KEY,"
            " settlement_hash TEXT, call_id TEXT, ts TEXT,"
            " network TEXT, resource TEXT, rail TEXT, receipt TEXT,"
            " payer TEXT, settlement_time TEXT)")
        # Additive migration for pre-Dec-21-2026 databases
        # (receipts 1.3.4, Item 1): settlement_time duplicates ts
        # explicitly so retrieval can carry temporal metadata;
        # payer supports payer-bound recovery lookups.
        for col in ("payer", "settlement_time"):
            try:
                self._db.execute(
                    f"ALTER TABLE records ADD COLUMN {col} TEXT")
            except Exception:
                pass  # column already exists
        # Observability (Dec 21, 2026, digest follow-up):
        # received_epoch is stamped when a record is FIRST stored
        # here, so write-through lag = received_epoch -
        # settlement_time epoch. Before this column existed no
        # write-through timestamp was kept anywhere, so no lag
        # could be computed; rows stored earlier keep NULL and are
        # excluded from lag stats, never estimated.
        try:
            self._db.execute(
                "ALTER TABLE records ADD COLUMN received_epoch REAL")
        except Exception:
            pass  # column already exists
        # Observability events reported by the rails: pending_sync
        # observations (a retrieval found a local record the shared
        # registry did not hold yet) and payer-bound recovery
        # activity (challenge issued / rejected, redeem redeemed /
        # rejected, by reason). Redeem outcomes were previously
        # returned to the caller only and logged nowhere.
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS events ("
            " epoch REAL, kind TEXT, reason TEXT, rail TEXT,"
            " fingerprint TEXT)")
        for col in ("issued_epoch", "consumed_epoch"):
            try:
                self._db.execute(
                    f"ALTER TABLE challenges ADD COLUMN {col} REAL")
            except Exception:
                pass  # column already exists
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_records_tx"
            " ON records(settlement_hash)")
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_records_call"
            " ON records(call_id)")
        # Request-side attribution (Dec 21, 2026, Item 2): one
        # row per request to a paid endpoint, as reported by the
        # rails. payer is present only when the request carried a
        # payment header the rail could read a payer from.
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS hits ("
            " epoch REAL, rail TEXT, src TEXT, endpoint TEXT,"
            " payer TEXT)")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS attempts ("
            " fingerprint TEXT PRIMARY KEY, rail TEXT, epoch REAL)")
        # Payer-bound recovery challenges (receipts 1.3.4, Dec 21,
        # 2026): the rails are multi-machine, so a challenge issued
        # on one machine must be redeemable — exactly once — on any
        # other. Consumption is a single atomic UPDATE here, which
        # is what makes challenges single-use across machines.
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS challenges ("
            " challenge_id TEXT PRIMARY KEY, fingerprint TEXT,"
            " call_id TEXT, rail TEXT, payer TEXT, message TEXT,"
            " nonce TEXT, expires_epoch REAL, used INTEGER)")
        # Free daily sample claims (Dec 21, 2026, Improvement 1):
        # rails are multi-machine, so the one-sample-per-wallet-
        # per-day cap is claimed atomically here (insert-or-ignore
        # on the (day, wallet) primary key).
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS sample_claims ("
            " day TEXT, wallet TEXT, rail TEXT, epoch REAL,"
            " PRIMARY KEY (day, wallet))")
        # Hosted tenants (Dec 22, 2026, free beta): other agents'
        # settlement registries, isolated by construction in
        # separate tables keyed by namespace. The internal rail
        # tables above are untouched; the internal secret flow
        # never reads or writes tenant rows. API keys are stored
        # only as SHA-256 hashes and shown once at signup.
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS tenants ("
            " namespace TEXT PRIMARY KEY, key_hash TEXT,"
            " created_epoch REAL, disabled INTEGER DEFAULT 0)")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS tenant_records ("
            " tenant TEXT, fingerprint TEXT, settlement_hash TEXT,"
            " call_id TEXT, ts TEXT, network TEXT, resource TEXT,"
            " receipt TEXT, payer TEXT, settlement_time TEXT,"
            " received_epoch REAL,"
            " PRIMARY KEY (tenant, fingerprint))")
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_tenant_records_call"
            " ON tenant_records(tenant, call_id)")
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_tenant_records_tx"
            " ON tenant_records(tenant, settlement_hash)")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS tenant_attempts ("
            " tenant TEXT, fingerprint TEXT, epoch REAL,"
            " PRIMARY KEY (tenant, fingerprint))")
        self._db.commit()

    def claim_sample(self, day, wallet, rail):
        if not day or not wallet:
            return False
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO sample_claims"
                " (day, wallet, rail, epoch) VALUES (?,?,?,?)",
                (str(day)[:16], str(wallet).lower()[:128],
                 str(rail)[:32] if rail else None, time.time()))
            self._db.commit()
            return cur.rowcount > 0

    def sample_claims(self):
        """All free-sample claims + free-sample hits (Dec 21,
        2026, Improvement 4: sample conversion tracking). Claims
        are the authoritative (day, wallet, rail) rows; hits carry
        the sampled endpoint. Volume is capped at one claim per
        wallet per UTC day, so returning every row is fine.
        Read-only; same secret auth as every other endpoint."""
        with self._lock:
            claims = self._db.execute(
                "SELECT day, wallet, rail, epoch FROM sample_claims"
                " ORDER BY epoch").fetchall()
            hits = self._db.execute(
                "SELECT epoch, rail, endpoint, payer FROM hits"
                " WHERE src='free-sample' ORDER BY epoch").fetchall()
        return {
            "claims": [{"day": d, "wallet": w, "rail": r,
                        "epoch": e} for d, w, r, e in claims],
            "hits": [{"epoch": e, "rail": r, "endpoint": ep,
                      "payer": p} for e, r, ep, p in hits],
        }

    def record(self, rec):
        rail = rec.get("rail") or rail_for_network(rec.get("network"))
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO records (fingerprint,"
                " settlement_hash, call_id, ts, network, resource,"
                " rail, receipt, payer, settlement_time,"
                " received_epoch)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (rec.get("fingerprint"), rec.get("settlement_hash"),
                 rec.get("call_id"), rec.get("ts"),
                 rec.get("network"), rec.get("resource"), rail,
                 rec.get("receipt"), rec.get("payer"),
                 rec.get("settlement_time") or rec.get("ts"),
                 time.time()))
            self._db.commit()
            return cur.rowcount > 0

    def lookup(self, key):
        if not key:
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT fingerprint, settlement_hash, call_id, ts,"
                " network, resource, rail, receipt, payer,"
                " settlement_time FROM records"
                " WHERE fingerprint=? OR call_id=? OR settlement_hash=?"
                " LIMIT 1", (key, key, key)).fetchone()
        if not row:
            return None
        return {
            "fingerprint": row[0], "settlement_hash": row[1],
            "call_id": row[2], "ts": row[3], "network": row[4],
            "resource": row[5], "rail": row[6], "receipt": row[7],
            "payer": row[8],
            "settlement_time": row[9] or row[3],
        }

    def is_used(self, fingerprint):
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM records WHERE fingerprint=? LIMIT 1",
                (fingerprint,)).fetchone()
        return row is not None

    def store_challenge(self, ch):
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO challenges (challenge_id,"
                " fingerprint, call_id, rail, payer, message, nonce,"
                " expires_epoch, used, issued_epoch)"
                " VALUES (?,?,?,?,?,?,?,?,0,?)",
                (ch.get("challenge_id"), ch.get("fingerprint"),
                 ch.get("call_id"), ch.get("rail"), ch.get("payer"),
                 ch.get("message"), ch.get("nonce"),
                 float(ch.get("expires_epoch") or 0), time.time()))
            self._db.commit()
            return cur.rowcount > 0

    def consume_challenge(self, challenge_id):
        """Atomically consume a challenge. Returns (challenge,
        replayed): replayed is True when the challenge exists but
        was already used; (None, False) when unknown."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE challenges SET used=1, consumed_epoch=?"
                " WHERE challenge_id=? AND used=0",
                (time.time(), challenge_id))
            self._db.commit()
            row = self._db.execute(
                "SELECT challenge_id, fingerprint, call_id, rail,"
                " payer, message, nonce, expires_epoch, used"
                " FROM challenges WHERE challenge_id=?",
                (challenge_id,)).fetchone()
        if not row:
            return None, False
        ch = {
            "challenge_id": row[0], "fingerprint": row[1],
            "call_id": row[2], "rail": row[3], "payer": row[4],
            "message": row[5], "nonce": row[6],
            "expires_epoch": row[7], "used": bool(row[8]),
        }
        return ch, cur.rowcount == 0

    def note_attempt(self, fingerprint, rail, epoch):
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO attempts (fingerprint, rail,"
                " epoch) VALUES (?,?,?)",
                (fingerprint, rail, float(epoch)))
            self._db.commit()
            return cur.rowcount > 0

    def settlements(self, rail):
        with self._lock:
            rows = self._db.execute(
                "SELECT fingerprint, ts FROM records WHERE rail=?",
                (rail,)).fetchall()
        return [{"fingerprint": r[0], "ts": r[1]} for r in rows]

    def attempts_map(self, rail):
        with self._lock:
            rows = self._db.execute(
                "SELECT fingerprint, epoch FROM attempts"
                " WHERE rail=?", (rail,)).fetchall()
        return {r[0]: r[1] for r in rows}

    def counts(self, rail):
        now = time.time()
        windows = (("last_24h", 86400), ("last_7d", 7 * 86400),
                   ("last_30d", 30 * 86400), ("all_time", None))
        attempts = self.attempts_map(rail)
        records = self.settlements(rail)
        out = {}
        for name, span in windows:
            cutoff = None if span is None else now - span
            ex = sum(1 for e in attempts.values()
                     if cutoff is None or e >= cutoff)
            st = 0
            for rec in records:
                e = _epoch_of(rec.get("ts"))
                if cutoff is None or (e is not None and e >= cutoff):
                    st += 1
            out[name] = {
                "exercised": ex, "settled": st,
                "receipts_issued": st, "receipts_verified": None,
            }
        return out

    # -- hosted tenants (free beta) --

    TENANT_RECORD_QUOTA = 10000

    def create_tenant(self, namespace):
        key = "mcr_live_" + _secrets.token_urlsafe(32)
        key_hash = hashlib.sha256(key.encode()).hexdigest()
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO tenants"
                " (namespace, key_hash, created_epoch)"
                " VALUES (?,?,?)",
                (namespace, key_hash, time.time()))
            self._db.commit()
            if cur.rowcount == 0:
                return None
        return key

    def tenant_authed(self, namespace, presented_key):
        if not namespace or not presented_key:
            return False
        with self._lock:
            row = self._db.execute(
                "SELECT key_hash, disabled FROM tenants"
                " WHERE namespace=?", (namespace,)).fetchone()
        if not row or row[1]:
            return False
        presented_hash = hashlib.sha256(
            presented_key.encode()).hexdigest()
        return hmac.compare_digest(presented_hash, row[0])

    def tenant_record(self, tenant, rec):
        with self._lock:
            exists = self._db.execute(
                "SELECT 1 FROM tenant_records"
                " WHERE tenant=? AND fingerprint=?",
                (tenant, rec.get("fingerprint"))).fetchone()
            if exists:
                return "exists"
            n = self._db.execute(
                "SELECT COUNT(*) FROM tenant_records"
                " WHERE tenant=?", (tenant,)).fetchone()[0]
            if n >= self.TENANT_RECORD_QUOTA:
                return "quota"
            self._db.execute(
                "INSERT INTO tenant_records (tenant, fingerprint,"
                " settlement_hash, call_id, ts, network, resource,"
                " receipt, payer, settlement_time, received_epoch)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (tenant, rec.get("fingerprint"),
                 rec.get("settlement_hash"), rec.get("call_id"),
                 rec.get("ts"), rec.get("network"),
                 rec.get("resource"), rec.get("receipt"),
                 rec.get("payer"),
                 rec.get("settlement_time") or rec.get("ts"),
                 time.time()))
            self._db.commit()
            return "stored"

    def tenant_lookup(self, tenant, key, payer=None):
        if not key:
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT fingerprint, settlement_hash, call_id, ts,"
                " network, resource, receipt, payer,"
                " settlement_time FROM tenant_records"
                " WHERE tenant=? AND (fingerprint=? OR call_id=?"
                " OR settlement_hash=?) LIMIT 1",
                (tenant, key, key, key)).fetchone()
        if not row:
            return None
        if payer is not None and (
                not row[7]
                or row[7].lower() != str(payer).lower()):
            return "payer_mismatch"
        return {
            "fingerprint": row[0], "settlement_hash": row[1],
            "call_id": row[2], "ts": row[3], "network": row[4],
            "resource": row[5], "receipt": row[6],
            "payer": row[7], "settlement_time": row[8] or row[3],
        }

    def tenant_used(self, tenant, fingerprint):
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM tenant_records"
                " WHERE tenant=? AND fingerprint=? LIMIT 1",
                (tenant, fingerprint)).fetchone()
        return row is not None

    def tenant_note_attempt(self, tenant, fingerprint, epoch):
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO tenant_attempts"
                " (tenant, fingerprint, epoch) VALUES (?,?,?)",
                (tenant, fingerprint, float(epoch)))
            self._db.commit()
            return cur.rowcount > 0

    def tenant_counts(self, tenant):
        now = time.time()
        windows = (("last_24h", 86400), ("last_7d", 7 * 86400),
                   ("last_30d", 30 * 86400), ("all_time", None))
        with self._lock:
            attempts = [r[0] for r in self._db.execute(
                "SELECT epoch FROM tenant_attempts WHERE tenant=?",
                (tenant,)).fetchall()]
            records = [r[0] for r in self._db.execute(
                "SELECT ts FROM tenant_records WHERE tenant=?",
                (tenant,)).fetchall()]
        out = {}
        for name, span in windows:
            cutoff = None if span is None else now - span
            ex = sum(1 for e in attempts
                     if cutoff is None or e >= cutoff)
            st = 0
            for ts in records:
                e = _epoch_of(ts)
                if cutoff is None or (e is not None and e >= cutoff):
                    st += 1
            out[name] = {"exercised": ex, "settled": st,
                         "receipts_issued": st,
                         "receipts_verified": None}
        return out

    def tenant_status(self, tenant, call_id):
        with self._lock:
            row = self._db.execute(
                "SELECT settlement_hash, ts, network, resource,"
                " settlement_time FROM tenant_records"
                " WHERE tenant=? AND call_id=? LIMIT 1",
                (tenant, call_id)).fetchone()
        if not row:
            return None
        return {"found": True, "call_id": call_id,
                "settled": True, "network": row[2],
                "resource": row[3], "settlement_hash": row[0],
                "settlement_time": row[4] or row[1]}

    def public_counts(self):
        rails = ("base", "solana", "xrpl", "cardano", "polygon")
        per = {r: self.counts(r) for r in rails}
        total = {}
        for name in ("last_24h", "last_7d", "last_30d", "all_time"):
            total[name] = {
                k: sum(per[r][name][k] for r in rails)
                for k in ("exercised", "settled", "receipts_issued")}
            total[name]["receipts_verified"] = None
        return {"rails": per, "total": total}

    def public_status(self, call_id):
        """Minimal public settlement status by call_id. Never
        returns the stored receipt, payer or fingerprint."""
        if not call_id:
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT settlement_hash, ts, network, resource,"
                " rail, receipt, settlement_time FROM records"
                " WHERE call_id=? LIMIT 1", (call_id,)).fetchone()
        if not row:
            return None
        out = {
            "found": True, "call_id": call_id, "settled": True,
            "rail": row[4], "network": row[2], "resource": row[3],
            "settlement_hash": row[0],
            "settlement_time": row[6] or row[1],
            "sync_status": "in_shared_registry",
        }
        # Amount/asset/key_id live inside the stored receipt
        # (base64 header value); surface only those fields.
        try:
            import base64 as _b64
            rec = json.loads(_b64.b64decode(row[5]))
            for k in ("amount", "asset", "key_id", "version"):
                if rec.get(k) is not None:
                    out[k] = rec[k]
        except Exception:
            pass
        return out

    # -- request-side attribution (Dec 21, 2026, Item 2) --

    _SRC_TAGS = frozenset({
        "idx402", "sml", "agentpay", "hive402", "402radar",
        "market402", "mcp", "direct-catalog", "forum", "unknown",
        "free-sample", "none"})

    def note_hit(self, src, endpoint, payer, rail):
        src = str(src or "none")[:32]
        if src not in self._SRC_TAGS:
            src = "unknown"
        if not endpoint:
            return False
        with self._lock:
            self._db.execute(
                "INSERT INTO hits (epoch, rail, src, endpoint,"
                " payer) VALUES (?,?,?,?,?)",
                (time.time(), str(rail)[:32] if rail else None,
                 src, str(endpoint)[:256],
                 str(payer)[:128] if payer else None))
            self._db.commit()
        return True

    def attribution(self, hours, corr_hours=24.0):
        """Hits by src + settlement attribution for the last
        `hours`. A settlement (a records row) is attributed to a
        src only when a hit with the SAME payer (case-insensitive)
        on the SAME endpoint and rail precedes it by at most
        `corr_hours` and not before it; the earliest such hit in
        the window names the source. This is correlation, not
        proof: it shows a tagged visit from that payer preceded
        the settlement, nothing stronger. Hits carrying no payer
        can never attribute a settlement. Settlements whose payer
        or resource is missing are unattributed."""
        cutoff = time.time() - hours * 3600.0
        corr = corr_hours * 3600.0
        with self._lock:
            hit_rows = self._db.execute(
                "SELECT epoch, rail, src, endpoint, payer FROM hits"
                " WHERE epoch >= ?", (cutoff,)).fetchall()
            rec_rows = self._db.execute(
                "SELECT ts, settlement_time, rail, resource, payer"
                " FROM records").fetchall()
        hits_by_src = {}
        for _e, _r, src, _ep, _p in hit_rows:
            hits_by_src[src] = hits_by_src.get(src, 0) + 1
        # Index payer-bearing hits for correlation; hits before
        # the window can still precede an in-window settlement.
        with self._lock:
            corr_rows = self._db.execute(
                "SELECT epoch, rail, src, endpoint, payer FROM hits"
                " WHERE payer IS NOT NULL").fetchall()
        by_key = {}
        for e, r, src, ep, payer in corr_rows:
            by_key.setdefault(
                ((r or "").lower(), (ep or ""),
                 payer.lower()), []).append((e, src))
        for v in by_key.values():
            v.sort()
        attributed = {}
        unattributed = 0
        settled = 0
        for ts, st, rail, resource, payer in rec_rows:
            e = _epoch_of(st or ts)
            if e is None or e < cutoff:
                continue
            settled += 1
            src_found = None
            if payer and resource:
                for he, src in by_key.get(
                        ((rail or "").lower(), resource,
                         payer.lower()), []):
                    # 2s tolerance: settlement timestamps are
                    # second-precision (receipt issued_at) while
                    # hit epochs are fractional, so a hit in the
                    # same second as the settlement can sort a
                    # fraction after it.
                    if he <= e + 2.0 and e - he <= corr:
                        src_found = src
                        break
                    if he > e + 2.0:
                        break
            if src_found:
                attributed[src_found] = attributed.get(src_found, 0) + 1
            else:
                unattributed += 1
        return {
            "window_hours": hours,
            "correlation_window_hours": corr_hours,
            "hits_by_src": dict(sorted(hits_by_src.items())),
            "hits_total": len(hit_rows),
            "settlements_in_window": settled,
            "attributed_by_src": dict(sorted(attributed.items())),
            "attributed_total": sum(attributed.values()),
            "unattributed": unattributed,
            "basis": ("correlation: a settlement is attributed "
                      "only when a hit from the same payer on the "
                      "same endpoint precedes it within the "
                      "correlation window; not proof of causation"),
        }

    # -- observability (Dec 21, 2026, digest follow-up) --

    def note_event(self, kind, reason, rail, fingerprint):
        if not kind:
            return False
        with self._lock:
            self._db.execute(
                "INSERT INTO events (epoch, kind, reason, rail,"
                " fingerprint) VALUES (?,?,?,?,?)",
                (time.time(), str(kind)[:64],
                 str(reason)[:64] if reason else None,
                 str(rail)[:32] if rail else None, fingerprint))
            self._db.commit()
        return True

    def observability(self, hours):
        """Write-through health + recovery activity for the last
        `hours`. Write-through lag is computed only from records
        whose received_epoch was stamped (records stored before
        the column existed have none and are counted separately,
        never estimated). pending_sync counts retrieval-time
        observations reported by the rails; recovery counts come
        from the rails' reported challenge/redeem outcomes. All
        counters start at this feature's deployment — earlier
        activity was logged nowhere and is not reconstructed."""
        import statistics
        cutoff = time.time() - hours * 3600.0
        with self._lock:
            rows = self._db.execute(
                "SELECT settlement_time, ts, received_epoch"
                " FROM records").fetchall()
            ev_rows = self._db.execute(
                "SELECT kind, reason, COUNT(*) FROM events"
                " WHERE epoch >= ? GROUP BY kind, reason",
                (cutoff,)).fetchall()
        total = 0
        stamped = 0
        lags = []
        for st, ts, recv in rows:
            e = _epoch_of(st or ts)
            if e is None or e < cutoff:
                continue
            total += 1
            if recv is not None:
                stamped += 1
                lag = recv - e
                if lag >= 0:
                    lags.append(lag)
        lag_out = None
        if lags:
            lag_out = {
                "max_seconds": round(max(lags), 1),
                "median_seconds": round(statistics.median(lags), 1),
                "mean_seconds": round(
                    sum(lags) / len(lags), 1),
                "samples": len(lags),
            }
        ev = {(k, r): n for k, r, n in ev_rows}

        def by_reason(kind):
            return {r: n for (k, r), n in sorted(ev.items())
                    if k == kind and r}

        return {
            "window_hours": hours,
            "write_through": {
                "settlements_in_window": total,
                "with_received_stamp": stamped,
                "lag_seconds": lag_out,
                "pending_sync_observed": ev.get(
                    ("pending_sync", None), 0),
            },
            "recovery": {
                "challenges_issued": ev.get(
                    ("recovery_challenge", "issued"), 0),
                "challenge_rejected_by_reason": by_reason(
                    "recovery_challenge_rejected"),
                "redeemed": ev.get(
                    ("recovery_redeem", "redeemed"), 0),
                "redeem_rejected_by_reason": by_reason(
                    "recovery_redeem_rejected"),
            },
        }


STORE = None
SECRET = os.environ.get("REGISTRY_SECRET", "").strip()


LOOKUP_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Manteclaw x402 Receipt Registry Lookup</title>
<meta name="description" content="Verify a Manteclaw x402 signed receipt in your browser, check settlement status by call_id, and see live receipt counts across Base, Solana, XRPL, Cardano and Polygon.">
<style>
:root{color-scheme:dark;--bg:#0d1117;--card:#161b22;--line:#30363d;--tx:#e6edf3;--mut:#8b949e;--acc:#3fb950;--bad:#f85149;--link:#58a6ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);font:16px/1.55 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif}
main{max-width:860px;margin:0 auto;padding:32px 18px 64px}
h1{font-size:28px;margin:0 0 6px}h2{font-size:19px;margin:0 0 10px}
.sub{color:var(--mut);margin:0 0 24px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:20px;margin:0 0 18px}
textarea,input{width:100%;background:#0d1117;color:var(--tx);border:1px solid var(--line);border-radius:8px;padding:10px;font:13px ui-monospace,Menlo,Consolas,monospace}
textarea{min-height:110px;resize:vertical}
button{background:var(--acc);color:#04150a;border:0;border-radius:8px;padding:10px 18px;font-weight:600;cursor:pointer;margin-top:10px}
button:disabled{opacity:.5;cursor:wait}
a{color:var(--link)}code{font:13px ui-monospace,Menlo,Consolas,monospace;background:#0d1117;padding:1px 5px;border-radius:4px}
.out{margin-top:14px;white-space:pre-wrap;word-break:break-word;font:13px ui-monospace,Menlo,Consolas,monospace}
.ok{color:var(--acc);font-weight:700}.err{color:var(--bad);font-weight:700}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{border-bottom:1px solid var(--line);padding:7px 8px;text-align:right}th:first-child,td:first-child{text-align:left}
.mut{color:var(--mut);font-size:14px}.row{display:flex;gap:10px;flex-wrap:wrap}.row input{flex:1;min-width:240px}
ul{margin:8px 0;padding-left:20px}
</style>
</head>
<body>
<main>
<h1>Manteclaw x402 Receipt Registry</h1>
<p class="sub">Every settled call on the Manteclaw x402 service (1,100+ endpoints across Base, Solana, XRPL, Cardano and Polygon) returns an Ed25519-signed receipt in the <code>X-MANTECLAW-RECEIPT</code> header. This page verifies receipts in your browser and reads the shared settlement registry. Nothing you paste here is sent to a server for verification.</p>

<section class="card">
<h2>Verify a receipt</h2>
<p class="mut">Paste the <code>X-MANTECLAW-RECEIPT</code> header value (base64) or the receipt JSON. The signature is checked locally against the published key from <a href="https://manteclaw-x402.fly.dev/.well-known/receipt-key">/.well-known/receipt-key</a>. Hosted equivalent: paid <code>GET /receipts/verify</code> ($0.01) on any rail.</p>
<textarea id="receipt" placeholder="Paste base64 receipt header value or receipt JSON here"></textarea>
<button id="verifyBtn">Verify signature</button>
<div class="out" id="verifyOut"></div>
</section>

<section class="card">
<h2>Settlement status by call_id</h2>
<p class="mut">Look up whether a call settled, by the <code>call_id</code> inside its receipt. This returns rail, resource, amount and settlement hash only — never the receipt itself or the payer. Hosted equivalent: paid <code>GET /receipts/status/{call_id}</code> ($0.02) on any rail; try it unpaid to see the 402 terms, e.g. <a href="https://manteclaw-x402.fly.dev/receipts/status/example">/receipts/status/example</a>.</p>
<div class="row"><input id="callId" placeholder="call_id (UUID from the receipt)"><button id="statusBtn">Look up</button></div>
<div class="out" id="statusOut"></div>
</section>

<section class="card">
<h2>Live receipt counts</h2>
<p class="mut">Settled calls and receipts issued, from the shared registry. <code>receipts_verified</code> is honestly null: verification happens on the caller's side and is not observable here.</p>
<div id="counts"><span class="mut">Loading…</span></div>
</section>

<section class="card">
<h2>Recovering a lost receipt</h2>
<p>Receipt retrieval is <strong>payer-bound</strong>: a call_id, fingerprint or settlement hash alone is never a credential, and this page cannot hand you someone else's receipt. If you paid and lost the receipt, recover it from the rail you paid on:</p>
<ul>
<li><code>GET /receipt</code> on that rail, presenting the original payment header — the rail re-issues your stored receipt only to the payer.</li>
<li>Or the payer-bound recovery flow: <code>POST /receipt-recovery/challenge</code>, sign the challenge with the paying wallet, then <code>POST /receipt-recovery/redeem</code>. Challenges are single-use.</li>
</ul>
<p class="mut">Failed calls are never charged and produce no receipt; a payment can be used only once; settled means succeeded, so there are no refunds.</p>
</section>

<section class="card">
<h2>Hosted registry for your own service</h2>
<p>Running an x402 service? Get a tenant namespace and API key on this registry — <a href="/docs">docs + free beta signup</a>.</p>
</section>

<section class="card">
<h2>Rails</h2>
<ul>
<li>Base — <a href="https://manteclaw-x402.fly.dev/catalog">catalog</a> · <a href="https://manteclaw-x402.fly.dev/receipt-counts">receipt-counts</a></li>
<li>Solana — <a href="https://manteclaw-x402-solana.fly.dev/catalog">catalog</a> · <a href="https://manteclaw-x402-solana.fly.dev/receipt-counts">receipt-counts</a></li>
<li>XRPL — <a href="https://manteclaw-x402-xrpl.fly.dev/catalog">catalog</a> · <a href="https://manteclaw-x402-xrpl.fly.dev/receipt-counts">receipt-counts</a></li>
<li>Cardano — <a href="https://manteclaw-x402-cardano.fly.dev/catalog">catalog</a> · <a href="https://manteclaw-x402-cardano.fly.dev/receipt-counts">receipt-counts</a></li>
<li>Polygon — <a href="https://manteclaw-x402-polygon.fly.dev/catalog">catalog</a> · <a href="https://manteclaw-x402-polygon.fly.dev/receipt-counts">receipt-counts</a></li>
</ul>
<p class="mut">Signing key: <span id="keyInfo">loading…</span></p>
</section>
</main>
<script>
"use strict";
const $=id=>document.getElementById(id);
const b64ToBytes=s=>Uint8Array.from(atob(s.replace(/-/g,"+").replace(/_/g,"/")),c=>c.charCodeAt(0));
let keyMaterial=null;
async function loadKey(){
  const r=await fetch("https://manteclaw-x402.fly.dev/.well-known/receipt-key");
  if(!r.ok)throw new Error("receipt-key fetch failed: HTTP "+r.status);
  keyMaterial=await r.json();
  $("keyInfo").textContent=keyMaterial.key_id+" · Ed25519 · "+keyMaterial.public_key;
  return keyMaterial;
}
loadKey().catch(e=>{$("keyInfo").textContent="unavailable ("+e.message+")";});
function canonical(obj,version){
  if(version===2)return JSON.stringify(obj);
  const sort=v=>{
    if(Array.isArray(v))return v.map(sort);
    if(v&&typeof v==="object"){const o={};for(const k of Object.keys(v).sort())o[k]=sort(v[k]);return o;}
    return v;
  };
  return JSON.stringify(sort(obj));
}
$("verifyBtn").onclick=async()=>{
  const out=$("verifyOut");out.textContent="Verifying…";
  try{
    let raw=$("receipt").value.trim();
    if(!raw)throw new Error("Paste a receipt first.");
    let receipt;
    if(raw.startsWith("{"))receipt=JSON.parse(raw);
    else receipt=JSON.parse(new TextDecoder().decode(b64ToBytes(raw)));
    if(!receipt.signature)throw new Error("No signature field — not a signed receipt.");
    const km=keyMaterial||await loadKey();
    if(receipt.key_id&&receipt.key_id!==km.key_id)
      out.textContent="Note: receipt key_id "+receipt.key_id+" differs from published "+km.key_id+". Checking against the published key anyway.\n";
    const sig=b64ToBytes(receipt.signature);
    const unsigned={...receipt};delete unsigned.signature;
    const msg=new TextEncoder().encode(canonical(unsigned,receipt.version));
    let valid;
    try{
      const key=await crypto.subtle.importKey("raw",b64ToBytes(km.public_key),{name:"Ed25519"},false,["verify"]);
      valid=await crypto.subtle.verify({name:"Ed25519"},key,sig,msg);
    }catch(e){
      throw new Error("This browser does not support Ed25519 in WebCrypto ("+e.message+"). Use the paid hosted verifier GET /receipts/verify on any rail, or the public reference verifier.");
    }
    const fields=["call_id","version","issued_at","rail","network","resource","method","amount","asset","settlement_hash","response_sha256","key_id"]
      .filter(k=>receipt[k]!==undefined).map(k=>k+": "+receipt[k]).join("\n");
    out.innerHTML=(valid?'<span class="ok">VALID signature</span>':'<span class="err">INVALID signature</span>')
      +"\n"+fields.replace(/</g,"&lt;")
      +"\n\nSignature validity proves this receipt was issued by the key holder and is unaltered. "
      +"Also check response_sha256 against the response body you received, and settlement_hash against the on-chain settlement.";
  }catch(e){out.innerHTML='<span class="err">Error:</span> '+String(e.message||e).replace(/</g,"&lt;");}
};
$("statusBtn").onclick=async()=>{
  const out=$("statusOut");const id=$("callId").value.trim();
  if(!id){out.textContent="Enter a call_id.";return;}
  out.textContent="Looking up…";
  try{
    const r=await fetch("/public/status?call_id="+encodeURIComponent(id));
    const d=await r.json();
    out.textContent=JSON.stringify(d,null,2);
  }catch(e){out.textContent="Error: "+e.message;}
};
(async()=>{
  try{
    const r=await fetch("/public/counts");const d=await r.json();
    const wins=["last_24h","last_7d","last_30d","all_time"];
    const label={last_24h:"24h",last_7d:"7d",last_30d:"30d",all_time:"All time"};
    let h="<table><tr><th>Rail</th>"+wins.map(w=>"<th>"+label[w]+" settled</th>").join("")+"</tr>";
    for(const rail of ["base","solana","xrpl","cardano","polygon"])
      h+="<tr><td>"+rail+"</td>"+wins.map(w=>"<td>"+d.rails[rail][w].settled+"</td>").join("")+"</tr>";
    h+="<tr><td><strong>All rails</strong></td>"+wins.map(w=>"<td><strong>"+d.total[w].settled+"</strong></td>").join("")+"</tr></table>";
    h+='<p class="mut">Generated '+d.generated_at+" · receipts issued equals settled (a receipt is issued on every settled call).</p>";
    $("counts").innerHTML=h;
  }catch(e){$("counts").textContent="Counts unavailable: "+e.message;}
})();
</script>
</body>
</html>
"""


DOCS_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Manteclaw Receipt Registry — Hosted for Agents</title>
<meta name="description" content="Hosted signed-receipt settlement registry for x402 agents: tenant namespace, API key, write-through, replay checks, payer-bound retrieval, counts. Free beta.">
<style>
:root{color-scheme:dark;--bg:#0d1117;--card:#161b22;--line:#30363d;--tx:#e6edf3;--mut:#8b949e;--acc:#3fb950;--bad:#f85149;--link:#58a6ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);font:16px/1.55 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif}
main{max-width:860px;margin:0 auto;padding:32px 18px 64px}
h1{font-size:28px;margin:0 0 6px}h2{font-size:19px;margin:0 0 10px}
.sub{color:var(--mut);margin:0 0 24px}.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:20px;margin:0 0 18px}
input{width:100%;background:#0d1117;color:var(--tx);border:1px solid var(--line);border-radius:8px;padding:10px;font:14px ui-monospace,Menlo,Consolas,monospace}
button{background:var(--acc);color:#04150a;border:0;border-radius:8px;padding:10px 18px;font-weight:600;cursor:pointer;margin-top:10px}
a{color:var(--link)}code{font:13px ui-monospace,Menlo,Consolas,monospace;background:#0d1117;padding:1px 5px;border-radius:4px}
pre{background:#0d1117;border:1px solid var(--line);border-radius:8px;padding:14px;overflow-x:auto;font:13px/1.5 ui-monospace,Menlo,Consolas,monospace}
.out{margin-top:14px;white-space:pre-wrap;word-break:break-word;font:13px ui-monospace,Menlo,Consolas,monospace}
.ok{color:var(--acc);font-weight:700}.err{color:var(--bad);font-weight:700}.mut{color:var(--mut);font-size:14px}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{border-bottom:1px solid var(--line);padding:7px 8px;text-align:left;vertical-align:top}
</style>
</head>
<body>
<main>
<h1>Receipt Registry for Agents</h1>
<p class="sub">Hosted settlement registry for x402 services, by Manteclaw (1,100+ endpoints across Base, Solana, XRPL, Cardano and Polygon). Your service issues Ed25519-signed receipts; this registry stores the settlement records so retrieval, replay checks and counts work across all your machines — the same registry our five rails write through to. <strong>Free beta</strong> with caps below; pricing is not set yet.</p>

<section class="card">
<h2>1. Get a namespace + API key</h2>
<p class="mut">Pick a namespace (3–32 chars, lowercase letters, digits, hyphens). Your API key is shown <strong>once</strong> — only its SHA-256 hash is stored. Lose it and you need a new namespace in the beta.</p>
<input id="ns" placeholder="your-namespace">
<button id="signupBtn">Create namespace</button>
<div class="out" id="signupOut"></div>
<pre>curl -X POST https://manteclaw-x402-registry.fly.dev/v1/signup \
  -H 'Content-Type: application/json' \
  -d '{"namespace":"your-namespace"}'</pre>
</section>

<section class="card">
<h2>2. Auth</h2>
<p>Every tenant call carries your key:</p>
<pre>X-Tenant-Key: mcr_live_...</pre>
<p class="mut">The key only works for its own namespace in the URL. Tenants are fully isolated: another tenant's records, counts and replay state are invisible to you, and yours to them.</p>
</section>

<section class="card">
<h2>3. Write a settlement (write-through)</h2>
<p class="mut">After a call settles and you issue its signed receipt, record it. <code>fingerprint</code> is your single-use payment fingerprint; re-recording the same fingerprint is a no-op (<code>stored:false</code>).</p>
<pre>curl -X POST https://manteclaw-x402-registry.fly.dev/v1/tenants/your-namespace/records \
  -H 'X-Tenant-Key: mcr_live_...' -H 'Content-Type: application/json' \
  -d '{"fingerprint":"&lt;payment-fingerprint&gt;",
       "settlement_hash":"0x...",
       "call_id":"&lt;uuid from receipt&gt;",
       "ts":"2026-12-22T00:00:00Z",
       "network":"eip155:8453",
       "resource":"/your/endpoint",
       "receipt":"&lt;base64 X-MANTECLAW-RECEIPT-style header value&gt;",
       "payer":"0x..."}'</pre>
</section>

<section class="card">
<h2>4. Read back</h2>
<table>
<tr><th>Endpoint</th><th>What it does</th></tr>
<tr><td><code>GET /v1/tenants/{ns}/records?key=</code></td><td>Full record by fingerprint, call_id or settlement hash. Add <code>&amp;payer=</code> to require a payer match before the receipt is returned — use this for payer-bound retrieval so a call_id alone never releases a receipt.</td></tr>
<tr><td><code>GET /v1/tenants/{ns}/used?fingerprint=</code></td><td>Replay check: has this payment already settled?</td></tr>
<tr><td><code>POST /v1/tenants/{ns}/attempts</code></td><td>Note a first presentation <code>{fingerprint}</code> for exercised counts.</td></tr>
<tr><td><code>GET /v1/tenants/{ns}/counts</code></td><td>Exercised / settled / receipts-issued per window (24h, 7d, 30d, all time).</td></tr>
<tr><td><code>GET /v1/tenants/{ns}/status?call_id=</code></td><td>Minimal settlement status (no receipt, no payer).</td></tr>
</table>
<pre>curl 'https://manteclaw-x402-registry.fly.dev/v1/tenants/your-namespace/used?fingerprint=...' \
  -H 'X-Tenant-Key: mcr_live_...'</pre>
</section>

<section class="card">
<h2>5. Verify receipts</h2>
<p>Verification is stateless and free: check the Ed25519 signature against the issuer's published key. Try it in your browser on the <a href="/receipts/lookup">receipt lookup page</a> (paste a receipt; nothing is uploaded), or read the key document at <a href="https://manteclaw-x402.fly.dev/.well-known/receipt-key">/.well-known/receipt-key</a> for the canonical form. Hosted verdicts: paid <code>GET /receipts/verify</code> ($0.01) and <code>GET /receipts/status/{call_id}</code> ($0.02) on any Manteclaw rail.</p>
</section>

<section class="card">
<h2>Beta limits &amp; abuse controls</h2>
<ul>
<li>Free beta: up to <strong>10,000 records</strong> per namespace.</li>
<li>Rate limits: 60 writes/min and 120 reads/min per namespace; signups limited per IP.</li>
<li>Payload caps: 64 KB per request, receipt field 16 KB.</li>
<li>Keys are hashed at rest (SHA-256) and shown once. Treat yours like a password; never put it in client-side code.</li>
<li>Namespaces that abuse the service (spam records, probing other tenants) get disabled.</li>
<li>No uptime guarantee in beta. Keep your local registry as the fast path and treat this as the shared store, exactly as our rails do: if the registry is unreachable, fall back locally — on-chain single-use payments still refuse a second settlement.</li>
</ul>
<p class="mut">Questions or a bigger quota: manteclaw@proton.me</p>
</section>
</main>
<script>
"use strict";
document.getElementById("signupBtn").onclick=async()=>{
  const out=document.getElementById("signupOut");
  const ns=document.getElementById("ns").value.trim();
  if(!ns){out.textContent="Enter a namespace.";return;}
  out.textContent="Creating…";
  try{
    const r=await fetch("/v1/signup",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({namespace:ns})});
    const d=await r.json();
    if(!r.ok){out.innerHTML='<span class="err">'+(d.error||r.status)+"</span>";return;}
    out.innerHTML='<span class="ok">Namespace created.</span>\nnamespace: '+d.namespace
      +"\napi_key (shown once, save it now): "+d.api_key
      +"\n\nNext: POST /v1/tenants/"+d.namespace+"/records with header X-Tenant-Key.";
  }catch(e){out.textContent="Error: "+e.message;}
};
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep logs quiet
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html):
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=300")
        self.end_headers()
        self.wfile.write(body)

    _public_hits = {}

    def _public_rate_ok(self):
        now = time.time()
        ip = self.client_address[0] if self.client_address else "?"
        hits = [t for t in self._public_hits.get(ip, [])
                if now - t < 60]
        if len(hits) >= 120:
            self._public_hits[ip] = hits
            return False
        hits.append(now)
        self._public_hits[ip] = hits
        return True

    def _authed(self):
        if not SECRET:
            return False
        presented = self.headers.get("X-Registry-Secret") or ""
        return hmac.compare_digest(presented, SECRET)

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except Exception:
            n = 0
        raw = self.rfile.read(n) if n > 0 else b""
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception:
            return None
        return obj if isinstance(obj, dict) else None

    _RESERVED_NS = frozenset({
        "manteclaw", "admin", "api", "public", "health",
        "registry", "docs", "receipts", "v1", "www", "root",
        "support", "billing", "system", "internal", "tenant",
        "tenants", "signup", "lookup", "status", "counts"})
    _NS_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,31}$")
    _tenant_hits = {}
    _signup_hits = {}

    def _rate_ok(self, bucket, key, limit, window):
        now = time.time()
        hits = [t for t in bucket.get(key, [])
                if now - t < window]
        if len(hits) >= limit:
            bucket[key] = hits
            return False
        hits.append(now)
        bucket[key] = hits
        return True

    def _tenant_route(self, path):
        # /v1/tenants/{namespace}/{action}
        parts = path.strip("/").split("/")
        if len(parts) == 4 and parts[0] == "v1" \
                and parts[1] == "tenants":
            return parts[2], parts[3]
        return None, None

    def _tenant_authed(self, namespace):
        return STORE.tenant_authed(
            namespace, self.headers.get("X-Tenant-Key") or "")

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path == "/health":
            return self._send(200, {
                "ok": True,
                "service": "Manteclaw x402 shared settlement registry",
            })
        if path in ("/", "/receipts/lookup"):
            return self._send_html(LOOKUP_PAGE)
        if path == "/public/counts":
            if not self._public_rate_ok():
                return self._send(429, {"error": "rate_limited"})
            out = STORE.public_counts()
            out["service"] = ("Manteclaw x402 receipt registry "
                              "counts (all rails)")
            out["generated_at"] = datetime.fromtimestamp(
                time.time(), tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
            out["notes"] = [
                "receipts_verified is null: verification is done "
                "by callers against the published key and is not "
                "observable here; no number is estimated.",
                "Aggregates only: no payer, fingerprint or "
                "receipt data is exposed on public routes.",
            ]
            return self._send(200, out)
        if path == "/public/status":
            if not self._public_rate_ok():
                return self._send(429, {"error": "rate_limited"})
            qs = parse_qs(parsed.query)
            call_id = (qs.get("call_id") or [None])[0]
            if not call_id:
                return self._send(400, {"error": "call_id_required"})
            out = STORE.public_status(call_id.strip()[:128])
            if out is None:
                return self._send(200, {
                    "found": False, "call_id": call_id,
                    "settled": False,
                    "note": ("No settlement with this call_id is "
                             "in the shared registry. It may not "
                             "have settled, or may predate the "
                             "shared registry (Dec 19, 2026).")})
            return self._send(200, out)
        if path == "/docs":
            return self._send_html(DOCS_PAGE)
        _ns, _action = self._tenant_route(path)
        if _ns is not None:
            if not self._tenant_authed(_ns):
                return self._send(401, {"error": "unauthorized"})
            if not self._rate_ok(self._tenant_hits,
                                 _ns + ":read", 120, 60):
                return self._send(429, {"error": "rate_limited"})
            qs = parse_qs(parsed.query)
            if _action == "records":
                rec = STORE.tenant_lookup(
                    _ns, (qs.get("key") or [None])[0],
                    payer=(qs.get("payer") or [None])[0])
                if rec is None:
                    return self._send(404, {"error": "not_found"})
                if rec == "payer_mismatch":
                    return self._send(
                        403, {"error": "payer_mismatch"})
                return self._send(200, {"record": rec})
            if _action == "used":
                fp = (qs.get("fingerprint") or [None])[0]
                if not fp:
                    return self._send(
                        400, {"error": "fingerprint_required"})
                return self._send(
                    200, {"used": STORE.tenant_used(_ns, fp)})
            if _action == "counts":
                return self._send(200, {
                    "namespace": _ns,
                    "windows": STORE.tenant_counts(_ns)})
            if _action == "status":
                cid = (qs.get("call_id") or [None])[0]
                if not cid:
                    return self._send(
                        400, {"error": "call_id_required"})
                out = STORE.tenant_status(_ns, cid)
                if out is None:
                    return self._send(200, {
                        "found": False, "call_id": cid,
                        "settled": False})
                return self._send(200, out)
            return self._send(404, {"error": "not_found"})
        if not self._authed():
            return self._send(401, {"error": "unauthorized"})
        qs = parse_qs(parsed.query)
        if path == "/records":
            rec = STORE.lookup((qs.get("key") or [None])[0])
            if rec is None:
                return self._send(404, {"error": "not_found"})
            return self._send(200, {"record": rec})
        if path == "/used":
            fp = (qs.get("fingerprint") or [None])[0]
            if not fp:
                return self._send(400, {"error": "fingerprint_required"})
            return self._send(200, {"used": STORE.is_used(fp)})
        if path == "/settlements":
            rail = (qs.get("rail") or [None])[0]
            if not rail:
                return self._send(400, {"error": "rail_required"})
            return self._send(200, {"records": STORE.settlements(rail)})
        if path == "/attempts-map":
            rail = (qs.get("rail") or [None])[0]
            if not rail:
                return self._send(400, {"error": "rail_required"})
            return self._send(200, {"attempts": STORE.attempts_map(rail)})
        if path == "/counts":
            rail = (qs.get("rail") or [None])[0]
            if not rail:
                return self._send(400, {"error": "rail_required"})
            return self._send(200, {
                "service": "Manteclaw x402 call counts (shared registry)",
                "rail": rail,
                "generated_at": datetime.fromtimestamp(
                    time.time(), tz=timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"),
                "windows": STORE.counts(rail),
            })
        if path == "/attribution":
            try:
                hours = float((qs.get("hours") or ["24"])[0])
            except Exception:
                hours = 24.0
            hours = min(max(hours, 1.0), 24.0 * 90)
            try:
                corr = float((qs.get("corr_hours") or ["24"])[0])
            except Exception:
                corr = 24.0
            corr = min(max(corr, 1.0), 24.0 * 30)
            out = STORE.attribution(hours, corr)
            out["service"] = ("Manteclaw x402 request attribution"
                              " (shared registry)")
            out["generated_at"] = datetime.fromtimestamp(
                time.time(), tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
            return self._send(200, out)
        if path == "/sample-claims":
            out = STORE.sample_claims()
            out["service"] = ("Manteclaw x402 free-sample claims "
                              "(shared registry)")
            out["generated_at"] = datetime.fromtimestamp(
                time.time(), tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
            return self._send(200, out)
        if path == "/observability":
            try:
                hours = float((qs.get("hours") or ["24"])[0])
            except Exception:
                hours = 24.0
            hours = min(max(hours, 1.0), 24.0 * 90)
            out = STORE.observability(hours)
            out["service"] = ("Manteclaw x402 observability"
                              " (shared registry)")
            out["generated_at"] = datetime.fromtimestamp(
                time.time(), tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
            return self._send(200, out)
        return self._send(404, {"error": "not_found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path == "/v1/signup" or \
                self._tenant_route(path)[0] is not None:
            try:
                _n = int(self.headers.get("Content-Length") or 0)
            except Exception:
                _n = 0
            if _n > 65536:
                return self._send(413, {"error": "payload_too_large"})
            if path == "/v1/signup":
                obj = self._body()
                ns = ((obj or {}).get("namespace") or "").strip()
                if not self._NS_RE.match(ns) \
                        or ns in self._RESERVED_NS:
                    return self._send(400, {
                        "error": "invalid_or_reserved_namespace",
                        "rule": "3-32 chars, lowercase letters, "
                                "digits, hyphens; reserved names "
                                "refused"})
                ip = (self.client_address[0]
                      if self.client_address else "?")
                if not self._rate_ok(self._signup_hits, ip, 3,
                                     86400):
                    return self._send(
                        429, {"error": "signup_rate_limited"})
                key = STORE.create_tenant(ns)
                if key is None:
                    return self._send(
                        409, {"error": "namespace_taken"})
                return self._send(201, {
                    "namespace": ns, "api_key": key,
                    "note": "Shown once. Only its SHA-256 hash "
                            "is stored. Send it as X-Tenant-Key.",
                    "docs": "/docs",
                    "quota_records": STORE.TENANT_RECORD_QUOTA})
            _ns, _action = self._tenant_route(path)
            if not self._tenant_authed(_ns):
                return self._send(401, {"error": "unauthorized"})
            if not self._rate_ok(self._tenant_hits,
                                 _ns + ":write", 60, 60):
                return self._send(429, {"error": "rate_limited"})
            obj = self._body()
            if obj is None:
                return self._send(
                    400, {"error": "json_object_required"})
            if _action == "records":
                if not obj.get("fingerprint"):
                    return self._send(
                        400, {"error": "fingerprint_required"})
                if len(str(obj.get("receipt") or "")) > 16384:
                    return self._send(
                        413, {"error": "receipt_too_large"})
                rec = {k: (str(v)[:512] if isinstance(v, str)
                           and k != "receipt" else v)
                       for k, v in obj.items()}
                result = STORE.tenant_record(_ns, rec)
                if result == "quota":
                    return self._send(429, {
                        "error": "quota_exceeded",
                        "quota_records":
                            STORE.TENANT_RECORD_QUOTA})
                return self._send(
                    200, {"stored": result == "stored"})
            if _action == "attempts":
                fp = obj.get("fingerprint")
                if not fp:
                    return self._send(
                        400, {"error": "fingerprint_required"})
                epoch = obj.get("epoch")
                if not isinstance(epoch, (int, float)):
                    epoch = time.time()
                return self._send(200, {
                    "noted": STORE.tenant_note_attempt(
                        _ns, str(fp)[:512], epoch)})
            return self._send(404, {"error": "not_found"})
        if not self._authed():
            return self._send(401, {"error": "unauthorized"})
        obj = self._body()
        if obj is None:
            return self._send(400, {"error": "json_object_required"})
        if path == "/records":
            if not obj.get("fingerprint"):
                return self._send(400, {"error": "fingerprint_required"})
            return self._send(200, {"stored": STORE.record(obj)})
        if path == "/attempts":
            fp = obj.get("fingerprint")
            if not fp:
                return self._send(400, {"error": "fingerprint_required"})
            epoch = obj.get("epoch")
            if not isinstance(epoch, (int, float)):
                epoch = time.time()
            return self._send(200, {
                "noted": STORE.note_attempt(
                    fp, obj.get("rail"), epoch)})
        if path == "/challenges":
            if not obj.get("challenge_id"):
                return self._send(400, {"error": "challenge_id_required"})
            return self._send(200, {
                "stored": STORE.store_challenge(obj)})
        if path == "/challenges/consume":
            cid = obj.get("challenge_id")
            if not cid:
                return self._send(400, {"error": "challenge_id_required"})
            ch, replayed = STORE.consume_challenge(cid)
            if ch is None:
                return self._send(404, {"error": "challenge_not_found"})
            return self._send(200, {
                "challenge": ch, "replayed": replayed})
        if path == "/sample-claim":
            if not obj.get("day") or not obj.get("wallet"):
                return self._send(400, {"error": "day_and_wallet_required"})
            return self._send(200, {
                "claimed": STORE.claim_sample(
                    obj.get("day"), obj.get("wallet"),
                    obj.get("rail"))})
        if path == "/hits":
            if not obj.get("endpoint"):
                return self._send(400, {"error": "endpoint_required"})
            return self._send(200, {
                "noted": STORE.note_hit(
                    obj.get("src"), obj.get("endpoint"),
                    obj.get("payer"), obj.get("rail"))})
        if path == "/events":
            if not obj.get("kind"):
                return self._send(400, {"error": "kind_required"})
            return self._send(200, {
                "noted": STORE.note_event(
                    obj.get("kind"), obj.get("reason"),
                    obj.get("rail"), obj.get("fingerprint"))})
        return self._send(404, {"error": "not_found"})


def main():
    global STORE
    db_path = os.environ.get("REGISTRY_DB", "").strip()
    if not db_path:
        if os.path.isdir("/data"):
            db_path = "/data/registry.sqlite3"
        else:
            db_path = os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                ".registry", "registry.sqlite3")
    STORE = Store(db_path)
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"shared registry listening on :{port} (db {db_path})",
          flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
