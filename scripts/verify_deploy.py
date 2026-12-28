#!/usr/bin/env python3
"""Post-deploy verification for the consolidated manteclaw-x402 app.

Checks (all read-only, no payment, no spend):
  * aggregate /health: 5/5 rails healthy
  * per-rail paid_endpoints parity (default total 1,143)
  * MANIFEST SIZE BUDGET: /.well-known/x402 and /openapi.json on every
    rail host must be <= 900,000 bytes (900 KB). Anything larger prints
    an ALERT line and fails the run (exit 1) -- discovery clients cap
    manifest reads near 1 MiB, so growth past 900 KB must be caught at
    deploy time, not by a venue rejecting the manifest.
  * unpaid call to a paid endpoint answers 402 (Base gas-tracker)
  * ToolIndex backlink present in /catalog page source (every rail)
  * manifest edge cache: second fetch is x-cache HIT (warning only --
    a query-string or no-store upstream legitimately bypasses)

Usage: python3 scripts/verify_deploy.py [--budget-bytes 900000]
       [--expected-total 1143]
Exit 0 = all hard checks pass; 1 = a hard check failed / ALERT.
"""
import argparse
import json
import sys
import urllib.error
import urllib.request

RAILS = {
    "base": "manteclaw-x402.fly.dev",
    "solana": "manteclaw-x402-solana.fly.dev",
    "xrpl": "manteclaw-x402-xrpl.fly.dev",
    "cardano": "manteclaw-x402-cardano.fly.dev",
    "polygon": "manteclaw-x402-polygon.fly.dev",
}
BACKLINK = (b'<a href="https://toolindex.net/tools/manteclaw-x402-api'
            b'?ref=badge" rel="nofollow">Listed on Tool Index</a>')


def fetch(host, path):
    req = urllib.request.Request(
        f"https://{host}{path}",
        headers={"Accept-Encoding": "identity",
                 "User-Agent": "manteclaw-verify-deploy"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget-bytes", type=int, default=900_000)
    ap.add_argument("--expected-total", type=int, default=1143)
    args = ap.parse_args()
    failures = []

    status, _, body = fetch(RAILS["base"], "/health")
    health = json.loads(body) if status == 200 else {}
    ok = health.get("healthy_rails") == 5 and health.get("total_rails") == 5
    print(f"health aggregate: {status} "
          f"{health.get('healthy_rails')}/{health.get('total_rails')} "
          f"{'OK' if ok else 'FAIL'}")
    if not ok:
        failures.append("aggregate health not 5/5")

    total = 0
    for rail, host in RAILS.items():
        status, _, body = fetch(host, "/health")
        try:
            paid = json.loads(body).get("paid_endpoints")
        except Exception:
            paid = None
        # Legacy-host /health is the aggregate on some stubs; fall back
        # to the aggregate per-rail counts.
        if not isinstance(paid, int):
            paid = (health.get("rails", {}).get(rail, {})
                    .get("paid_endpoints"))
        print(f"  {rail}: paid_endpoints={paid}")
        if isinstance(paid, int):
            total += paid
        else:
            failures.append(f"{rail} paid_endpoints unreadable")
    print(f"parity total: {total} (expected {args.expected_total}) "
          f"{'OK' if total == args.expected_total else 'FAIL'}")
    if total != args.expected_total:
        failures.append(f"parity {total} != {args.expected_total}")

    for rail, host in RAILS.items():
        for path in ("/.well-known/x402", "/openapi.json"):
            status, headers, body = fetch(host, path)
            size = len(body)
            over = size > args.budget_bytes
            print(f"  {rail} {path}: {status} {size} bytes "
                  f"x-cache={headers.get('x-cache', '-')}"
                  f"{'  ALERT: manifest over 900KB budget!' if over else ''}")
            if status != 200:
                failures.append(f"{rail} {path} status {status}")
            if over:
                failures.append(
                    f"ALERT {rail} {path} {size} > {args.budget_bytes} bytes")
        # second manifest fetch should hit the edge cache
        _, headers, _ = fetch(host, "/.well-known/x402")
        hit = headers.get("x-cache") == "HIT"
        print(f"  {rail} manifest cache second fetch: "
              f"{headers.get('x-cache', '-')} {'OK' if hit else 'WARN'}")

    status, _, _ = fetch(RAILS["base"], "/defi/gas-tracker")
    print(f"unpaid paid-endpoint: {status} "
          f"{'OK' if status == 402 else 'FAIL'}")
    if status != 402:
        failures.append(f"unpaid call status {status} != 402")

    for rail, host in RAILS.items():
        status, _, body = fetch(host, "/catalog")
        present = BACKLINK in body
        print(f"  {rail} catalog ToolIndex backlink: "
              f"{'OK' if present else 'FAIL'} ({status}, {len(body)} bytes)")
        if not present:
            failures.append(f"{rail} catalog missing ToolIndex backlink")

    if failures:
        print("VERIFY FAILED:")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("VERIFY OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
