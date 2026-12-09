"""The reaper: run every 5 minutes by EventBridge, independently of the
instance.  Stops the instance if it is running and nothing has been active
for the idle period plus 10 minutes.  Activity is the later of the activity
parameter (written by the front on requests and by the instance while it
installs) and the instance's last start."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Any

from . import telemetry

GRACE_MINUTES = 10


def decide(state: str, last_activity: float, launched: float, now: float, idle_minutes: int) -> str:
    if state != "running":
        return "none"
    idle = now - max(last_activity, launched)
    return "stop" if idle > (idle_minutes + GRACE_MINUTES) * 60 else "none"


def run(
    ec2: Any, ssm: Any, instance_id: str, param: str, idle_minutes: int, clock: Callable[[], float] = time.time
) -> dict[str, Any]:
    instance = ec2.describe_instances(InstanceIds=[instance_id])["Reservations"][0]["Instances"][0]
    state = instance["State"]["Name"]
    try:
        last = float(ssm.get_parameter(Name=param)["Parameter"]["Value"])
    except (ValueError, KeyError):
        last = 0.0
    launched = instance["LaunchTime"].timestamp()
    action = decide(state, last, launched, clock(), idle_minutes)
    if action == "stop":
        ec2.stop_instances(InstanceIds=[instance_id])
    now = clock()
    running_hours = (now - launched) / 3600 if state == "running" else 0.0
    result = {"state": state, "action": action, "idle_s": round(now - max(last, launched))}
    telemetry.emit(
        "reaper_run",
        {"ReaperStops": int(action == "stop"), "RunningHours": round(running_hours, 3)},
        units={"RunningHours": "None"},
        **result,
    )
    return result


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    import boto3

    return run(
        boto3.client("ec2"),
        boto3.client("ssm"),
        os.environ["INSTANCE_ID"],
        os.environ["ACTIVITY_PARAM"],
        int(os.environ["IDLE_MINUTES"]),
    )
