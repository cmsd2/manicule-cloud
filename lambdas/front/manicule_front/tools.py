"""The tools: lean_check, lean_verify and lean_search run on the instance;
lean_status answers from the EC2 API and the server's health."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from . import telemetry
from .embedder import EmbedError, QueryEmbedder
from .instance import InstanceControl
from .maxima import MaximaTools
from .maxima import Refused as MaximaRefused
from .maxima import ServiceError as MaximaServiceError

# Outcomes that mean the service let the caller down, not the Lean code
SERVICE_FAILURES = {"not_ready", "failed", "unreachable", "starting", "error"}

SEARCH_FRAGMENT = re.compile(r"^[A-Za-z0-9_.']{1,64}$")

CHECK_TIMEOUT = 75.0


def text_result(result: Any, is_error: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=1)}]}
    if isinstance(result, dict):
        out["structuredContent"] = result
    if is_error:
        out["isError"] = True
    return out


def error_result(message: str, **extra: Any) -> dict[str, Any]:
    return text_result({"error": message, **extra}, is_error=True)


def search_problem(arguments: dict[str, Any]) -> str | None:
    """Why lean_search's arguments are unusable, or None."""
    query = arguments.get("query")
    if query is not None and (not isinstance(query, str) or not 1 <= len(query) <= 500):
        return "query must be a string of 1 to 500 characters"
    statements = arguments.get("statements")
    if statements is not None:
        if query is not None:
            return "give query or statements, not both"
        if not isinstance(statements, list) or not 1 <= len(statements) <= 10:
            return "statements must be a list of 1 to 10 strings"
        if not all(isinstance(s, str) and 1 <= len(s) <= 500 for s in statements):
            return "each statement must be a string of 1 to 500 characters"
    queries = arguments.get("queries")
    if queries is None and (query is not None or statements is not None):
        queries = []
    elif not isinstance(queries, list) or not 1 <= len(queries) <= 10:
        return "queries must be a list of 1 to 10 queries (or give query)"
    for query in queries:
        if not isinstance(query, list) or not 1 <= len(query) <= 4:
            return "each query must be a list of 1 to 4 fragments"
        for fragment in query:
            if not isinstance(fragment, str) or not SEARCH_FRAGMENT.match(fragment):
                return f"fragments use only letters, digits, _ . and ': {fragment!r}"
    limit = arguments.get("limit", 25)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        return "limit must be a whole number from 1 to 100"
    return None


NOT_CONFIGURED = (
    "Semantic search isn't configured for this deployment (its owner hasn't set openaiKeyParameter); "
    "search by name fragments with queries"
)


class LeanTools:
    def __init__(self, control: InstanceControl, embedder: QueryEmbedder | None = None) -> None:
        self.control = control
        self.embedder = embedder
        self.maxima = MaximaTools(control)

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        began = time.monotonic()
        self.control.record_activity()
        sizes = {key: len(value.encode()) for key, value in arguments.items() if isinstance(value, str)}
        try:
            result, outcome, state = self.dispatch(name, arguments)
        except Exception as err:
            telemetry.emit(
                "tool_call",
                {"ServiceFailures": 1},
                tool=name,
                outcome="error",
                error=repr(err),
                duration_ms=round((time.monotonic() - began) * 1000),
                input_bytes=sizes,
            )
            raise
        content = result.get("structuredContent", {})
        telemetry.emit(
            "tool_call",
            {"ServiceFailures": int(outcome in SERVICE_FAILURES)},
            tool=name,
            outcome=outcome,
            state=state,
            duration_ms=round((time.monotonic() - began) * 1000),
            wait_ms=self.wait_ms,
            input_bytes=sizes,
            lean_ok=content.get("ok"),
            verified=content.get("verified"),
            reason=content.get("reason"),
            detail=content.get("error") if result.get("isError") else None,
        )
        return result

    def dispatch(self, name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], str, str | None]:
        self.wait_ms: int | None = None
        if name == "lean_status":
            result = self.status(arguments.get("start", True) is not False)
            state = result["structuredContent"].get("state")
            # A service that reports itself failed is a failure even here
            return result, "failed" if state == "failed" else "status", state
        if name == "lean_check":
            if not isinstance(arguments.get("code"), str):
                return error_result("code must be a string"), "refused", None
            body = {"code": arguments["code"], "full_mathlib": bool(arguments.get("full_mathlib"))}
            return self.run("/check", body)
        if name == "lean_verify":
            if not isinstance(arguments.get("statement"), str) or not isinstance(arguments.get("proof"), str):
                return error_result("statement and proof must be strings"), "refused", None
            body = {
                "statement": arguments["statement"],
                "proof": arguments["proof"],
                "full_mathlib": bool(arguments.get("full_mathlib")),
            }
            return self.run("/verify", body)
        if name in ("maxima_evaluate", "maxima_docs", "maxima_packages"):
            return self.run_maxima(name, arguments)
        if name == "lean_search":
            problem = search_problem(arguments)
            if problem:
                return error_result(problem), "refused", None
            return self.search(arguments)
        return error_result(f"Unknown tool: {name}"), "refused", None

    def search(self, arguments: dict[str, Any]) -> tuple[dict[str, Any], str, str | None]:
        body: dict[str, Any] = {"limit": arguments.get("limit", 25)}
        if "queries" in arguments:
            body["queries"] = arguments["queries"]
        semantic_error = None
        if "query" in arguments or "statements" in arguments:
            if self.embedder is None or not self.embedder.enabled:
                return error_result(NOT_CONFIGURED), "refused", None
            try:
                if "query" in arguments:
                    body["vector"] = self.embedder.embed(arguments["query"])
                else:
                    body["vectors"] = self.embedder.embed_many(arguments["statements"])
            except EmbedError as err:
                if "queries" not in arguments:
                    return error_result(f"Couldn't embed the query: {err}"), "unreachable", None
                semantic_error = f"Couldn't embed the query, so only name matches are shown: {err}"
        result, outcome, state = self.run("/search", body)
        if semantic_error and not result.get("isError"):
            result = text_result({**result["structuredContent"], "semantic_error": semantic_error})
        return result, outcome, state

    def run_maxima(self, name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], str, str | None]:
        waited = time.monotonic()
        try:
            if name == "maxima_evaluate":
                result = self.maxima.evaluate(arguments)
            elif name == "maxima_docs":
                result = self.maxima.docs(arguments)
            else:
                result = self.maxima.packages(arguments)
        except MaximaRefused as err:
            return error_result(str(err)), "refused", None
        except MaximaServiceError as err:
            outcome = {"timeout": "not_ready", None: "unreachable", "off": "refused"}.get(err.state, err.state)
            extra = {"state": err.state} if err.state else {}
            return error_result(str(err), **extra), outcome or "unreachable", err.state
        finally:
            self.wait_ms = round((time.monotonic() - waited) * 1000)
        return text_result(result), "answered", "ready"

    def status(self, start: bool) -> dict[str, Any]:
        result = self.lean_status(start)
        result_body = dict(result["structuredContent"])
        # Maxima's own readiness: it doesn't wait for Lean's imports
        result_body["maxima"] = self.maxima.state(start=False)
        return text_result(result_body)

    def lean_status(self, start: bool) -> dict[str, Any]:
        state = self.control.state()
        if state == "stopped":
            if start:
                self.control.start()
                return text_result({"state": "starting", "detail": "Started the instance"})
            return text_result({"state": "stopped"})
        if state == "pending":
            return text_result({"state": "starting"})
        if state == "stopping":
            return text_result({"state": "stopping", "detail": "The instance is stopping; call again to start it"})
        if state == "running":
            body = self.control.health_body() or {}
            health = body.get("state")
            if health == "failed":
                return text_result({"state": "failed", "detail": body.get("error") or "no reason given"})
            if health == "ready":
                return text_result(
                    {
                        "state": "ready",
                        "search": body.get("search", "unavailable"),
                        "semantic_search": body.get("semantic", {"state": "off"}),
                    }
                )
            return text_result({"state": health if health == "installing" else "starting"})
        return text_result({"state": state})

    def run(self, path: str, body: dict[str, Any]) -> tuple[dict[str, Any], str, str | None]:
        waited = time.monotonic()
        readiness = self.control.ensure_ready()
        self.wait_ms = round((time.monotonic() - waited) * 1000)
        if readiness.state != "ready":
            outcome = {"timeout": "not_ready"}.get(readiness.state, readiness.state)
            return error_result(readiness.detail, state=readiness.state), outcome, readiness.state
        reply = self.control.forward("POST", path, body, timeout=CHECK_TIMEOUT)
        status = reply.get("status")
        if status == 200:
            return text_result(reply["body"]), "answered", "ready"
        if status == 503:
            state = (reply.get("body") or {}).get("state")
            if state == "indexing":
                message = (
                    "The search index is being built, which takes about 10 minutes after an install; try again later"
                )
                return error_result(message, state="indexing"), "indexing", "ready"
            if state == "failed":
                return (
                    error_result(reply["body"].get("error", "The service failed"), state="failed"),
                    "failed",
                    "failed",
                )
            return (
                error_result("The Lean service is starting; try again shortly", state="starting"),
                "starting",
                "starting",
            )
        if status == 400:
            return error_result(reply.get("body", {}).get("error", "The request was refused")), "refused", "ready"
        message = f"Couldn't reach the Lean service: {reply.get('error') or reply.get('body')}"
        return error_result(message), "unreachable", None
