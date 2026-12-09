"""Starting the instance and waiting for the Lean server on it."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

WAIT_BUDGET = 90.0


@dataclass
class Readiness:
    state: str  # ready, installing, failed, timeout
    detail: str = ""


@dataclass
class InstanceControl:
    ec2: Any
    lambda_client: Any
    ssm: Any
    instance_id: str
    forwarder: str
    activity_param: str
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    last_activity: float = field(default=0.0)

    def state(self) -> str:
        reservations = self.ec2.describe_instances(InstanceIds=[self.instance_id])["Reservations"]
        return reservations[0]["Instances"][0]["State"]["Name"]

    def start(self) -> None:
        self.ec2.start_instances(InstanceIds=[self.instance_id])

    def forward(self, method: str, path: str, body: Any = None, timeout: float = 75.0) -> dict[str, Any]:
        payload = {"method": method, "path": path, "body": body, "timeout": timeout}
        response = self.lambda_client.invoke(FunctionName=self.forwarder, Payload=json.dumps(payload).encode())
        result = json.loads(response["Payload"].read())
        if response.get("FunctionError"):
            return {"status": 0, "error": str(result)}
        return result

    def health_body(self) -> dict[str, Any] | None:
        """The Lean server's /health answer (state, version, error), or None
        if it doesn't answer yet."""
        reply = self.forward("GET", "/health", timeout=3.0)
        if reply.get("status") == 200 and isinstance(reply.get("body"), dict):
            return reply["body"]
        return None

    def health(self) -> str | None:
        body = self.health_body()
        return body.get("state") if body else None

    def record_activity(self) -> None:
        """Tell the reaper the service is in use, at most once a minute."""
        now = self.clock()
        if now - self.last_activity < 60:
            return
        self.ssm.put_parameter(Name=self.activity_param, Value=str(int(now)), Type="String", Overwrite=True)
        self.last_activity = now

    def ensure_ready(self, budget: float = WAIT_BUDGET) -> Readiness:
        """Start the instance if needed and wait until the Lean server is ready,
        up to budget seconds."""
        deadline = self.clock() + budget
        started = False
        while True:
            state = self.state()
            if state == "stopped" and not started:
                self.start()
                started = True
            elif state == "running":
                body = self.health_body() or {}
                health = body.get("state")
                if health == "ready":
                    return Readiness("ready")
                if health == "installing":
                    return Readiness(
                        "installing",
                        "The Lean service is installing Lean and Mathlib, which takes 20 to 40 minutes after the "
                        "first deployment or a version change. Try again later.",
                    )
                if health == "failed":
                    reason = body.get("error") or "no reason given"
                    return Readiness("failed", f"The Lean service failed to start: {reason}")
            elif state in ("shutting-down", "terminated"):
                return Readiness("failed", f"The instance is {state}.")
            if self.clock() >= deadline:
                return Readiness(
                    "timeout",
                    f"The Lean service didn't become ready within {budget:g} s (the instance is {state}). "
                    "It's still starting: try again shortly.",
                )
            self.sleep(1.0)
