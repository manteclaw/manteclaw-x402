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

import hmac
import json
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

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path == "/health":
            return self._send(200, {
                "ok": True,
                "service": "Manteclaw x402 shared settlement registry",
            })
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
