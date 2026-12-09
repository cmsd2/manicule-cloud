"""Write the files a header's import needs: every file Lean maps, plus the
other files of the same modules, plus the REPL binary."""

import os
import subprocess
import sys

sys.path.insert(0, "/var/task")
import app  # noqa: E402

header = sys.argv[1]
p = subprocess.Popen(
    [app.REPL],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=open("/tmp/e", "w"),
    text=True,
    env=app.child_env(),
    cwd="/tmp",
)
app.state["proc"] = p
r = app.send({"cmd": header})
assert "env" in r, r
mapped = set()
for line in open(f"/proc/{p.pid}/maps"):
    parts = line.split()
    if len(parts) >= 6 and parts[5].startswith("/opt"):
        mapped.add(parts[5])
p.kill()
suffixes = (".olean.private", ".olean.server", ".olean", ".ir", ".sig")
stems = set()
for path in mapped:
    for s in suffixes:
        if path.endswith(s):
            stems.add(path[: -len(s)])
            break
files = set(mapped)
for stem in stems:
    for s in suffixes:
        if os.path.exists(stem + s):
            files.add(stem + s)
files.add(app.REPL)
total = sum(os.path.getsize(f) for f in files)
print(f"{len(mapped)} mapped, {len(files)} files, {total >> 20} MB", file=sys.stderr)
print("\n".join(sorted(files)))
