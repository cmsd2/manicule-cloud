"""The forwarder: runs in the instance's VPC and relays one HTTP request to
the Lean server on the instance's private address.  The front Lambda, which
isn't in the VPC, invokes it.  The instance's security group admits port
8080 only from this function's security group.

Event: {"method": "GET" | "POST", "path": "/health" | "/check" | "/verify" | "/search",
        "body": {...}, "timeout": seconds}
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


def _body(raw: bytes) -> Any:
    try:
        return json.loads(raw or b"null")
    except ValueError:
        return {"error": raw[:500].decode(errors="replace")}


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    path = event.get("path")
    method = event.get("method", "GET")
    if path not in PATHS or method not in ("GET", "POST"):
        return {"status": 0, "error": f"refused: {method} {path}"}
    address = os.environ["INSTANCE_ADDRESS"]
    port = int(os.environ.get("INSTANCE_PORT", PORT))
    data = json.dumps(event["body"]).encode() if event.get("body") is not None else None
    request = urllib.request.Request(
        f"http://{address}:{port}{path}", data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=float(event.get("timeout", 75))) as response:
            return {"status": response.status, "body": _body(response.read())}
    except urllib.error.HTTPError as err:
        return {"status": err.code, "body": _body(err.read())}
    except (urllib.error.URLError, OSError) as err:
        return {"status": 0, "error": str(getattr(err, "reason", err))}
