"""The Maxima tools: maxima_evaluate, maxima_docs and maxima_packages.

They call aximar-mcp on the instance (port 8081, stateless HTTP) through the
forwarder, as JSON-RPC, and reshape its results into this service's shapes.
Maxima has its own readiness, read from the Lean server's /health (which
reports Maxima's install state) and then a ping to aximar-mcp: a Maxima
call never waits for Lean's imports.  The note is the notebook: every call
replays the cells a result depends on, and aximar-mcp's cache of warm
sessions makes appending a cell cheap.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

from .instance import InstanceControl

MAX_CELLS = 200
MAX_CODE = 64 * 1024
MAX_PLOT = 2 * 1024 * 1024
WAIT_BUDGET = 90.0
CALL_TIMEOUT = 85.0


def enabled() -> bool:
    return os.environ.get("MAXIMA", "on") == "on"


def installed_packages() -> list[str]:
    return [p for p in os.environ.get("MAXIMA_PACKAGES", "").split(",") if p]


class Refused(ValueError):
    """Arguments the service won't run; the message is for the caller."""


class ServiceError(Exception):
    def __init__(self, state: str | None, message: str) -> None:
        super().__init__(message)
        self.state = state


@dataclass
class Readiness:
    state: str
    detail: str = ""


def cells_problem(cells: Any) -> str | None:
    """Why maxima_evaluate's cells are unusable, or None."""
    if not isinstance(cells, list) or not 1 <= len(cells) <= MAX_CELLS:
        return f"cells must be a list of 1 to {MAX_CELLS} cells"
    ids = set()
    size = 0
    for cell in cells:
        if not isinstance(cell, dict) or set(cell) - {"id", "code"}:
            return "each cell is an object with an id and code"
        if not isinstance(cell.get("id"), str) or not 1 <= len(cell["id"]) <= 100:
            return "each cell's id must be a string of 1 to 100 characters"
        if not isinstance(cell.get("code"), str):
            return "each cell's code must be a string"
        if cell["id"] in ids:
            return f"cell ids must be unique: {cell['id']!r} appears twice"
        ids.add(cell["id"])
        size += len(cell["code"].encode())
    if size > MAX_CODE:
        return f"the cells' code must be at most {MAX_CODE // 1024} KB in all"
    return None


def unwrap(value: Any) -> Any:
    """aximar-mcp's lists come as {"results": [...]} (and, for no matches, a
    message); keep the list."""
    if isinstance(value, dict) and "results" in value:
        return value["results"]
    return value


def reshape(result: dict[str, Any]) -> dict[str, Any]:
    """aximar-mcp's evaluate_cells result in this service's shape."""
    out: dict[str, Any] = {
        "id": result.get("cell_id"),
        "ok": not result.get("is_error"),
        "text": result.get("text_plain") or result.get("text_output") or "",
    }
    if result.get("latex"):
        out["latex"] = result["latex"]
    if result.get("text_output") and result.get("text_output") != out["text"]:
        out["output"] = result["text_output"]
    if result.get("is_error"):
        out["error"] = result.get("error") or result.get("text_output") or "the cell failed"
    plot = None
    if result.get("plot_data"):
        try:
            plot = {"plotly": json.loads(result["plot_data"])}
        except ValueError:
            plot = {"plotly_text": result["plot_data"]}
    elif result.get("plot_svg"):
        plot = {"svg": result["plot_svg"]}
    elif result.get("image_png"):
        plot = {"png": result["image_png"]}
    if plot is not None:
        if len(json.dumps(plot)) > MAX_PLOT:
            out["plot_error"] = f"The plot is over {MAX_PLOT // 2**20} MB and was left out"
        else:
            out["plot"] = plot
    if "duration_ms" in result:
        out["elapsed_s"] = round(result["duration_ms"] / 1000, 3)
    out["reused_cells"] = result.get("reused_cells", 0)
    return out


class MaximaTools:
    def __init__(self, control: InstanceControl) -> None:
        self.control = control

    # -- talking to aximar-mcp ------------------------------------------

    def rpc(self, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0) -> dict[str, Any]:
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
        if params is not None:
            message["params"] = params
        reply = self.control.forward("POST", "/mcp", message, timeout=timeout)
        body = reply.get("body")
        if reply.get("status") != 200 or not isinstance(body, dict):
            raise ServiceError(None, f"Couldn't reach Maxima's server: {reply.get('error') or body}")
        if "error" in body:
            raise ServiceError(None, f"Maxima's server refused the call: {body['error'].get('message')}")
        return body.get("result") or {}

    def call(self, tool: str, arguments: dict[str, Any], timeout: float = CALL_TIMEOUT) -> Any:
        """A tool's result: its text parsed as JSON when it is JSON."""
        result = self.rpc("tools/call", {"name": tool, "arguments": arguments}, timeout)
        text = "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
        if result.get("isError"):
            raise Refused(text or f"{tool} failed")
        try:
            return json.loads(text)
        except ValueError:
            return text

    def ping(self) -> bool:
        try:
            self.rpc("ping", timeout=3.0)
            return True
        except ServiceError:
            return False

    # -- readiness ------------------------------------------------------

    def state(self, start: bool) -> str:
        """For lean_status: off, stopped, starting, installing, failed or ready."""
        if not enabled():
            return "off"
        ec2 = self.control.state()
        if ec2 != "running":
            return "starting" if ec2 == "pending" else ec2
        body = self.control.health_body() or {}
        maxima = body.get("maxima")
        if maxima in ("off", "installing", "failed"):
            return maxima
        if maxima == "installed":
            return "ready" if self.ping() else "starting"
        return "starting"

    def ensure_ready(self, budget: float = WAIT_BUDGET) -> Readiness:
        """Start the instance if needed and wait until Maxima answers; Lean
        needn't be ready."""
        if not enabled():
            return Readiness("off", "Maxima is off in this deployment")
        control = self.control
        deadline = control.clock() + budget
        started = False
        while True:
            ec2 = control.state()
            if ec2 == "stopped" and not started:
                control.start()
                started = True
            elif ec2 == "running":
                body = control.health_body() or {}
                maxima = body.get("maxima")
                if maxima == "installing":
                    return Readiness(
                        "installing", "Maxima is being installed, which takes about 10 minutes. Try again later."
                    )
                if maxima == "failed":
                    return Readiness("failed", "Maxima's installation failed; the deployment's owner is alerted")
                if maxima == "off":
                    return Readiness("off", "Maxima is off in this deployment")
                if maxima == "installed" and self.ping():
                    return Readiness("ready")
            elif ec2 in ("shutting-down", "terminated"):
                return Readiness("failed", f"The instance is {ec2}.")
            if control.clock() >= deadline:
                return Readiness(
                    "timeout",
                    f"Maxima didn't become ready within {budget:g} s (the instance is {ec2}). Try again shortly.",
                )
            control.sleep(1.0)

    # -- the tools ------------------------------------------------------

    def ready_or_raise(self) -> None:
        readiness = self.ensure_ready()
        if readiness.state != "ready":
            raise ServiceError(readiness.state, readiness.detail)

    def evaluate(self, arguments: dict[str, Any]) -> dict[str, Any]:
        problem = cells_problem(arguments.get("cells"))
        if problem:
            raise Refused(problem)
        self.ready_or_raise()
        result = self.call("evaluate_cells", {"cells": arguments["cells"]})
        if not isinstance(result, dict):
            raise ServiceError(None, f"Maxima's server answered unexpectedly: {str(result)[:200]}")
        return reshape(result)

    def docs(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query, function = arguments.get("query"), arguments.get("function")
        if (query is None) == (function is None):
            raise Refused("give query or function, not both")
        value = query if query is not None else function
        if not isinstance(value, str) or not 1 <= len(value) <= 200:
            raise Refused("query and function are strings of 1 to 200 characters")
        self.ready_or_raise()
        if query is not None:
            return {"results": unwrap(self.call("search_functions", {"query": query}, 20.0))}
        return {"function": function, "documentation": self.call("get_function_docs", {"name": function}, 20.0)}

    def packages(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = arguments.get("query")
        if query is not None and (not isinstance(query, str) or not 1 <= len(query) <= 200):
            raise Refused("query is a string of 1 to 200 characters")
        self.ready_or_raise()
        found = self.call("search_packages", {"query": query}, 20.0) if query else self.call("list_packages", {}, 20.0)
        installed = installed_packages()
        if query:
            installed = [p for p in installed if query.lower() in p.lower()]
        return {"installed": installed, "share_packages": unwrap(found)}
