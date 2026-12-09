"""Where the installation lives on the instance, and the imports checks use."""

from __future__ import annotations

import os

LEAN = os.environ.get("MANICULE_LEAN", "/opt/lean")
PROJECT = f"{LEAN}/project"
REPL = f"{PROJECT}/.lake/packages/REPL/.lake/build/bin/repl"
ARCHIVE = f"{LEAN}/archive"
INSTALLED = f"{LEAN}/.installed-version"

# lean_search's index (build_index.py), for the version in INDEX_VERSION
SEARCH = f"{LEAN}/search"
INDEX = f"{SEARCH}/names.db"
INDEX_VERSION = f"{SEARCH}/version"
INDEX_FORMAT = f"{SEARCH}/format"
INDEX_BUILDING = f"{SEARCH}/.building"

# Maxima (install-maxima.sh): the installation in use, and its markers
MAXIMA = os.environ.get("MANICULE_MAXIMA", f"{LEAN}/maxima")

# Semantic search (embeddings.py, embed_job.py): the embed user's store, and
# the spool where the server asks it to embed some constants sooner
EMBED_DB = os.environ.get("MANICULE_EMBED_DB", f"{LEAN}/embed/embed.db")
SPOOL = os.environ.get("MANICULE_SPOOL", "/var/lib/manicule/embed-spool")

# The default imports' files, unpacked into memory at boot (unpack.sh)
FAST = os.environ.get("MANICULE_FAST", "/mnt/lean-fast")

CONFIG = os.environ.get("MANICULE_CONFIG", "/etc/manicule/config.json")
ACTIVITY = os.environ.get("MANICULE_ACTIVITY", "/var/lib/manicule/activity")

DEFAULT_IMPORTS = ["Mathlib.Tactic", "Mathlib.Analysis.SpecialFunctions.Integrals.Basic"]
FULL_IMPORTS = ["Mathlib"]


def header(imports: list[str]) -> str:
    """A module header with public imports: Lean then loads only the
    imported modules' public data, about half the memory and time of a plain
    import."""
    return "module\n\n" + "\n".join(f"public import {name}" for name in imports)


def read(path: str) -> str:
    with open(path) as f:
        return f.read().strip()


def child_env(prefix: str = "") -> dict[str, str]:
    """The REPL's whole environment: no credentials, nothing inherited.
    prefix names a copy of the installation, such as the one in memory."""
    lean_path = read(f"{LEAN}/lean_path")
    toolchain = read(f"{LEAN}/toolchain_dir")
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": "/tmp",
        "LEAN_PATH": ":".join(prefix + p for p in lean_path.split(":")),
        # Where Lean's core library is: without it the REPL runs `lean
        # --print-prefix`, and lean isn't on PATH
        "LEAN_SYSROOT": prefix + toolchain,
    }
