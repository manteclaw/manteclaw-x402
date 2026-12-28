"""Buyer-ID funnel + sample A/B measurement for manteclaw x402.

Worker B items 2+3, Dec 28 2026. Shared, rail-agnostic module; the
host server (Base: server-v5.py) wires it in behind env flags.
EVERYTHING here is default-off / default-unchanged:

  BUYER_CLAIM_ENABLED=0          claim endpoints answer 404
  SAMPLE_AB_ENABLED=0            every wallet gets the base limit
  SAMPLE_CALLS_PER_DAY=1         today's behaviour, exactly
  SAMPLE_AB_TREATMENT_CALLS_PER_DAY=3   (only read when AB on)
  SAMPLE_AB_SALT=manteclaw-sample-ab-v1
  BUYER_CLAIM_SAMPLE_CREDITS=2   extra sample calls on claim day
  BUYER_FUNNEL_EXTRA_SAMPLES_LOCAL_OK=0
      Extra samples (slot 2+, from treatment or claim credit) skip
      the shared-registry 1/day claim, whose (day, wallet) primary
      key cannot express slot 2. They are therefore only served
      when the operator explicitly sets this to 1, i.e. after
      confirming the rail runs as ONE machine (consolidated host)
      or after the registry learns slot claims. Until then the
      effective cap stays 1/day even if the AB/claim flags are on.
  BUYER_FUNNEL_DB=/data/buyer_funnel.db   (falls back to ./ if the
      directory is not writable; tests pass an explicit path)
  BUYER_CLAIM_SECRET / SIWX_SESSION_SECRET   nonce HMAC key; if
      neither is set a per-process ephemeral secret is used and
      challenges only validate on the issuing process (same
      durability class as the existing SIWX sessions).
  BUYER_FUNNEL_EXCLUDE_WALLETS=rail:wallet,wallet,...
      own/verification wallets excluded from readouts.

Privacy (Alex rule, Dec 27 2026): public surfaces get aggregates
only; no address, label or contact is ever returned by readout().
Claimed wallet + self-chosen label/contact live only in this
private SQLite DB. Events store a SHA-256 wallet key, not the raw
address.

Signature support, honestly:
  - EVM rails (base, polygon): EIP-191 personal_sign recovery via
    eth_account (already a server dependency). Implemented.
  - Solana: ed25519 verify of the exact message bytes against the
    base58 pubkey, via `cryptography` (present in the Base venv
    transitively) or PyNaCl if installed. Implemented; if neither
    library is importable the claim is refused as unsupported,
    never silently accepted.
  - XRPL / Cardano: NOT implemented here. An XRPL classic address
    is a hash of the public key and there is no standard arbitrary-
    message signing convention across XRPL wallets; Cardano uses
    CIP-30 COSE_Sign1. Both rails ALREADY verify wallet signatures
    in their existing /x402/connect (XRPL: supplied publicKey must
    derive the address; Cardano: siwx.py COSE verification), so
    the supported path there is: connect as today, then POST
    /buyer-claim/session with that session token on that rail
    (record_session_claim below). Wiring that route into the
    XRPL/Cardano servers is a coordinator follow-up; this branch
    wires Base only, to avoid colliding with parallel rail work.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time

DOMAIN = "manteclaw-x402.fly.dev"
NONCE_TTL_SECONDS = 600
EVM_RAILS = {"base", "polygon", "evm", "ethereum"}
SUPPORTED_SIGN_RAILS = EVM_RAILS | {"solana"}
SESSION_ONLY_RAILS = {"xrpl", "cardano"}

_secret_env = (os.environ.get("BUYER_CLAIM_SECRET")
               or os.environ.get("SIWX_SESSION_SECRET") or "")
SECRET_EPHEMERAL = not _secret_env
_SECRET = (_secret_env.encode() if _secret_env
           else secrets.token_bytes(32))


# ---------------------------------------------------------------- config
def _bool(env, name, default=False):
    v = env.get(name)
    if v is None:
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _int(env, name, default, lo, hi):
    try:
        v = int(str(env.get(name, default)).strip())
    except Exception:
        v = default
    return max(lo, min(hi, v))


def config(env=None):
    env = os.environ if env is None else env
    return {
        "claim_enabled": _bool(env, "BUYER_CLAIM_ENABLED"),
        "measure": _bool(env, "BUYER_FUNNEL_MEASURE"),
        "ab_enabled": _bool(env, "SAMPLE_AB_ENABLED"),
        "base_calls": _int(env, "SAMPLE_CALLS_PER_DAY", 1, 1, 10),
        "treatment_calls": _int(
            env, "SAMPLE_AB_TREATMENT_CALLS_PER_DAY", 3, 1, 10),
        "ab_salt": str(env.get("SAMPLE_AB_SALT")
                       or "manteclaw-sample-ab-v1")[:128],
        "claim_credits": _int(env, "BUYER_CLAIM_SAMPLE_CREDITS", 2, 0, 10),
        "extra_local_ok": _bool(
            env, "BUYER_FUNNEL_EXTRA_SAMPLES_LOCAL_OK"),
        "db_path": str(env.get("BUYER_FUNNEL_DB")
                       or "/data/buyer_funnel.db"),
        "exclude": _exclude_keys(env),
    }


def _exclude_keys(env):
    out = set()
    for item in str(env.get("BUYER_FUNNEL_EXCLUDE_WALLETS")
                    or "").split(","):
        item = item.strip()
        if not item:
            continue
        if ":" in item:
            rail, wallet = item.split(":", 1)
            out.add(wallet_key(rail.strip(), wallet.strip()))
        else:
            # Bare wallet: exclude on every rail we know.
            for rail in ("base", "polygon", "solana", "xrpl",
                         "cardano"):
                out.add(wallet_key(rail, item))
    return out


# ---------------------------------------------------------------- identity
def normalize_wallet(rail, wallet):
    wallet = str(wallet or "").strip()
    if rail in EVM_RAILS:
        return wallet.lower()
    return wallet  # base58 / classic / bech32 are case-sensitive


def wallet_key(rail, wallet):
    rail = str(rail or "").strip().lower()
    w = normalize_wallet(rail, wallet)
    return hashlib.sha256(f"{rail}:{w}".encode()).hexdigest()


def variant_for(wallet, rail="base", cfg=None):
    """Stable wallet-level assignment (not per-day: conversion is a
    wallet property). ~50/50 by hash; salt rotation = new experiment."""
    cfg = cfg or config()
    digest = hashlib.sha256(
        f"{cfg['ab_salt']}:{str(rail).lower()}:"
        f"{normalize_wallet(str(rail).lower(), wallet)}".encode()
    ).digest()
    return "treatment" if digest[0] % 2 else "control"


def sample_limit(wallet, rail="base", cfg=None, credits=0):
    """Free sample calls allowed today for this wallet, before the
    extra-samples-local gate. Default config returns 1 (+credits,
    which are 0 unless a claim was made with the claim flag on)."""
    cfg = cfg or config()
    limit = cfg["base_calls"]
    if cfg["ab_enabled"] and variant_for(wallet, rail, cfg) == "treatment":
        limit = max(limit, cfg["treatment_calls"])
    return limit + max(0, int(credits or 0))


def effective_limit(wallet, rail="base", cfg=None, credits=0):
    """sample_limit after the cross-machine safety gate: without
    BUYER_FUNNEL_EXTRA_SAMPLES_LOCAL_OK the shared registry's
    (day, wallet) claim caps everyone at 1, as today."""
    cfg = cfg or config()
    limit = sample_limit(wallet, rail, cfg, credits)
    if not cfg["extra_local_ok"]:
        limit = min(limit, 1)
    return limit


# ---------------------------------------------------------------- labels
_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._\-/@:+]{0,63}$")


def sanitize_label(label):
    label = str(label or "").strip()
    if not label:
        return ""
    if not _LABEL_RE.match(label):
        raise ValueError(
            "label must be 1-64 chars of letters, digits, space, "
            "._-/@:+ and start alphanumeric")
    return label


def sanitize_contact(contact):
    contact = str(contact or "").strip()
    if not contact:
        return ""
    if len(contact) > 128 or any(c in contact for c in "\r\n\t"):
        raise ValueError("contact must be <=128 chars, no newlines")
    return contact


# ---------------------------------------------------------------- store
class Store:
    def __init__(self, path=None, cfg=None):
        cfg = cfg or config()
        self.cfg = cfg
        path = path or cfg["db_path"]
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)),
                        exist_ok=True)
            self._db = sqlite3.connect(path, check_same_thread=False,
                                       timeout=30)
            # Shared across rail processes on the consolidated host
            # (Base + XRPL): WAL + busy timeout so concurrent
            # writers queue instead of erroring (Dec 28, 2026).
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA busy_timeout=30000")
        except Exception:
            # /data absent in dev: fall back next to the process.
            self._db = sqlite3.connect("buyer_funnel.db",
                                       check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS claims (
                    wallet_key TEXT PRIMARY KEY, rail TEXT, wallet TEXT,
                    label TEXT, contact TEXT, first_claim_day TEXT,
                    last_claim_day TEXT, claim_count INTEGER,
                    created_epoch REAL, updated_epoch REAL);
                CREATE TABLE IF NOT EXISTS credits (
                    wallet_key TEXT, day TEXT, granted INTEGER,
                    PRIMARY KEY (wallet_key, day));
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, epoch REAL,
                    day TEXT, wallet_key TEXT, rail TEXT, kind TEXT,
                    variant TEXT, path TEXT);
                CREATE INDEX IF NOT EXISTS events_epoch
                    ON events(epoch);
                CREATE INDEX IF NOT EXISTS events_wallet
                    ON events(wallet_key, kind);
                CREATE TABLE IF NOT EXISTS consumed_nonces (
                    nonce_hash TEXT PRIMARY KEY, exp REAL);
                """)
            self._db.commit()

    # -- events ------------------------------------------------------
    def record_event(self, kind, wallet, rail="base", path=None,
                     now=None, cfg=None):
        cfg = cfg or self.cfg
        now = time.time() if now is None else now
        key = wallet_key(rail, wallet)
        if key in cfg["exclude"]:
            return False
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        with self._lock:
            self._db.execute(
                "INSERT INTO events (epoch, day, wallet_key, rail,"
                " kind, variant, path) VALUES (?,?,?,?,?,?,?)",
                (now, day, key, str(rail).lower(), str(kind)[:32],
                 variant_for(wallet, rail, cfg),
                 str(path)[:256] if path else None))
            self._db.commit()
        return True

    # -- claims / credits ---------------------------------------------
    def claim(self, wallet, rail, label="", contact="", now=None,
              cfg=None):
        """Bind wallet->label/contact, grant today's sample credits.
        One claim per wallet per UTC day: a repeat same-day claim
        grants nothing and changes nothing (label edits wait a day,
        which also bounds label/contact churn abuse)."""
        cfg = cfg or self.cfg
        now = time.time() if now is None else now
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        rail = str(rail).lower()
        wallet_n = normalize_wallet(rail, wallet)
        key = wallet_key(rail, wallet)
        label = sanitize_label(label)
        contact = sanitize_contact(contact)
        with self._lock:
            row = self._db.execute(
                "SELECT last_claim_day FROM claims WHERE wallet_key=?",
                (key,)).fetchone()
            if row and row[0] == day:
                return {"status": "already_claimed_today",
                        "credits_granted": 0, "day": day,
                        "variant": variant_for(wallet, rail, cfg)}
            if row:
                self._db.execute(
                    "UPDATE claims SET label=?, contact=?,"
                    " last_claim_day=?, claim_count=claim_count+1,"
                    " updated_epoch=? WHERE wallet_key=?",
                    (label, contact, day, now, key))
            else:
                self._db.execute(
                    "INSERT INTO claims VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (key, rail, wallet_n, label, contact, day, day, 1,
                     now, now))
            granted = cfg["claim_credits"]
            self._db.execute(
                "INSERT OR REPLACE INTO credits VALUES (?,?,?)",
                (key, day, granted))
            self._db.commit()
        self.record_event("claim", wallet, rail, now=now, cfg=cfg)
        return {"status": "claimed", "credits_granted": granted,
                "day": day, "variant": variant_for(wallet, rail, cfg)}

    def credits_for(self, wallet, rail="base", now=None):
        now = time.time() if now is None else now
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        with self._lock:
            row = self._db.execute(
                "SELECT granted FROM credits"
                " WHERE wallet_key=? AND day=?",
                (wallet_key(rail, wallet), day)).fetchone()
        return int(row[0]) if row else 0

    def is_identified(self, wallet, rail="base"):
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM claims WHERE wallet_key=?",
                (wallet_key(rail, wallet),)).fetchone()
        return bool(row)

    # -- nonce replay ---------------------------------------------------
    def consume_nonce(self, nonce, exp, now=None):
        now = time.time() if now is None else now
        h = hashlib.sha256(str(nonce).encode()).hexdigest()
        with self._lock:
            self._db.execute(
                "DELETE FROM consumed_nonces WHERE exp<=?", (now,))
            cur = self._db.execute(
                "INSERT OR IGNORE INTO consumed_nonces VALUES (?,?)",
                (h, float(exp)))
            self._db.commit()
            return cur.rowcount > 0

    # -- readout (aggregate only) ---------------------------------------
    def readout(self, days=7, now=None, cfg=None):
        cfg = cfg or self.cfg
        now = time.time() if now is None else now
        since = now - days * 86400
        with self._lock:
            events = self._db.execute(
                "SELECT epoch, wallet_key, rail, kind, variant"
                " FROM events WHERE epoch>=? ORDER BY epoch",
                (since,)).fetchall()
            identified = {r[0] for r in self._db.execute(
                "SELECT wallet_key FROM claims")}
        return _aggregate(events, identified, days, cfg)


def _aggregate(events, identified, days, cfg):
    """Per-variant funnel. Conversion = paid event at/after the
    wallet's first sample (resp. claim) inside the window. No
    addresses, labels or contacts in the output, ever."""
    groups = {}
    for name in ("control", "treatment", "all"):
        groups[name] = {
            "sample_wallets": set(), "sample_calls": 0,
            "claim_wallets": set(), "paid_wallets": set(),
            "paid_calls": 0, "first_sample": {}, "first_claim": {},
            "paid_epochs": {}}
    for epoch, key, _rail, kind, variant in events:
        for name in (variant, "all"):
            g = groups.get(name)
            if g is None:
                continue
            if kind == "sample":
                g["sample_wallets"].add(key)
                g["sample_calls"] += 1
                g["first_sample"].setdefault(key, epoch)
            elif kind == "claim":
                g["claim_wallets"].add(key)
                g["first_claim"].setdefault(key, epoch)
            elif kind == "paid":
                g["paid_wallets"].add(key)
                g["paid_calls"] += 1
                g["paid_epochs"].setdefault(key, []).append(epoch)
    out = {"window_days": days, "ab_enabled": cfg["ab_enabled"],
           "variants": {}}
    for name, g in groups.items():
        def converted(firsts):
            return sum(
                1 for k, t0 in firsts.items()
                if any(t >= t0 for t in g["paid_epochs"].get(k, ())))
        sw, cw = len(g["sample_wallets"]), len(g["claim_wallets"])
        s2p, c2p = converted(g["first_sample"]), converted(g["first_claim"])
        out["variants"][name] = {
            "sample_wallets": sw, "sample_calls": g["sample_calls"],
            "claim_wallets": cw,
            "paid_wallets": len(g["paid_wallets"]),
            "paid_calls": g["paid_calls"],
            "identified_paid_wallets": len(
                g["paid_wallets"] & identified),
            "sample_to_paid_wallets": s2p,
            "sample_to_paid_rate": round(s2p / sw, 4) if sw else None,
            "claim_to_paid_wallets": c2p,
            "claim_to_paid_rate": round(c2p / cw, 4) if cw else None,
        }
    out["note"] = (
        "Aggregate only; no addresses/labels/contacts. Small n: "
        "do not read a rate difference as significant until each "
        "variant has dozens of sample wallets. Own/verification "
        "wallets excluded only if BUYER_FUNNEL_EXCLUDE_WALLETS set.")
    return out


# ---------------------------------------------------------------- challenge
def _binding_hash(rail, wallet, label, contact):
    return hashlib.sha256(
        f"{rail}:{normalize_wallet(rail, wallet)}:{label}:{contact}"
        .encode()).hexdigest()


def make_challenge(wallet, rail, label="", contact="", now=None,
                   secret=None):
    rail = str(rail).lower()
    label, contact = sanitize_label(label), sanitize_contact(contact)
    now = time.time() if now is None else now
    exp = int(now) + NONCE_TTL_SECONDS
    payload = (f"{rail}|{normalize_wallet(rail, wallet)}|"
               f"{_binding_hash(rail, wallet, label, contact)}|"
               f"{exp}|{secrets.token_hex(12)}")
    mac = hmac.new(secret or _SECRET,
                   b"manteclaw-buyer-claim-v1|" + payload.encode(),
                   hashlib.sha256).hexdigest()
    nonce = payload + "|" + mac
    message = build_message(wallet, rail, label, contact, nonce, exp)
    return {"nonce": nonce, "message": message, "expires_epoch": exp,
            "rail": rail}


def build_message(wallet, rail, label, contact, nonce, exp):
    lines = [
        f"{DOMAIN} wants you to claim a buyer identity with your "
        f"{rail} wallet:",
        normalize_wallet(rail, wallet),
        "",
        "Claiming binds this wallet to the label below and grants "
        "free sample credit for today. This signature authorizes "
        "no payment and no transaction. Your address, label and "
        "contact are stored privately and never published.",
        "",
        f"Label: {label or '(none)'}",
        f"Contact: {contact or '(none)'}",
        f"Rail: {rail}",
        f"Nonce: {nonce}",
        f"Expiration Time: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(exp))}",
    ]
    return "\n".join(lines)


def _validate_nonce(nonce, wallet, rail, label, contact, now,
                    secret=None):
    try:
        parts = str(nonce).split("|")
        if len(parts) != 6:
            return None
        payload, mac = "|".join(parts[:5]), parts[5]
        expected = hmac.new(
            secret or _SECRET,
            b"manteclaw-buyer-claim-v1|" + payload.encode(),
            hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, mac):
            return None
        n_rail, n_wallet, n_bind, n_exp, _rand = parts[:5]
        if n_rail != rail or n_wallet != normalize_wallet(rail, wallet):
            return None
        if n_bind != _binding_hash(rail, wallet, label, contact):
            return None
        exp = int(n_exp)
        return exp if exp > int(now) else None
    except Exception:
        return None


# ---------------------------------------------------------------- verify
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58decode(text):
    n = 0
    for ch in str(text).strip():
        i = _B58.find(ch)
        if i < 0:
            raise ValueError("invalid base58")
        n = n * 58 + i
    pad = len(str(text)) - len(str(text).lstrip("1"))
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\x00" * pad + body


def _decode_signature(sig):
    sig = str(sig or "").strip()
    if sig.startswith("0x"):
        return bytes.fromhex(sig[2:])
    try:
        raw = bytes.fromhex(sig)
        if len(raw) in (64, 65):
            return raw
    except Exception:
        pass
    try:
        raw = b58decode(sig)
        if len(raw) == 64:
            return raw
    except Exception:
        pass
    return base64.b64decode(sig, validate=False)


def verify_signature(wallet, rail, message, signature):
    """True/False; raises ValueError('unsupported_rail:...') for
    rails with no implemented arbitrary-message verifier here."""
    rail = str(rail).lower()
    if rail in SESSION_ONLY_RAILS:
        raise ValueError(
            f"unsupported_rail:{rail} has no arbitrary-message "
            "verifier in buyer_funnel; use that rail's existing "
            "/x402/connect session, then POST /buyer-claim/session")
    if rail in EVM_RAILS:
        from eth_account import Account
        from eth_account.messages import encode_defunct
        try:
            recovered = Account.recover_message(
                encode_defunct(text=message), signature=signature)
        except Exception:
            return False
        return recovered.lower() == str(wallet).strip().lower()
    if rail == "solana":
        pub = b58decode(wallet)
        if len(pub) != 32:
            return False
        sig = _decode_signature(signature)
        if len(sig) != 64:
            return False
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 \
                import Ed25519PublicKey
            Ed25519PublicKey.from_public_bytes(pub).verify(
                sig, message.encode())
            return True
        except ImportError:
            pass
        except Exception:
            return False
        try:
            from nacl.signing import VerifyKey
            VerifyKey(pub).verify(message.encode(), sig)
            return True
        except ImportError:
            raise ValueError(
                "unsupported_rail:solana verifier library "
                "(cryptography/PyNaCl) not installed")
        except Exception:
            return False
    raise ValueError(f"unsupported_rail:{rail}")


def verify_and_claim(store, wallet, rail, message, signature,
                     label="", contact="", now=None, cfg=None):
    """Full claim path. Returns (http_status, payload_dict).
    Payload never echoes contact back."""
    cfg = cfg or store.cfg
    if not cfg["claim_enabled"]:
        return 404, {"error": "buyer claim is not enabled"}
    rail = str(rail or "").lower()
    now = time.time() if now is None else now
    try:
        label, contact = sanitize_label(label), sanitize_contact(contact)
    except ValueError as exc:
        return 400, {"error": str(exc)}
    m = re.search(r"^Nonce: (\S+)\s*$", str(message or ""), re.M)
    if not m:
        return 400, {"error": "message carries no claim nonce; "
                              "request POST /buyer-claim/challenge"}
    nonce = m.group(1)
    exp = _validate_nonce(nonce, wallet, rail, label, contact, now)
    if exp is None:
        return 400, {"error": "unknown, expired, or label/contact-"
                              "mismatched claim nonce"}
    # Exact-message check: any tampering with the signed text
    # (statement, label, expiry) fails here before signature work.
    if message != build_message(wallet, rail, label, contact,
                                 nonce, exp):
        return 400, {"error": "message is not the claim message "
                              "issued for this wallet"}
    if not store.consume_nonce(nonce, exp, now=now):
        return 400, {"error": "claim nonce already used (replay)"}
    try:
        ok = verify_signature(wallet, rail, message, signature)
    except ValueError as exc:
        return 501, {"error": str(exc)}
    if not ok:
        return 401, {"error": "signature does not verify for "
                              "this wallet"}
    result = store.claim(wallet, rail, label, contact, now=now,
                         cfg=cfg)
    result["label"] = label
    result["sample_calls_today"] = effective_limit(
        wallet, rail, cfg,
        credits=store.credits_for(wallet, rail, now=now))
    return (200 if result["status"] == "claimed" else 409), result


def record_session_claim(store, wallet, rail, label="", contact="",
                         now=None, cfg=None):
    """Claim for a wallet ALREADY signature-verified by the host
    rail's /x402/connect session (the XRPL/Cardano path, and an
    EVM convenience path). Caller must pass only the session's
    verified wallet, never a client-supplied one."""
    cfg = cfg or store.cfg
    if not cfg["claim_enabled"]:
        return 404, {"error": "buyer claim is not enabled"}
    try:
        result = store.claim(wallet, rail, label, contact, now=now,
                             cfg=cfg)
    except ValueError as exc:
        return 400, {"error": str(exc)}
    result["label"] = sanitize_label(label)
    result["sample_calls_today"] = effective_limit(
        wallet, rail, cfg,
        credits=store.credits_for(wallet, rail, now=now))
    return (200 if result["status"] == "claimed" else 409), result


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "readout":
        days = int(sys.argv[2]) if len(sys.argv) > 2 else 7
        print(json.dumps(Store().readout(days=days), indent=1,
                         sort_keys=True))
    else:
        print("usage: buyer_funnel.py readout [days]")
