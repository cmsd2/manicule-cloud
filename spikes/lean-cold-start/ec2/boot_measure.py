"""Runs at every boot of the EC2 spike instance, after the check server.

The instance takes no inbound connections, so it measures itself: it reads
which variant to run from its SpikeVariant tag, calls the server on
loopback, and writes the timings, as wall-clock times, to the results
bucket under its SpikeRun tag.  ec2/measure.py starts the instance and
compares those times with when it asked EC2 to start it.  Exits quietly
when the tags are absent (the first boot, which sets the instance up).
"""

import json
import subprocess
import time
import urllib.error
import urllib.request

T = {"script_started": time.time()}
with open("/proc/uptime") as f:
    T["booted"] = T["script_started"] - float(f.read().split()[0])

OMEGA = "theorem t (a b : ℕ) : a + b = b + a := by omega"
WARM = {
    "trig": "example (x : ℝ) : Real.sin x ^ 2 + Real.cos x ^ 2 = 1 := Real.sin_sq_add_cos_sq x",
    "nlinarith": "example (a b : ℝ) : a * b ≤ (a ^ 2 + b ^ 2) / 2 := by nlinarith [sq_nonneg (a - b)]",
    "omega": OMEGA,
}
SUBSET = "module\n\npublic import Mathlib.Tactic\npublic import Mathlib.Analysis.SpecialFunctions.Integrals.Basic"
ALL_FILES = [".olean", ".olean.private", ".olean.server", ".ir"]
VARIANTS = {
    "probe": {"action": "probe", "threads": 16, "suffixes": ALL_FILES},
    "full": {"code": OMEGA},
    "full-prefetch": {"code": OMEGA, "prefetch_threads": 16},
    "subset": {"code": OMEGA, "header": SUBSET},
    # The subset's files unpacked at boot into memory (ec2/unpack.sh)
    "archive": {"code": OMEGA, "header": SUBSET, "root_prefix": "/mnt/fast"},
}


def imds(path):
    token = (
        urllib.request.urlopen(
            urllib.request.Request(
                "http://169.254.169.254/latest/api/token",
                method="PUT",
                headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"},
            ),
            timeout=2,
        )
        .read()
        .decode()
    )
    return (
        urllib.request.urlopen(
            urllib.request.Request(
                f"http://169.254.169.254/latest/meta-data/{path}",
                headers={"X-aws-ec2-metadata-token": token},
            ),
            timeout=2,
        )
        .read()
        .decode()
    )


def local(path, body=None, timeout=900):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        f"http://127.0.0.1:8080{path}",
        data=data,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


try:
    variant = imds("tags/instance/SpikeVariant")
    run = imds("tags/instance/SpikeRun")
except urllib.error.HTTPError:
    raise SystemExit(0)

while True:
    try:
        local("/health", timeout=1)
        break
    except OSError:
        time.sleep(0.05)
T["health"] = time.time()

event = VARIANTS[variant]
first = local("/check", event)
T["first_check_done"] = time.time()
warm = {}
if "code" in event:
    for label, code in WARM.items():
        began = time.time()
        reply = local("/check", {"code": code})
        warm[label] = {
            "wall_s": round(time.time() - began, 3),
            "check_s": reply["check_s"],
            "errors": reply["errors"],
        }

boot = subprocess.run(
    ["systemd-analyze"], capture_output=True, text=True
).stdout.strip()
result = {
    "variant": variant,
    "run": run,
    "times": T,
    "first": first,
    "warm": warm,
    "systemd_analyze": boot,
}
with open("/opt/spike/bucket") as f:
    bucket = f.read().strip()
subprocess.run(
    ["aws", "s3", "cp", "-", f"s3://{bucket}/results/{run}.json"],
    input=json.dumps(result),
    text=True,
    check=True,
)
