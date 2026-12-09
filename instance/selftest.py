"""Check an unpacked copy of the archive: import the default imports from
it, with the probe that catches an empty import.  Run by install.sh as the
lean user before marking an installation done.

    python3 selftest.py /mnt/lean-selftest
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lean_server import paths  # noqa: E402
from lean_server.repl import Repl, ReplError  # noqa: E402

prefix = sys.argv[1]
repl = Repl([prefix + paths.REPL], paths.header(paths.DEFAULT_IMPORTS), lambda: paths.child_env(prefix))
try:
    repl.start()
except ReplError as err:
    raise SystemExit(f"The archive is incomplete or unreadable: {err}") from None
print(f"The archive imports in {repl.import_s:.1f} s")
repl.stop()
