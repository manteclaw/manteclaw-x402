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
  * SIGTERM/SIGINT: terminates proxy + rails, waits 10s, then kills.

Stdlib only, so it runs under any python3.12 in the image.
"""

import os
import signal
import subprocess
import sys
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


def log(msg):
    print(f"[entrypoint] {msg}", flush=True)


def rail_port(rail):
    return int(os.environ.get(f"RAIL_PORT_{rail.upper()}",
                              RAILS[rail]["port"]))


def rail_python(rail):
    return os.environ.get(f"RAIL_PYTHON_{rail.upper()}",
                          f"/opt/venvs/{rail}/bin/python")


def rail_dir(rail):
    return os.environ.get(f"RAIL_DIR_{rail.upper()}",
                          os.path.join(APP_ROOT, "rails", rail))


def sanitized_env():
    env = dict(os.environ)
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
    env = sanitized_env()  # Fly secrets pass through to every rail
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
            self.proc = subprocess.Popen(self.argv, cwd=self.cwd,
                                         env=self.env)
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
         "--host", "127.0.0.1", "--port", str(rail_port(rail))],
        cwd=rail_dir(rail),
        env=rail_env(rail),
    )


def make_proxy_child():
    env = sanitized_env()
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
    global _shutting_down

    def _signal(signum, _frame):
        global _shutting_down
        _shutting_down = True
        log(f"signal {signum}: shutting down")

    signal.signal(signal.SIGTERM, _signal)
    signal.signal(signal.SIGINT, _signal)

    children = {rail: make_rail_child(rail) for rail in RAILS}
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
