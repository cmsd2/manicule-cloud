"""The instance's HTTP server: GET /health, POST /check, /verify and /search.

Reachable only from the forwarder Lambda (the instance's security group).
One REPL for the default imports, started at boot once their files are in
memory; one for all of Mathlib, started on first use.  /search reads the
name index (search.py) and doesn't wait for the REPLs.  Every request
touches the activity file the idle timer reads.
"""

from __future__ import annotations

import faulthandler
import json
import logging
import os
import signal
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import checks, paths, search, semantic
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
        self.semantic = semantic.Semantic()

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
            try:
                self.semantic.refresh()
            except Exception as err:  # never let semantic search stop the REPL's warming
                log.error("Loading semantic search's vectors failed: %r", err)
            time.sleep(1 if state != "ready" else 5)

    def maxima_state(self) -> str:
        """off, installing, failed or installed, from install-maxima.sh's
        files.  installed means aximar-mcp has an installation to serve;
        the front pings it to know it's up."""
        try:
            with open(paths.CONFIG) as f:
                enabled = (json.load(f).get("maxima") or {}).get("enabled", False)
        except (OSError, ValueError):
            enabled = False
        if not enabled:
            return "off"
        if os.path.exists(f"{paths.MAXIMA}/current/.installed"):
            return "installed"
        if os.path.exists(f"{paths.MAXIMA}/.failed") and not os.path.exists(f"{paths.MAXIMA}/.installing"):
            return "failed"
        return "installing"

    def search_state(self) -> str:
        """ready, building, or unavailable (not built for this version)."""
        try:
            built = paths.read(paths.INDEX_VERSION)
        except OSError:
            built = None
        if built == self.configured_version() and os.path.exists(paths.INDEX):
            return "ready"
        return "building" if os.path.exists(paths.INDEX_BUILDING) else "unavailable"

    # -- requests ------------------------------------------------------

    def run_search(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if self.state() == "installing":
            return 503, {"error": "the service is installing", "state": "installing"}
        index_state = self.search_state()
        if index_state == "building":
            return 503, {"error": "the search index is being built", "state": "indexing"}
        if index_state != "ready":
            return 503, {"error": "the search index isn't built; see the instance's index log", "state": "failed"}
        vector_text = body.get("vector")
        vector_texts = body.get("vectors")
        semantic_given = vector_text is not None or vector_texts is not None
        try:
            queries, limit = search.parse(body, optional=semantic_given)
        except search.Refused as err:
            return 400, {"error": str(err)}
        rows = search.Index(paths.INDEX).rows(queries, limit) if queries else []
        result: dict[str, Any] = {}
        if queries:
            result["results"] = [[f"{n} : {search.shorten(s)}" for n, s in hits] for hits in rows]
        if semantic_given and not semantic.enabled():
            return 400, {"error": "semantic search isn't configured for this deployment"}
        if semantic_given:
            # Say so when semantic matches are missing or partial: an empty
            # list mustn't read as "nothing in Mathlib says this"
            if not self.semantic.loaded:
                result["semantic_error"] = (
                    "Semantic search is still loading its vectors (a few seconds after the service starts); "
                    "only name matches are shown"
                )
            elif self.semantic.coverage() < 1:
                result["semantic_coverage"] = round(self.semantic.coverage(), 4)
        if vector_text is not None:
            vector = semantic.decode_vector(vector_text)
            if vector is None:
                return 400, {"error": "vector must be base64 of 512 float32 values"}
            result["matches"] = semantic.merge(rows, self.semantic.nearest(vector, 4 * limit), limit)
        if vector_texts is not None:
            if not isinstance(vector_texts, list) or not 1 <= len(vector_texts) <= 10:
                return 400, {"error": "vectors must be a list of 1 to 10 vectors"}
            vectors = [semantic.decode_vector(v) for v in vector_texts]
            if any(v is None for v in vectors):
                return 400, {"error": "each vector must be base64 of 512 float32 values"}
            result["matches_by_statement"] = [
                semantic.merge(rows, self.semantic.nearest(v, 4 * limit), limit) for v in vectors
            ]
        semantic.spool({"searched": self.semantic.missing([n for hits in rows for n, _ in hits])})
        return 200, result

    def run_check(self, body: dict[str, Any]) -> dict[str, Any]:
        repl = self.full if body.get("full_mathlib") else self.default
        with self.lock:
            return checks.check(lambda cmd, timeout, env: repl.run(cmd, timeout, env), body.get("code"))

    def run_verify(self, body: dict[str, Any]) -> dict[str, Any]:
        repl = self.full if body.get("full_mathlib") else self.default
        used: list[str] | None = [] if semantic.enabled() else None
        with self.lock:
            result = checks.verify(
                lambda cmd, timeout, env: repl.run(cmd, timeout, env), body.get("statement"), body.get("proof"), used
            )
        if used:
            semantic.spool({"used": used})
        return result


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
                    200,
                    {
                        "state": service.state(),
                        "version": service.configured_version(),
                        "error": service.error,
                        "search": service.search_state(),
                        "semantic": service.semantic.status(),
                        "maxima": service.maxima_state(),
                    },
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
            if self.path == "/search":
                # No lock: answers while a check runs
                return self.reply(*service.run_search(body))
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
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # A crash writes every thread's stack to the log, and `kill -USR1`
    # writes them from a running (or stuck) server
    faulthandler.enable(all_threads=True)
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    log.info("SQLite %s", sqlite3.sqlite_version)
    service = Service()
    threading.Thread(target=service.warm, daemon=True).start()
    port = int(os.environ.get("MANICULE_PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(service))
    log.info("Listening on port %d", port)
    server.serve_forever()
