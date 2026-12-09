"""The instance's HTTP server: GET /health, POST /check, POST /verify.

Reachable only from the forwarder Lambda (the instance's security group).
One REPL for the default imports, started at boot once their files are in
memory; one for all of Mathlib, started on first use.  Every request
touches the activity file the idle timer reads.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import checks, paths
from .repl import Repl, ReplError

log = logging.getLogger("lean_server")


class Service:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.default = Repl(
            [paths.FAST + paths.REPL],
            paths.header(paths.DEFAULT_IMPORTS),
            lambda: paths.child_env(paths.FAST),
            import_timeout=300.0,
        )
        self.full = Repl(
            [paths.REPL], paths.header(paths.FULL_IMPORTS), lambda: paths.child_env(""), import_timeout=900.0
        )
        self.error: str | None = None
        self.failed_at = 0.0

    # -- state ---------------------------------------------------------

    def configured_version(self) -> str | None:
        try:
            with open(paths.CONFIG) as f:
                return json.load(f).get("version")
        except (OSError, ValueError):
            return None

    def state(self) -> str:
        try:
            installed = paths.read(paths.INSTALLED)
        except OSError:
            return "installing"
        if installed != self.configured_version():
            return "installing"
        if os.path.exists(f"{paths.FAST}/.failed"):
            return "failed"
        if not os.path.exists(f"{paths.FAST}/.ready"):
            return "unpacking"
        if self.error:
            return "failed"
        return "ready" if self.default.alive else "starting"

    def warm(self) -> None:
        """Start the default REPL as soon as its files are in memory."""
        while True:
            state = self.state()
            if state in ("starting",):
                with self.lock:
                    if not self.default.alive:
                        try:
                            self.default.start()
                            self.error = None
                            log.info("Default imports ready in %.1f s", self.default.import_s)
                        except ReplError as err:
                            self.error = str(err)
                            self.failed_at = time.monotonic()
                            log.error("Starting the REPL failed: %s", err)
            elif self.error and time.monotonic() - self.failed_at > 60:
                # Try again a minute after a failed start
                self.error = None
            time.sleep(1 if state != "ready" else 5)

    # -- requests ------------------------------------------------------

    def run_check(self, body: dict[str, Any]) -> dict[str, Any]:
        repl = self.full if body.get("full_mathlib") else self.default
        with self.lock:
            return checks.check(lambda cmd, timeout, env: repl.run(cmd, timeout, env), body.get("code"))

    def run_verify(self, body: dict[str, Any]) -> dict[str, Any]:
        repl = self.full if body.get("full_mathlib") else self.default
        with self.lock:
            return checks.verify(
                lambda cmd, timeout, env: repl.run(cmd, timeout, env), body.get("statement"), body.get("proof")
            )


def touch_activity() -> None:
    try:
        with open(paths.ACTIVITY, "a"):
            pass
        os.utime(paths.ACTIVITY)
    except OSError as err:
        log.warning("Couldn't record activity: %s", err)


def make_handler(service: Service) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def reply(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            touch_activity()
            if self.path == "/health":
                self.reply(
                    200, {"state": service.state(), "version": service.configured_version(), "error": service.error}
                )
            else:
                self.reply(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            touch_activity()
            length = int(self.headers.get("Content-Length") or 0)
            if length > 4 * checks.MAX_INPUT:
                return self.reply(413, {"error": "request too large"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self.reply(400, {"error": "the body isn't JSON"})
            if self.path not in ("/check", "/verify"):
                return self.reply(404, {"error": "not found"})
            state = service.state()
            if state != "ready" and not (state == "starting" and body.get("full_mathlib")):
                return self.reply(503, {"error": f"the service is {state}", "state": state})
            try:
                if self.path == "/check":
                    result = service.run_check(body)
                else:
                    result = service.run_verify(body)
            except checks.Refused as err:
                return self.reply(400, {"error": str(err)})
            self.reply(200, result)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            log.info("%s %s", self.address_string(), format % args)

    return Handler


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    service = Service()
    threading.Thread(target=service.warm, daemon=True).start()
    port = int(os.environ.get("MANICULE_PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(service))
    log.info("Listening on port %d", port)
    server.serve_forever()
