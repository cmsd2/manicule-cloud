"""Print the files the default imports need: every file Lean maps when
importing them, the other files of the same modules, and the REPL binary.
Run as root by install.sh, before trimming."""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lean_server import paths  # noqa: E402
from lean_server.repl import Repl  # noqa: E402

SUFFIXES = (".olean.private", ".olean.server", ".olean", ".ir", ".sig")

repl = Repl([paths.REPL], paths.header(paths.DEFAULT_IMPORTS), lambda: paths.child_env(""), import_timeout=900)
repl.start()
assert repl.proc is not None
mapped = set()
with open(f"/proc/{repl.proc.pid}/maps") as f:
    for line in f:
        parts = line.split()
        if len(parts) >= 6 and parts[5].startswith(paths.LEAN + "/"):
            mapped.add(parts[5])
repl.stop()

files = set(mapped)
for path in mapped:
    for suffix in SUFFIXES:
        if path.endswith(suffix):
            stem = path[: -len(suffix)]
            files.update(stem + s for s in SUFFIXES if os.path.exists(stem + s))
            break
files.add(paths.REPL)
print(f"{len(mapped)} mapped, {len(files)} files", file=sys.stderr)
print("\n".join(sorted(files)))
