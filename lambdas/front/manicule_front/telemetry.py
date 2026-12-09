"""One structured log line per event, with CloudWatch metrics in embedded
metric format: Lambda's log processing turns the `_aws` block into metrics,
with no API call.  Never put callers' Lean code in a line."""

from __future__ import annotations

import json
import os
import time
from typing import Any

NAMESPACE = "ManiculeCloud/Lean"


def emit(event: str, metrics: dict[str, float], units: dict[str, str] | None = None, **fields: Any) -> dict[str, Any]:
    deployment = os.environ.get("DEPLOYMENT", "unknown")
    units = units or {}
    line: dict[str, Any] = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": NAMESPACE,
                    "Dimensions": [["Deployment"]],
                    "Metrics": [{"Name": name, "Unit": units.get(name, "Count")} for name in metrics],
                }
            ],
        },
        "Deployment": deployment,
        "event": event,
        **metrics,
        **fields,
    }
    print(json.dumps(line, ensure_ascii=False, default=str))
    return line
