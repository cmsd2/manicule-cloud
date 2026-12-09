# /// script
# requires-python = ">=3.11"
# dependencies = ["boto3"]
# ///
"""Measure the EC2 variant: how long from starting a stopped instance until
Lean answers, for several ways of loading Mathlib.

The instance accepts no inbound connections, so it measures itself at each
boot (boot_measure.py).  Each cycle stops the instance (so its memory, and
Lean's files in the page cache, are gone), tags it with the variant and a
run id, starts it, and waits for the result in the private results bucket.
Times are relative to the StartInstances call; both clocks are
NTP-synchronised.

- running_s: until EC2 reports the instance running
- booted_s: until the kernel started
- health_s: until the server on the instance answered /health
- first_check_s: until the first check returned, which includes starting
  the REPL, any prefetch, and importing

    AWS_PROFILE=my-profile uv run ec2/measure.py [variant ...]
"""

import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import boto3

STACK = "manicule-lean-spike-ec2"
REGION = os.environ.get("AWS_REGION", "eu-west-1")
REPEATS = int(os.environ.get("REPEATS", "2"))
VARIANTS = [
    "probe",
    "full",
    "full-prefetch",
    "subset",
    "archive",
]  # defined in boot_measure.py

ec2 = boto3.client("ec2", region_name=REGION)
s3 = boto3.client("s3", region_name=REGION)
outputs = {
    o["OutputKey"]: o["OutputValue"]
    for o in boto3.client("cloudformation", region_name=REGION).describe_stacks(
        StackName=STACK
    )["Stacks"][0]["Outputs"]
}
INSTANCE, BUCKET = outputs["InstanceId"], outputs["ResultsBucket"]


def state():
    return ec2.describe_instances(InstanceIds=[INSTANCE])["Reservations"][0][
        "Instances"
    ][0]["State"]["Name"]


def stop():
    if state() != "stopped":
        ec2.stop_instances(InstanceIds=[INSTANCE])
        ec2.get_waiter("instance_stopped").wait(
            InstanceIds=[INSTANCE], WaiterConfig={"Delay": 5}
        )


def wait_result(run, limit=1800):
    began = time.time()
    while time.time() - began < limit:
        try:
            body = s3.get_object(Bucket=BUCKET, Key=f"results/{run}.json")[
                "Body"
            ].read()
            return json.loads(body)
        except s3.exceptions.NoSuchKey:
            time.sleep(2)
    raise TimeoutError(f"No result for {run} in {limit} s")


def cycle(variant):
    stop()
    run = f"{variant}-{uuid.uuid4().hex[:8]}"
    ec2.create_tags(
        Resources=[INSTANCE],
        Tags=[
            {"Key": "SpikeVariant", "Value": variant},
            {"Key": "SpikeRun", "Value": run},
        ],
    )
    began = time.time()
    ec2.start_instances(InstanceIds=[INSTANCE])
    while state() != "running":
        time.sleep(0.25)
    running = time.time() - began
    result = wait_result(run)
    t = result["times"]
    timings = {
        "running_s": round(running, 2),
        "booted_s": round(t["booted"] - began, 2),
        "health_s": round(t["health"] - began, 2),
        "first_check_s": round(t["first_check_done"] - began, 2),
    }
    first = result["first"]
    detail = (
        first
        if variant == "probe"
        else {
            k: first.get(k)
            for k in (
                "import_mathlib_s",
                "prefetch",
                "check_s",
                "repl_memory_mb",
                "errors",
            )
        }
    )
    print(
        f"{variant}: {timings} {detail} warm {[w['wall_s'] for w in result['warm'].values()]}",
        flush=True,
    )
    return {
        "variant": variant,
        "run": run,
        "started_at": began,
        **timings,
        "instance": result,
    }


def main():
    names = sys.argv[1:] or VARIANTS
    if state() == "running":
        print(
            "Waiting for first-boot setup to finish (the server's unit file appears)...",
            flush=True,
        )
        # Give the user data time to copy the image; it ends by starting the server
        time.sleep(int(os.environ.get("SETUP_WAIT", "600")))
    results = [cycle(name) for _ in range(REPEATS) for name in names]
    stop()
    out = Path(__file__).parent.parent / "results"
    out.mkdir(exist_ok=True)
    path = out / f"ec2-{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(
        json.dumps(
            {
                "when": datetime.now(timezone.utc).isoformat(),
                "region": REGION,
                "results": results,
            },
            indent=2,
        )
    )
    print(f"Wrote {path}")


if __name__ == "__main__":
    main()
