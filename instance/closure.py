"""Print the files the default imports need: the files of every module
Lean reports importing, every file Lean has mapped, and the REPL binary.
Run as root by install.sh, before trimming.

Lean's own list of imported modules (env.header.moduleNames) is the source
of truth.  Watching which files Lean maps isn't enough on its own: Lean maps
each .olean at a fixed address and reads it into memory instead when that
address is taken, so a scan of /proc/<pid>/maps misses a few modules at
random.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lean_server import paths  # noqa: E402
from lean_server.repl import Repl  # noqa: E402

SUFFIXES = (".olean", ".olean.private", ".olean.server", ".ir", ".sig")

LIST_MODULES = """#eval show Lean.Elab.Command.CommandElabM Unit from do
  let env ← Lean.getEnv
  for m in env.header.moduleNames do
    IO.println m"""


def search_roots() -> list[str]:
    """Where Lean looks for modules: LEAN_PATH, then the toolchain's library."""
    env = paths.child_env("")
    return env["LEAN_PATH"].split(":") + [os.path.join(env["LEAN_SYSROOT"], "lib", "lean")]


def module_files(module: str, roots: list[str]) -> list[str]:
    """The files of one module, from the first root that has its .olean."""
    relative = os.path.join(*module.split("."))
    for root in roots:
        stem = os.path.join(root, relative)
        if os.path.exists(stem + ".olean"):
            return [stem + s for s in SUFFIXES if os.path.exists(stem + s)]
    raise SystemExit(f"No .olean for {module} in {roots}")


def main() -> None:
    repl = Repl([paths.REPL], paths.header(paths.DEFAULT_IMPORTS), lambda: paths.child_env(""), import_timeout=900)
    repl.start()
    assert repl.proc is not None
    reply = repl._send({"cmd": LIST_MODULES, "env": repl.base_env}, 300)
    errors = [m.get("data") for m in reply.get("messages", []) if m.get("severity") == "error"]
    if errors:
        raise SystemExit(f"Couldn't list the imported modules: {errors}")
    text = "\n".join(m.get("data", "") for m in reply.get("messages", []) if m.get("severity") == "info")
    modules = [line.strip() for line in text.splitlines() if line.strip()]
    mapped = set()
    with open(f"/proc/{repl.proc.pid}/maps") as f:
        for line in f:
            parts = line.split()
            if len(parts) >= 6 and parts[5].startswith(paths.LEAN + "/"):
                mapped.add(parts[5])
    repl.stop()

    roots = search_roots()
    files = set(mapped)
    for module in modules:
        files.update(module_files(module, roots))
    files.add(paths.REPL)
    print(f"{len(modules)} modules, {len(mapped)} mapped, {len(files)} files", file=sys.stderr)
    print("\n".join(sorted(files)))


if __name__ == "__main__":
    main()
