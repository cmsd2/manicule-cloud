"""The forwarder: runs in the instance's VPC and relays one HTTP request to
the Lean server, or one JSON-RPC message to Maxima's server (aximar-mcp), on
the instance's private address.  The front Lambda, which isn't in the VPC,
invokes it.  The instance's security group admits ports 8080 and 8081 only
from this function's security group.

Event: {"method": "GET" | "POST", "path": "/health" | "/check" | "/verify" | "/search",
        "body": {...}, "timeout": seconds}
   or  {"method": "POST", "path": "/mcp", "body": a JSON-RPC message, "timeout": seconds}:
       only ping, and tools/call for the tools in MAXIMA_TOOLS
Result: {"status": HTTP status, "body": parsed JSON} or
        {"status": 0, "error": "..."} when the instance can't be reached.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

PATHS = {"/health", "/check", "/verify", "/search"}
PORT = 8080
# aximar-mcp's tools the front uses; the rest (sessions, variables, logs)
# stay out of reach
MAXIMA_TOOLS = {"evaluate_cells", "search_functions", "get_function_docs", "search_packages", "list_packages"}


def maxima_refusal(body: Any) -> str | None:
    """Why a JSON-RPC message may not go to Maxima's server, or None."""
    if not os.environ.get("MAXIMA_PORT"):
        return "Maxima is off"
    if not isinstance(body, dict):
        return "not a JSON-RPC message"
    method = body.get("method")
    if method == "ping":
        return None
    if method != "tools/call":
        return f"method {method!r}"
    name = (body.get("params") or {}).get("name")
    return None if name in MAXIMA_TOOLS else f"tool {name!r}"


def _body(raw: bytes) -> Any:
    try:
        return json.loads(raw or b"null")
    except ValueError:
        return {"error": raw[:500].decode(errors="replace")}


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    path = event.get("path")
    method = event.get("method", "GET")
    headers = {"Content-Type": "application/json"}
    if path == "/mcp" and method == "POST":
        refusal = maxima_refusal(event.get("body"))
        if refusal:
            return {"status": 0, "error": f"refused: {refusal}"}
        port = int(os.environ["MAXIMA_PORT"])
        headers["Accept"] = "application/json, text/event-stream"
    elif path not in PATHS or method not in ("GET", "POST"):
        return {"status": 0, "error": f"refused: {method} {path}"}
    else:
        port = int(os.environ.get("INSTANCE_PORT", PORT))
    address = os.environ["INSTANCE_ADDRESS"]
    data = json.dumps(event["body"]).encode() if event.get("body") is not None else None
    request = urllib.request.Request(f"http://{address}:{port}{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=float(event.get("timeout", 75))) as response:
            return {"status": response.status, "body": _body(response.read())}
    except urllib.error.HTTPError as err:
        return {"status": err.code, "body": _body(err.read())}
    except (urllib.error.URLError, OSError) as err:
        return {"status": 0, "error": str(getattr(err, "reason", err))}
