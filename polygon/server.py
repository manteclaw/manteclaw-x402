#!/usr/bin/env python3
"""fly-replay stub for a legacy per-rail x402 app (Dec 25, 2026).

After consolidation all five rails run in the manteclaw-x402 app, but
*.fly.dev hostnames belong to their app and cannot move. So each legacy
app (manteclaw-x402-solana / -xrpl / -cardano / -polygon) is redeployed
with this tiny image: every request gets a `fly-replay` header and Fly
replays it into manteclaw-x402, preserving method, path, query, headers
(including the original Host, which the consolidated front proxy routes
on) and body. Payment headers pass through untouched because Fly, not
this process, carries the request.

The machine autostops when idle (see fly.toml: auto_stop_machines =
"stop", min_machines_running = 0, no health checks — a check would
keep/wake it). A stopped machine bills rootfs only; first request
after idle pays a ~1-3s cold start, acceptable for the non-Base rails.

GET /healthz is answered locally (never replayed) so the stub itself
can be probed without waking the consolidated app. Nothing else is
served locally — in particular there is no upstream fetch here, so
this process can never become a second, divergent proxy path.

Env: PORT (default 8080), REPLAY_APP (default manteclaw-x402).
Stdlib only.
"""

import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPLAY_APP = os.environ.get("REPLAY_APP", "manteclaw-x402")
PORT = int(os.environ.get("PORT", "8080"))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _handle(self):
        if self.path.split("?", 1)[0] == "/healthz":
            body = b'{"status":"ok","service":"fly-replay-stub",' \
                   b'"replay_app":"' + REPLAY_APP.encode() + b'"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return
        # Drain any request body so the connection stays well-formed;
        # Fly replays the original request, not what we read here.
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 0:
            # Drain at most 1MiB; Fly replays the original request,
            # this only keeps the stub connection well-formed.
            self.rfile.read(min(length, 1048576))
        body = b"replaying to " + REPLAY_APP.encode()
        self.send_response(200)
        self.send_header("fly-replay", f"app={REPLAY_APP}")
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_PATCH = _handle
    do_DELETE = _handle
    do_HEAD = _handle
    do_OPTIONS = _handle

    def log_message(self, fmt, *args):
        pass  # Fly request logs already cover this; keep stdout clean


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
