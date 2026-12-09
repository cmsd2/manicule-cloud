"""Lambda handler for the Lean cold-start spike.

Runs the Lean REPL as a child process, imports Mathlib once (as a module,
with a public import), and checks the Lean code each event carries against
that environment.  Every response
reports how long the steps took, so measure.py can separate starting Lean
from checking code.

EAGER=1 starts the REPL and imports Mathlib while the module loads, so a
SnapStart snapshot holds a REPL that has already imported it.  Otherwise
the first invocation in an execution environment starts it: Lambda allows
an on-demand function's init only 10 seconds.
"""

import json
import os
import subprocess
import threading
import time

LOADED_AT = time.time()

LEAN = "/opt/lean"
REPL = f"{LEAN}/.lake/packages/REPL/.lake/build/bin/repl"
with open(f"{LEAN}/lean_path") as f:
    LEAN_PATH = f.read().strip()
with open(f"{LEAN}/toolchain_dir") as f:
    TOOLCHAIN = f.read().strip()

HEADER = os.environ.get("LEAN_HEADER", "module\n\npublic import Mathlib")
DEFAULT_CODE = "theorem spike_check (a b : ℕ) : a + b = b + a := by omega"

state = {
    "proc": None,
    "env": None,
    "import_s": None,
    "started_in": None,
    "invocations": 0,
    "restored_at": None,
}


def child_env(prefix=""):
    """A clean environment for Lean: none of Lambda's credentials.  prefix
    names a copy of /opt's Lean files elsewhere, such as an unpacked
    archive in memory (the EC2 spike's /mnt/fast)."""
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": "/tmp",
        "LEAN_PATH": ":".join(prefix + p for p in LEAN_PATH.split(":")),
        # Where Lean's core library is.  Without it the REPL runs
        # `lean --print-prefix` to find out, and lean isn't on PATH.
        "LEAN_SYSROOT": prefix + TOOLCHAIN,
    }


def wait_for_unpack(prefix, limit=120):
    """Wait until the boot-time unpack into prefix has finished, and return
    what it recorded about itself (ec2/unpack.sh)."""
    began = time.time()
    while not os.path.exists(f"{prefix}/.ready"):
        if os.path.exists(f"{prefix}/.failed") or time.time() - began > limit:
            raise RuntimeError(f"Unpacking into {prefix} failed or took over {limit} s")
        time.sleep(0.01)
    with open(f"{prefix}/.unpack.json") as f:
        record = json.load(f)
    record["waited_s"] = round(time.time() - began, 3)
    return record


def send(command):
    """Send one command to the REPL and read its JSON reply, which ends
    with a blank line."""
    proc = state["proc"]
    proc.stdin.write(json.dumps(command) + "\n\n")
    proc.stdin.flush()
    lines = []
    while True:
        line = proc.stdout.readline()
        if line == "":
            with open("/tmp/repl.err") as err:
                raise RuntimeError("The REPL exited: " + err.read()[-2000:])
        if line.strip():
            lines.append(line)
        elif lines:
            return json.loads("".join(lines))


def proc_stats(pid):
    """Where a process is: its state (R running, S sleeping, D waiting on
    disk), major page faults (pages read in through mmap), threads, memory
    and bytes read."""
    with open(f"/proc/{pid}/stat") as f:
        fields = f.read().rsplit(")", 1)[1].split()
    out = {"state": fields[0], "majflt": int(fields[9]), "threads": int(fields[17])}
    out.update(memory_mb(pid))
    try:
        with open(f"/proc/{pid}/io") as f:
            io = dict(line.split(": ") for line in f.read().splitlines())
        out["read_mb"] = int(io["read_bytes"]) // 2**20
        out["rchar_mb"] = int(io["rchar"]) // 2**20
    except OSError:
        pass
    return out


def watch(proc, began, done):
    """Log the REPL's progress every 10 seconds until done is set."""
    while not done.wait(10):
        try:
            print(
                json.dumps(
                    {"watch_s": round(time.time() - began), **proc_stats(proc.pid)}
                ),
                flush=True,
            )
        except OSError:
            return


def start(where, header=None, threads=None, prefix=""):
    began = time.time()
    if prefix:
        state["unpack"] = wait_for_unpack(prefix)
    # PREFETCH_THREADS > 0: read Lean's module files in parallel first, so
    # importing doesn't wait on one page fault at a time from the image.
    if threads is None:
        threads = int(os.environ.get("PREFETCH_THREADS", "0"))
    if threads:
        mb, seconds = read_all(lean_files(PREFETCH), threads)
        state["prefetch"] = {"read_mb": mb, "seconds": seconds}
        print(json.dumps({"prefetch": state["prefetch"]}), flush=True)
    state["proc"] = subprocess.Popen(
        [prefix + REPL],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=open("/tmp/repl.err", "w"),
        text=True,
        env=child_env(prefix),
        cwd="/tmp",
    )
    # As a module with a public import, Lean loads only Mathlib's public
    # data: locally that took 5.8 s and 3.3 GB, against 30 s and 6.0 GB
    # for a plain `import Mathlib`.
    done = threading.Event()
    threading.Thread(
        target=watch, args=(state["proc"], began, done), daemon=True
    ).start()
    try:
        reply = send({"cmd": header or HEADER})
    finally:
        done.set()
    if "env" not in reply:
        raise RuntimeError(f"Importing Mathlib failed: {reply}")
    # A failed import can still return an environment, empty and without
    # an error (seen with Mathlib's .olean.private files missing), so
    # check that Mathlib is really there.
    probe = send({"cmd": "#check Real.sin", "env": reply["env"]})
    if any(m.get("severity") == "error" for m in probe.get("messages", [])):
        raise RuntimeError(f"Mathlib isn't loaded: {probe}")
    state["env"] = reply["env"]
    state["import_s"] = time.time() - began
    state["started_in"] = where
    state["header"] = header or HEADER


def memory_mb(pid):
    """The REPL's resident memory now (VmRSS) and at its peak (VmHWM)."""
    out = {}
    with open(f"/proc/{pid}/status") as f:
        for line in f:
            key, _, value = line.partition(":")
            if key in ("VmRSS", "VmHWM"):
                out[key] = int(value.split()[0]) // 1024
    return out


try:
    from snapshot_restore_py import register_after_restore

    @register_after_restore
    def after_restore():
        state["restored_at"] = time.time()
except ImportError:
    pass

if os.environ.get("EAGER") == "1":
    start("init")
INIT_S = time.time() - LOADED_AT


def lean_files(suffixes):
    """Every file under the toolchain and Mathlib's packages ending in one of
    suffixes, largest first."""
    found = []
    for top in (TOOLCHAIN, f"{LEAN}/.lake/packages"):
        for root, _, files in os.walk(top):
            for name in files:
                if name.endswith(suffixes):
                    path = os.path.join(root, name)
                    found.append((os.path.getsize(path), path))
    return [path for _, path in sorted(found, reverse=True)]


def read_all(paths, threads):
    """Read files whole, in parallel, so their pages are in memory before Lean
    maps them.  Returns MB read and seconds taken."""
    from concurrent.futures import ThreadPoolExecutor

    def read(path):
        total = 0
        with open(path, "rb", buffering=0) as f:
            while chunk := f.read(4 << 20):
                total += len(chunk)
        return total

    began = time.time()
    with ThreadPoolExecutor(threads) as pool:
        total = sum(pool.map(read, paths))
    return total >> 20, round(time.time() - began, 2)


PREFETCH = (".olean", ".olean.server", ".olean.private", ".ir")


def probe(event):
    """Time parallel reads of Lean's files from the image."""
    suffixes = tuple(event.get("suffixes", [".olean"]))
    paths = lean_files(suffixes)[: event.get("files", 100000)]
    mb, seconds = read_all(paths, event.get("threads", 1))
    return {
        "files": len(paths),
        "read_mb": mb,
        "seconds": seconds,
        "mb_per_s": round(mb / max(seconds, 0.01), 1),
    }


def handler(event, context):
    if event.get("action") == "probe":
        return probe(event)
    state["invocations"] += 1
    began = time.time()
    proc = state["proc"]
    alive_at_entry = proc is not None and proc.poll() is None
    started_here = False
    if not alive_at_entry:
        # An event may choose the import and the prefetch (the EC2 spike's
        # server passes them through); otherwise the environment decides.
        start(
            "invocation",
            event.get("header"),
            event.get("prefetch_threads"),
            event.get("root_prefix", ""),
        )
        started_here = True
    checked = time.time()
    reply = send({"cmd": event.get("code", DEFAULT_CODE), "env": state["env"]})
    done = time.time()

    messages = reply.get("messages", [])
    return {
        "init_type": os.environ.get("AWS_LAMBDA_INITIALIZATION_TYPE"),
        "memory_size_mb": int(os.environ.get("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "0")),
        "invocation_in_environment": state["invocations"],
        "module_init_s": round(INIT_S, 3),
        "repl_started_in": state["started_in"],
        "repl_alive_at_entry": alive_at_entry,
        "repl_started_here": started_here,
        "header": state["header"],
        "import_mathlib_s": round(state["import_s"], 3),
        "prefetch": state.get("prefetch"),
        "unpack": state.get("unpack"),
        "check_s": round(done - checked, 3),
        "handler_s": round(done - began, 3),
        "restored": state["restored_at"] is not None,
        "repl_memory_mb": memory_mb(state["proc"].pid),
        "errors": [m["data"] for m in messages if m.get("severity") == "error"],
        "sorries": len(reply.get("sorries", [])),
    }
