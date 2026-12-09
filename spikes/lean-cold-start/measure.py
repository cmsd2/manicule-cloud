# /// script
# requires-python = ">=3.11"
# dependencies = ["boto3"]
# ///
"""Measure Lean and Mathlib cold and warm starts on the spike's functions.

Lazy functions (4, 8 and 10 GB): each round changes an environment
variable, which makes Lambda start a fresh execution environment, then
invokes once cold and WARM times warm.  The SnapStart function: publish a
version (Lambda snapshots it after Lean has imported Mathlib), then invoke
it, in parallel to make Lambda restore several environments.

Split: the same cold and warm rounds on the 8 GB function whose
.olean.private files come from S3 Files (split.yaml).

Growth: 60 checks in one warm environment on the 8 GB function, recording
the REPL's memory after each, to see whether it grows.

Writes results/<timestamp>.json and prints a summary.  Name the parts to
run (lazy, growth, snap, split) to run only those.

    AWS_PROFILE=my-profile uv run measure.py
"""

import base64
import json
import os
import re
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import boto3
from botocore.config import Config

STACK = "manicule-lean-spike"
REGION = os.environ.get("AWS_REGION", "eu-west-1")
ROUNDS = int(os.environ.get("ROUNDS", "3"))
WARM = int(os.environ.get("WARM", "3"))
PARALLEL = int(os.environ.get("PARALLEL", "3"))

# One quick check, and two that lean on Mathlib
CHECKS = {
    "omega": "theorem t (a b : ℕ) : a + b = b + a := by omega",
    "trig": "example (x : ℝ) : Real.sin x ^ 2 + Real.cos x ^ 2 = 1 := Real.sin_sq_add_cos_sq x",
    "nlinarith": "example (a b : ℝ) : a * b ≤ (a ^ 2 + b ^ 2) / 2 := by nlinarith [sq_nonneg (a - b)]",
}

lam = boto3.client(
    "lambda",
    region_name=REGION,
    config=Config(read_timeout=900, connect_timeout=10, retries={"max_attempts": 0}),
)


def report(log_tail):
    """The numbers in Lambda's REPORT line."""
    found = {}
    for key, value in re.findall(
        r"(Init Duration|Restore Duration|Billed Duration|Duration|Max Memory Used): ([\d.]+)",
        log_tail,
    ):
        found[key] = float(value)
    return found


def invoke(function, code, qualifier=None):
    args = {
        "FunctionName": function,
        "LogType": "Tail",
        "Payload": json.dumps({"code": code}),
    }
    if qualifier:
        args["Qualifier"] = qualifier
    began = time.time()
    response = lam.invoke(**args)
    wall = time.time() - began
    payload = json.loads(response["Payload"].read())
    log = base64.b64decode(response.get("LogResult", "")).decode(errors="replace")
    if "FunctionError" in response:
        raise RuntimeError(f"{function}: {payload}\n{log}")
    return {"wall_s": round(wall, 3), "report": report(log), **payload}


def fresh_environment(function):
    """Change an environment variable so the next invocation starts cold."""
    config = lam.get_function_configuration(FunctionName=function)
    variables = config["Environment"]["Variables"]
    variables["COLD"] = str(time.time())
    lam.update_function_configuration(
        FunctionName=function, Environment={"Variables": variables}
    )
    lam.get_waiter("function_updated_v2").wait(FunctionName=function)


def lazy(function):
    rounds = []
    for n in range(ROUNDS):
        fresh_environment(function)
        cold = invoke(function, CHECKS["omega"])
        warm = [
            invoke(function, CHECKS[name]) for name in ("omega", "trig", "nlinarith")
        ][:WARM]
        rounds.append({"cold": cold, "warm": warm})
        print(
            f"  {function} round {n + 1}: cold {cold['wall_s']} s "
            f"(import {cold['import_mathlib_s']} s, check {cold['check_s']} s, "
            f"REPL {cold['repl_memory_mb']}); warm checks "
            f"{[w['check_s'] for w in warm]} s",
            flush=True,
        )
    return rounds


def snapstart(memory):
    function = f"{STACK}-snap-{memory}"
    fresh_environment(function)
    began = time.time()
    version = lam.publish_version(FunctionName=function)["Version"]
    lam.get_waiter("published_version_active").wait(
        FunctionName=function,
        Qualifier=version,
        WaiterConfig={"Delay": 5, "MaxAttempts": 180},
    )
    publish_s = round(time.time() - began, 1)
    print(
        f"  snap-{memory}: version {version} published and snapshotted in {publish_s} s",
        flush=True,
    )

    first = invoke(function, CHECKS["omega"], version)
    with ThreadPoolExecutor(PARALLEL) as pool:
        parallel = list(
            pool.map(
                lambda _: invoke(function, CHECKS["trig"], version), range(PARALLEL)
            )
        )
    for label, run in [("first", first)] + [
        (f"parallel {i + 1}", r) for i, r in enumerate(parallel)
    ]:
        print(
            f"  snap-{memory} {label}: wall {run['wall_s']} s, restore "
            f"{run['report'].get('Restore Duration')} ms, REPL alive at entry {run['repl_alive_at_entry']}, "
            f"started in {run['repl_started_in']}, check {run['check_s']} s, "
            f"invocation {run['invocation_in_environment']} in its environment",
            flush=True,
        )
    return {
        "version": version,
        "publish_s": publish_s,
        "first": first,
        "parallel": parallel,
    }


def growth(memory, checks=60):
    """Many checks in one warm environment: does the REPL's memory grow?"""
    function = f"{STACK}-lazy-{memory}"
    fresh_environment(function)
    names = list(CHECKS)
    runs = []
    for n in range(checks):
        run = invoke(function, CHECKS[names[n % len(names)]])
        runs.append(
            {
                "n": n + 1,
                "check_s": run["check_s"],
                "repl_memory_mb": run["repl_memory_mb"],
                "max_memory_used_mb": run["report"].get("Max Memory Used"),
                "invocation_in_environment": run["invocation_in_environment"],
            }
        )
        if n in (0, 9, 29, checks - 1):
            print(
                f"  growth-{memory} after {n + 1} checks: REPL {run['repl_memory_mb']}, "
                f"Lambda max used {run['report'].get('Max Memory Used')} MB, "
                f"invocation {run['invocation_in_environment']} in its environment",
                flush=True,
            )
    return runs


def summary(results):
    lines = ["", "Cold start (wall clock, seconds), median of rounds:"]
    for memory, rounds in results["lazy"].items():
        cold = [r["cold"]["wall_s"] for r in rounds]
        imp = [r["cold"]["import_mathlib_s"] for r in rounds]
        warm = [w["check_s"] for r in rounds for w in r["warm"]]
        hwm = max(r["cold"]["repl_memory_mb"].get("VmHWM", 0) for r in rounds)
        lines.append(
            f"  {memory} MB: cold {statistics.median(cold)} (range {min(cold)}-{max(cold)}), "
            f"import Mathlib {statistics.median(imp)}, warm check median {statistics.median(warm)}, "
            f"REPL peak {hwm} MB"
        )
    return "\n".join(lines)


def main():
    which = sys.argv[1:] or ["lazy", "growth", "snap"]
    results = {
        "when": datetime.now(timezone.utc).isoformat(),
        "region": REGION,
        "lazy": {},
        "snap": {},
        "growth": {},
    }
    if "growth" in which:
        print("growth-8192", flush=True)
        results["growth"][8192] = growth(8192)
    if "lazy" in which:
        for memory in (4096, 8192, 10240):
            print(f"lazy-{memory}", flush=True)
            results["lazy"][memory] = lazy(f"{STACK}-lazy-{memory}")
    if "split" in which:
        print("split-8192", flush=True)
        results["lazy"]["split-8192"] = lazy(f"{STACK}-split-8192")
    if "snap" in which:
        print("snap-8192", flush=True)
        results["snap"][8192] = snapstart(8192)
    out = Path(__file__).parent / "results"
    out.mkdir(exist_ok=True)
    path = out / f"{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(results, indent=2))
    if results["lazy"]:
        print(summary(results))
    print(f"\nWrote {path}")


if __name__ == "__main__":
    main()
