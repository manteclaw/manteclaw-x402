#!/usr/bin/env python3
"""Supervisor entrypoint for the consolidated manteclaw-x402 app.

Staging build, Dec 25, 2026 (see ../DESIGN-2026-12-25.md). Runs all
five x402 rails in ONE Fly machine (shared-cpu-1x, 1GB; measured sum
RSS ~596MB) instead of five apps/machines:

    base     127.0.0.1:8081  server-v5:app       manteclaw-x402.fly.dev
    solana   127.0.0.1:8082  server-solana:app   manteclaw-x402-solana.fly.dev
    xrpl     127.0.0.1:8083  server-xrpl:app     manteclaw-x402-xrpl.fly.dev
    cardano  127.0.0.1:8084  server-cardano:app  manteclaw-x402-cardano.fly.dev
    polygon  127.0.0.1:8085  server-polygon:app  manteclaw-x402-polygon.fly.dev
    front proxy 0.0.0.0:$PORT (8080)             front_proxy.py
    mcp-lite 127.0.0.1:8086  server.py --http    manteclaw-mcp-lite.fly.dev

FOLD Phase 1 (prep Dec 28, 2026 vs v344; re-merged Dec 30, 2026 onto
HEAD 733373e / live v361): MCP child is OFF unless FOLD_MCP_ENABLED=1
(fail-closed default). Registry child is ABSENT in this image (Phase 2
/ Feb 1, 2027 review only; registry app untouched). MCP env is an
allowlist: only TASK_MARKER_SECRET among secrets; rails/proxy
allowlists already exclude it. MCP server.py hardcodes
/data/markers.jsonl + /data/tool-usage.json when /data exists, so
carry-over copies land at /data/ root on the consolidated volume
(rails use /data/<rail>/, no collision). Non-rail child never blocks
front-proxy startup.

Legacy hostnames keep working because the old per-rail apps become
fly-replay stubs (proxy-app/): Fly replays the request into this app
preserving the original Host header, and front_proxy.py routes by Host.

Each rail runs from its own venv (/opt/venvs/<rail>) because the
requirements conflict (x402 2.9.0 Solana vs 2.30.0 Base/Cardano/Polygon,
fastapi/uvicorn pins differ on XRPL/Cardano/Polygon, ...).

Per-rail environment set here (inherited Fly secrets pass through):
    PUBLIC_BASE_URL  https://<original legacy hostname>
    REGISTRY_RAIL    base|solana|xrpl|cardano|polygon
    RECEIPTS_DIR     $DATA_ROOT/<rail>   (DATA_ROOT default /data)
    PORT             the rail's loopback port
    plus the non-secret [env] values copied from each rail's fly.toml
    (XRPL_*, CARDANO_*, POLYGON_*, AWS_SCHEME_ENABLED for Base).
Secrets (RECEIPT_SIGNING_KEY, REGISTRY_URL/SECRET, SIWX_SESSION_SECRET,
CDP_*, OKX_*, ...) are inherited unchanged from the manteclaw-x402 app
and are therefore the Base app's values for every rail — see DESIGN
(SIWX sessions on non-Base rails invalidate once at cutover).

Overrides (used by the local smoke test; harmless in production):
    RAIL_PYTHON_<RAIL>   interpreter (default /opt/venvs/<rail>/bin/python)
    RAIL_DIR_<RAIL>      rail code dir (default $APP_ROOT/rails/<rail>)
    RAIL_PORT_<RAIL>     loopback port (defaults above)
    APP_ROOT             default: directory containing this file
    DATA_ROOT            default /data
    PORT                 front proxy port (default 8080)
    FRONT_PROXY_PYTHON   default: the Base rail interpreter
    HEALTH_TIMEOUT       seconds to wait for initial rail health (120)

Behaviour:
  * spawns all five rails, waits for each /health, then starts the
    front proxy (starts it anyway after HEALTH_TIMEOUT so aggregate
    /health can report which rail is down; Fly's check then fails
    honestly instead of the machine looking dead);
  * restarts any crashed subprocess (rails and proxy) with backoff
    1s -> 2s -> 5s -> 10s -> 30s cap, reset after 60s of uptime;
  * SIGTERM/SIGINT: terminates proxy + rails, waits 10s, then kills;
  * log capture with rotation caps (worker B item 4, Dec 25, 2026):
    each child's stdout+stderr is piped through a pump thread that
    prefixes lines with [<name>], truncates any single line at 8KiB,
    echoes to this process's stdout (Fly logs keep working) and, when
    LOG_TO_FILE=1 (default), appends to $LOG_DIR/<name>.log with
    size rotation: LOG_MAX_BYTES (default 2MiB) x LOG_BACKUP_COUNT
    (default 2) backups, so worst case 6 children x 2MiB x 3 files =
    ~36MiB on the /data volume, hard-capped. LOG_DIR defaults to
    $DATA_ROOT/logs. File logging is fail-open: an unwritable log dir
    disables the file copy, never the child. LOG_CAPTURE=0 restores
    plain inherited stdout (rollback switch). Rails run uvicorn with
    --no-access-log (the front proxy's access log is the single edge
    record; five duplicate rail access logs were pure volume).

Stdlib only, so it runs under any python3.12 in the image.
"""

import os
import signal
import subprocess
import sys
import threading

def _drop_privileges():
    if os.getuid()==0:
        try:
            os.setgroups([]); os.setgid(10001); os.setuid(10001)
        except OSError: pass
import time
import urllib.request

APP_ROOT = os.environ.get(
    "APP_ROOT", os.path.dirname(os.path.abspath(__file__)))
DATA_ROOT = os.environ.get("DATA_ROOT", "/data")
PROXY_PORT = int(os.environ.get("PORT", "8080"))
HEALTH_TIMEOUT = float(os.environ.get("HEALTH_TIMEOUT", "120"))

# Non-secret per-rail env copied verbatim from each rail's fly.toml
# [env] block on Dec 25, 2026. Public pay-to addresses are not secrets.
# NOTE: CARDANO_PAY_TO is also a Base-app Fly secret (front-door leg);
# the value here is the same public address from cardano/fly.toml and
# is only injected into the Cardano subprocess. The Base subprocess
# keeps the inherited secret value.
RAILS = {
    "base": {
        "port": 8081,
        "module": "server-v5:app",
        "host": "manteclaw-x402.fly.dev",
        "env": {"AWS_SCHEME_ENABLED": "1"},  # base fly.toml [env]
    },
    "solana": {
        "port": 8082,
        "module": "server-solana:app",
        "host": "manteclaw-x402-solana.fly.dev",
        "env": {},  # solana fly.toml [env] was only RECEIPTS_DIR
    },
    "xrpl": {
        "port": 8083,
        "module": "server-xrpl:app",
        "host": "manteclaw-x402-xrpl.fly.dev",
        "env": {  # xrpl/fly.toml [env]
            "XRPL_NETWORK": "xrpl:0",
            "XRPL_FACILITATOR_URL":
                "https://xrpl-facilitator-mainnet.t54.ai",
            "XRPL_RPC_URL": "https://xrplcluster.com/",
            "XRPL_PAY_TO": "rPHoEiC7muKnc6AcyLw2xCLysethtVfdcM",
            "XRPL_INCLUDE_RLUSD": "1",
            "XRPL_INCLUDE_USDC": "1",
        },
    },
    "cardano": {
        "port": 8084,
        "module": "server-cardano:app",
        "host": "manteclaw-x402-cardano.fly.dev",
        "env": {  # cardano/fly.toml [env]
            "CARDANO_NETWORK": "cardano:mainnet",
            "CARDANO_FACILITATOR_URL":
                "https://x402.mainnet.cardanofoundation.org",
            "CARDANO_PAY_TO":
                "addr1qy384tgja4s8fd63a27xwz8659w4m2pumpnjxt9apcctwzarm0t"
                "749upxqxxg9rg79679g4k8h728yty3mrqyq7p6tdsxar0eq",
            "CARDANO_INCLUDE_USDM": "1",
            "CARDANO_INCLUDE_USDCX": "1",
        },
    },
    "polygon": {
        "port": 8085,
        "module": "server-polygon:app",
        "host": "manteclaw-x402-polygon.fly.dev",
        "env": {  # polygon/fly.toml [env]
            "POLYGON_NETWORK": "eip155:137",
            "POLYGON_FACILITATOR_URL": "https://facilitator.payai.network",
            "POLYGON_FACILITATOR_FALLBACK_URL":
                "https://x402.polygon.technology",
            "POLYGON_PAY_TO": "0x63ab663eCdbd46c5E645C5160c04C154bb71cCfd",
        },
    },
}

BACKOFF = [1, 2, 5, 10, 30]
_shutting_down = False

# Log capture / rotation caps (see module docstring).
LOG_CAPTURE = os.environ.get("LOG_CAPTURE", "1") != "0"
LOG_TO_FILE = os.environ.get("LOG_TO_FILE", "1") != "0"
LOG_DIR = os.environ.get("LOG_DIR", os.path.join(DATA_ROOT, "logs"))
LOG_MAX_BYTES = max(1024, int(os.environ.get("LOG_MAX_BYTES",
                                             str(2 * 1024 * 1024))))
LOG_BACKUP_COUNT = max(0, int(os.environ.get("LOG_BACKUP_COUNT", "2")))
LOG_LINE_MAX = 8192
_stdout_lock = threading.Lock()


def log(msg):
    with _stdout_lock:
        print(f"[entrypoint] {msg}", flush=True)


class RotatingLogWriter:
    """Append-only line writer with size rotation and a hard cap:
    <name>.log plus <name>.log.1 .. <name>.log.<backups>. Fail-open:
    any OSError disables file logging for this writer."""

    def __init__(self, name, directory=LOG_DIR,
                 max_bytes=LOG_MAX_BYTES, backups=LOG_BACKUP_COUNT):
        self.path = os.path.join(directory, f"{name}.log")
        self.max_bytes = max_bytes
        self.backups = backups
        self._fh = None
        self._size = 0
        self._disabled = False
        try:
            os.makedirs(directory, exist_ok=True)
            self._open()
        except OSError:
            self._disabled = True

    def _open(self):
        self._fh = open(self.path, "ab")
        self._size = os.fstat(self._fh.fileno()).st_size

    def _rotate(self):
        if self._fh is not None:
            self._fh.close()
            self._fh = None
        if self.backups > 0:
            for i in range(self.backups - 1, 0, -1):
                src = f"{self.path}.{i}"
                if os.path.exists(src):
                    os.replace(src, f"{self.path}.{i + 1}")
            if os.path.exists(self.path):
                os.replace(self.path, f"{self.path}.1")
        elif os.path.exists(self.path):
            os.remove(self.path)
        self._open()

    def write(self, line):
        if self._disabled:
            return
        try:
            if self._size > 0 and self._size + len(line) > self.max_bytes:
                self._rotate()
            self._fh.write(line)
            self._fh.flush()
            self._size += len(line)
        except OSError:
            self._disabled = True
            try:
                if self._fh is not None:
                    self._fh.close()
            except OSError:
                pass
            self._fh = None


def _pump_child_output(name, stream):
    """Copy one child's stdout to ours (prefixed, line-capped) and to
    its rotating log file. Runs in a daemon thread per child spawn;
    ends on EOF when the child exits."""
    writer = RotatingLogWriter(name) if LOG_TO_FILE else None
    prefix = f"[{name}] ".encode()
    try:
        for raw in iter(stream.readline, b""):
            if len(raw) > LOG_LINE_MAX:
                raw = raw[:LOG_LINE_MAX] + b" ...[truncated]\n"
            if not raw.endswith(b"\n"):
                raw += b"\n"
            line = prefix + raw
            with _stdout_lock:
                try:
                    sys.stdout.buffer.write(line)
                    sys.stdout.buffer.flush()
                except (OSError, ValueError):
                    pass
            if writer is not None:
                writer.write(line)
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def rail_port(rail):
    return int(os.environ.get(f"RAIL_PORT_{rail.upper()}",
                              RAILS[rail]["port"]))


def rail_python(rail):
    return os.environ.get(f"RAIL_PYTHON_{rail.upper()}",
                          f"/opt/venvs/{rail}/bin/python")


def rail_dir(rail):
    return os.environ.get(f"RAIL_DIR_{rail.upper()}",
                          os.path.join(APP_ROOT, "rails", rail))


COMMON_ENV = {"PATH","HOME","LANG","LC_ALL","TZ","PYTHONUNBUFFERED","SSL_CERT_FILE","NO_PROXY","no_proxy","HTTP_PROXY","HTTPS_PROXY","http_proxy","https_proxy","RECEIPT_SIGNING_KEY","REGISTRY_URL","REGISTRY_SECRET","SIWX_SESSION_SECRET","SAMPLE_ENABLED","PUBLIC_BASE_URL","REGISTRY_RAIL","RECEIPTS_DIR","PORT"}
RAIL_ENV_ALLOW = {
 "base": COMMON_ENV | {"BUYER_FUNNEL_MEASURE","BUYER_CLAIM_ENABLED","BUYER_CLAIM_SECRET","BUYER_CLAIM_SAMPLE_CREDITS","BUYER_FUNNEL_DB","BUYER_FUNNEL_EXCLUDE_WALLETS","BUYER_FUNNEL_EXTRA_SAMPLES_LOCAL_OK","SAMPLE_AB_ENABLED","SAMPLE_AB_SALT","SAMPLE_AB_TREATMENT_CALLS_PER_DAY","SAMPLE_CALLS_PER_DAY","SURPLUS_API_KEY","CDP_API_KEY_ID","CDP_API_KEY_SECRET","OKX_API_KEY","OKX_SECRET_KEY","OKX_PASSPHRASE","OKX_BASE_URL","OKX_PAY_TO_ADDRESS","AIPAYGEN_GATEWAY_SECRETS","DAYDREAMS_AUTH_TOKEN","ALCHEMY_BASE_RPC","CARDANO_NETWORK","CARDANO_PAY_TO","AWS_SCHEME_ENABLED","AWS_MARKETPLACE_ISSUER","AWS_MARKETPLACE_AUDIENCE","AWS_MARKETPLACE_JWKS_FILE","AWS_QUOTE_TTL_SECONDS","DEXTER_FACILITATOR_ENABLED","EURC_ENABLED","OPENFACILITATOR_ENABLED","PERMIT2_ENABLED"},
 "solana": COMMON_ENV | {"SURPLUS_API_KEY","SOLANA_RPC_URL","EURC_ENABLED"},
 "xrpl": COMMON_ENV | {"BUYER_FUNNEL_MEASURE","BUYER_CLAIM_ENABLED","BUYER_CLAIM_SECRET","BUYER_CLAIM_SAMPLE_CREDITS","BUYER_FUNNEL_DB","BUYER_FUNNEL_EXCLUDE_WALLETS","BUYER_FUNNEL_EXTRA_SAMPLES_LOCAL_OK","SAMPLE_AB_ENABLED","SAMPLE_AB_SALT","SAMPLE_AB_TREATMENT_CALLS_PER_DAY","SAMPLE_CALLS_PER_DAY","SURPLUS_API_KEY","XRPL_NETWORK","XRPL_FACILITATOR_URL","XRPL_RPC_URL","XRPL_PAY_TO","XRPL_INCLUDE_RLUSD","XRPL_INCLUDE_USDC"},
 "cardano": COMMON_ENV | {"CARDANO_NETWORK","CARDANO_FACILITATOR_URL","CARDANO_PAY_TO","CARDANO_INCLUDE_USDM","CARDANO_INCLUDE_USDCX","KOIOS_BASE_URL"},
 "polygon": COMMON_ENV | {"CDP_API_KEY_ID","CDP_API_KEY_SECRET","PERMIT2_ENABLED","POLYGON_NETWORK","POLYGON_FACILITATOR_URL","POLYGON_FACILITATOR_FALLBACK_URL","POLYGON_PAY_TO"},
}
PROXY_ENV_ALLOW = COMMON_ENV | {k for k in os.environ if k.startswith("FRONT_PROXY_")} | {"FUNNEL_ENABLED","FUNNEL_LOG","FLY_APP_NAME","TRUST_FLY_CLIENT_IP","VOIDPAY_HMAC_SECRET_HEX","VOIDPAY_LISTING_ID","VOIDPAY_HEALTH_URL","VOIDPAY_KEY_VERSION","OFFER_SIGNING_KEY"}
def sanitized_env(allow=None):
    env = {k:v for k,v in os.environ.items() if allow is None or k in allow}
    # httpx builds a URL pattern from every NO_PROXY entry and raises
    # on bracketed IPv6 entries ("[::1]"), which crash-loops the XRPL
    # rail at import (Base/Solana sanitize this in-server; XRPL/
    # Cardano/Polygon do not). No-op on Fly, where NO_PROXY is unset.
    for var in ("NO_PROXY", "no_proxy"):
        if env.get(var):
            env[var] = ",".join(
                p.strip() for p in env[var].split(",")
                if p.strip() and "[" not in p and "]" not in p)
    return env


def rail_env(rail):
    cfg = RAILS[rail]
    env = sanitized_env(RAIL_ENV_ALLOW[rail])  # per-rail allowlist, fail-closed
    # Rail [env] values are defaults only: an explicitly set variable
    # (including "" or "0" kill-switches like XRPL_INCLUDE_RLUSD=0 or
    # AWS_SCHEME_ENABLED=) in the app env/secrets wins.
    for key, value in cfg["env"].items():
        env.setdefault(key, value)
    env["PUBLIC_BASE_URL"] = f"https://{cfg['host']}"
    env["REGISTRY_RAIL"] = rail
    env["RECEIPTS_DIR"] = os.path.join(DATA_ROOT, rail)
    env["PORT"] = str(rail_port(rail))
    # Uvicorn/FastAPI must not buffer logs into the void.
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


class Child:
    """One supervised subprocess (a rail, or the front proxy)."""

    def __init__(self, name, argv, cwd, env):
        self.name = name
        self.argv = argv
        self.cwd = cwd
        self.env = env
        self.proc = None
        self.started_at = 0.0
        self.failures = 0
        self.restart_at = 0.0

    def start(self):
        log(f"starting {self.name}: {' '.join(self.argv)} (cwd={self.cwd})")
        try:
            if LOG_CAPTURE:
                self.proc = subprocess.Popen(
                    self.argv, cwd=self.cwd, env=self.env,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, preexec_fn=_drop_privileges)
                threading.Thread(
                    target=_pump_child_output,
                    args=(self.name, self.proc.stdout),
                    name=f"log-{self.name}", daemon=True).start()
            else:
                self.proc = subprocess.Popen(self.argv, cwd=self.cwd,
                                             env=self.env, preexec_fn=_drop_privileges)
        except Exception as exc:
            log(f"{self.name} failed to spawn: {exc!r}")
            self.proc = None
            self._schedule_restart()
            return
        self.started_at = time.monotonic()

    def _schedule_restart(self):
        delay = BACKOFF[min(self.failures, len(BACKOFF) - 1)]
        self.failures += 1
        self.restart_at = time.monotonic() + delay
        log(f"{self.name} restart in {delay}s "
            f"(consecutive failures: {self.failures})")

    def poll(self):
        """Restart if exited (with backoff) or if a restart is due."""
        if _shutting_down:
            return
        if self.proc is None:
            if time.monotonic() >= self.restart_at:
                self.start()
            return
        rc = self.proc.poll()
        if rc is None:
            if time.monotonic() - self.started_at > 60:
                self.failures = 0
            return
        log(f"{self.name} exited rc={rc} after "
            f"{time.monotonic() - self.started_at:.1f}s")
        self.proc = None
        self._schedule_restart()

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()


def make_rail_child(rail):
    receipts_dir = os.path.join(DATA_ROOT, rail)
    try:
        os.makedirs(receipts_dir, exist_ok=True)
    except Exception as exc:
        log(f"WARNING: cannot create {receipts_dir}: {exc!r} "
            "(receipts.py will fall back to machine-local storage)")
    return Child(
        rail,
        [rail_python(rail), "-m", "uvicorn", RAILS[rail]["module"],
         "--host", "127.0.0.1", "--port", str(rail_port(rail)),
         # Edge access log lives on the front proxy; per-rail access
         # logs only multiply volume (rotation caps in module doc).
         "--no-access-log",
         "--log-level", os.environ.get("RAIL_LOG_LEVEL", "info")],
        cwd=rail_dir(rail),
        env=rail_env(rail),
    )


MCP_ENV_ALLOW = {"PATH","HOME","LANG","LC_ALL","TZ","PYTHONUNBUFFERED",
    "SSL_CERT_FILE","NO_PROXY","no_proxy","HTTP_PROXY","HTTPS_PROXY",
    "http_proxy","https_proxy","TASK_MARKER_SECRET"}

def fold_mcp_enabled():
    return os.environ.get("FOLD_MCP_ENABLED") == "1"

def mcp_port():
    return int(os.environ.get("MCP_PORT", "8086"))

def make_mcp_child():
    env = sanitized_env(MCP_ENV_ALLOW)  # allowlist, fail-closed
    env["PORT"] = str(mcp_port())
    env.setdefault("PYTHONUNBUFFERED", "1")
    python = os.environ.get("MCP_PYTHON", "/opt/venvs/mcp/bin/python")
    cwd = os.environ.get("MCP_DIR",
                         os.path.join(APP_ROOT, "services", "mcp-lite"))
    return Child("mcp-lite", [python, "server.py", "--http"],
                 cwd=cwd, env=env)

def make_proxy_child():
    env = sanitized_env(PROXY_ENV_ALLOW)
    # Proxy must agree with supervisor on fold state (fail-closed 503
    # for the MCP hostname when disabled, never fall through to Base).
    env["FOLD_MCP_ENABLED"] = "1" if fold_mcp_enabled() else "0"
    env["FRONT_PROXY_MCP_PORT"] = str(mcp_port())
    env["PORT"] = str(PROXY_PORT)
    env["FRONT_PROXY_RAIL_PORTS"] = ",".join(
        f"{rail}:{rail_port(rail)}" for rail in RAILS)
    env.setdefault("PYTHONUNBUFFERED", "1")
    python = os.environ.get("FRONT_PROXY_PYTHON") or rail_python("base")
    return Child(
        "front-proxy",
        [python, os.path.join(APP_ROOT, "front_proxy.py")],
        cwd=APP_ROOT,
        env=env,
    )


def rail_healthy(rail):
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{rail_port(rail)}/health")
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status == 200
    except Exception:
        return False


def main():
    if os.getuid()==0:
        for root,dirs,files in os.walk(DATA_ROOT):
            try: os.chown(root,10001,10001)
            except OSError: pass
            for f in files:
                try: os.chown(os.path.join(root,f),10001,10001)
                except OSError: pass
    global _shutting_down

    def _signal(signum, _frame):
        global _shutting_down
        _shutting_down = True
        log(f"signal {signum}: shutting down")

    signal.signal(signal.SIGTERM, _signal)
    signal.signal(signal.SIGINT, _signal)

    children = {rail: make_rail_child(rail) for rail in RAILS}
    if fold_mcp_enabled():
        children["mcp-lite"] = make_mcp_child()
        log("FOLD_MCP_ENABLED=1: MCP Lite child enabled on "
            f"127.0.0.1:{mcp_port()}")
    else:
        log("FOLD_MCP_ENABLED unset/0: MCP Lite child disabled "
            "(fail-closed default)")
    for child in children.values():
        child.start()

    # Wait for initial health before exposing the proxy port, but do
    # not wait forever: a rail that cannot boot should surface via
    # aggregate /health (503, per-rail detail), not a silent machine.
    deadline = time.monotonic() + HEALTH_TIMEOUT
    pending = set(RAILS)
    while pending and time.monotonic() < deadline and not _shutting_down:
        for rail in list(pending):
            if rail_healthy(rail):
                log(f"{rail} healthy on 127.0.0.1:{rail_port(rail)}")
                pending.discard(rail)
        for child in children.values():
            child.poll()
        if pending:
            time.sleep(0.5)
    if pending:
        log(f"WARNING: starting front proxy with rails not yet healthy: "
            f"{sorted(pending)} (supervisor keeps restarting them)")

    proxy = make_proxy_child()
    if not _shutting_down:
        proxy.start()
    children["front-proxy"] = proxy

    while not _shutting_down:
        for child in children.values():
            child.poll()
        time.sleep(0.5)

    for child in children.values():
        child.stop()
    deadline = time.monotonic() + 10
    for child in children.values():
        if child.proc is not None:
            try:
                child.proc.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                log(f"{child.name} did not stop in 10s; killing")
                child.proc.kill()
    log("shutdown complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
