"""Build lean_search's index for the installed version, if it isn't built.

Run as root by lean-index.service at every boot, after the default imports'
files are in memory.  Lean runs search_index.lean as the lean user against
the copy in memory, so it shares the REPL's pages, and writes one JSON line
per public constant; this script loads them into an SQLite FTS5 table.
Takes about 8 minutes on an m7g.xlarge.
"""

from __future__ import annotations

import json
import os
import pwd
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lean_server import paths, search  # noqa: E402

LINES = "/var/tmp/manicule-index.jsonl"


def log(message: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {message}", flush=True)


def read(path: str) -> str | None:
    try:
        return paths.read(path)
    except OSError:
        return None


def configured_version() -> str | None:
    try:
        with open(paths.CONFIG) as f:
            return json.load(f).get("version")
    except (OSError, ValueError):
        return None


def wait_for_memory_copy(seconds: float = 900) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if os.path.exists(f"{paths.FAST}/.ready"):
            return True
        if os.path.exists(f"{paths.FAST}/.failed"):
            return False
        time.sleep(5)
    return False


def remove(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def rows(path: str):
    with open(path) as f:
        for line in f:
            entry = json.loads(line)
            yield entry["n"], entry["t"], entry.get("m", "")


def build(version: str) -> None:
    lean_user = pwd.getpwnam("lean")
    remove(LINES)
    with open(LINES, "w"):
        pass
    os.chown(LINES, lean_user.pw_uid, lean_user.pw_gid)
    env = paths.child_env(paths.FAST)
    env["MANICULE_INDEX_OUT"] = LINES
    lean = os.path.join(paths.read(f"{paths.LEAN}/toolchain_dir"), "bin", "lean")
    command = ["runuser", "-u", "lean", "--", "env", "-i"]
    command += [f"{key}={value}" for key, value in env.items()]
    command += [lean, os.path.join(HERE, "search_index.lean")]
    began = time.monotonic()
    done = subprocess.run(command, cwd="/tmp", capture_output=True, text=True, timeout=3600)
    if done.returncode != 0:
        raise RuntimeError(f"Lean exited with {done.returncode}: {(done.stdout + done.stderr)[-2000:]}")
    log(f"{done.stdout.strip()} in {time.monotonic() - began:.0f} s")

    began = time.monotonic()
    temporary = paths.INDEX + ".tmp"
    remove(temporary)
    count = search.build(temporary, rows(LINES))
    os.chmod(temporary, 0o644)
    os.replace(temporary, paths.INDEX)
    with open(paths.INDEX_VERSION, "w") as f:
        f.write(version + "\n")
    with open(paths.INDEX_FORMAT, "w") as f:
        f.write(search.FORMAT + "\n")
    size = os.path.getsize(paths.INDEX) // 2**20
    log(f"Built the search index of {count} names for {version}: {size} MB in {time.monotonic() - began:.0f} s")


def main() -> int:
    version = configured_version()
    if not version or read(paths.INSTALLED) != version:
        log("Lean isn't installed at the configured version yet; no index to build")
        return 0
    current = read(paths.INDEX_VERSION) == version and read(paths.INDEX_FORMAT) == search.FORMAT
    if current and os.path.exists(paths.INDEX):
        log(f"The search index for {version} is up to date")
        return 0
    if not wait_for_memory_copy():
        log("ERROR the default imports' files aren't in memory; not building the search index")
        return 1
    os.makedirs(paths.SEARCH, exist_ok=True)
    with open(paths.INDEX_BUILDING, "w"):
        pass
    try:
        # Keep the idle timer from stopping the instance mid-build
        os.utime(paths.ACTIVITY)
    except OSError:
        pass
    log(f"Building the search index for {version}")
    try:
        build(version)
        return 0
    except Exception as err:
        log(f"ERROR building the search index failed: {err}")
        return 1
    finally:
        remove(paths.INDEX_BUILDING)
        remove(LINES)


if __name__ == "__main__":
    sys.exit(main())
