"""The three tools: lean_check and lean_verify run on the instance;
lean_status answers from the EC2 API and the server's health."""

from __future__ import annotations

import json
from typing import Any

from .instance import InstanceControl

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


class LeanTools:
    def __init__(self, control: InstanceControl) -> None:
        self.control = control

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.control.record_activity()
        if name == "lean_status":
            return self.status(arguments.get("start", True) is not False)
        if name == "lean_check":
            if not isinstance(arguments.get("code"), str):
                return error_result("code must be a string")
            body = {"code": arguments["code"], "full_mathlib": bool(arguments.get("full_mathlib"))}
            return self.run("/check", body)
        if name == "lean_verify":
            if not isinstance(arguments.get("statement"), str) or not isinstance(arguments.get("proof"), str):
                return error_result("statement and proof must be strings")
            body = {
                "statement": arguments["statement"],
                "proof": arguments["proof"],
                "full_mathlib": bool(arguments.get("full_mathlib")),
            }
            return self.run("/verify", body)
        return error_result(f"Unknown tool: {name}")

    def status(self, start: bool) -> dict[str, Any]:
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
            health = self.control.health()
            return text_result({"state": health if health in ("installing", "ready", "failed") else "starting"})
        return text_result({"state": state})

    def run(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        readiness = self.control.ensure_ready()
        if readiness.state != "ready":
            return error_result(readiness.detail, state=readiness.state)
        reply = self.control.forward("POST", path, body, timeout=CHECK_TIMEOUT)
        status = reply.get("status")
        if status == 200:
            return text_result(reply["body"])
        if status == 503:
            return error_result("The Lean service is starting; try again shortly", state="starting")
        if status == 400:
            return error_result(reply.get("body", {}).get("error", "The request was refused"))
        return error_result(f"Couldn't reach the Lean service: {reply.get('error') or reply.get('body')}")
