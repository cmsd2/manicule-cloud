"""A stand-in for the Lean REPL that speaks its protocol: JSON commands
separated by blank lines, one JSON reply per command followed by a blank
line.  Behaviour is chosen by words in the command:

- a `module` header: imports (env 0); "BADIMPORT" in it fails the import
- "SLEEP": never answers
- "CRASH": exits
- "ERROR": an error message
- "sorry": a sorry with a goal
- anything else: a new environment
"""

import json
import sys
import time

env = 0
buffer = ""
for line in sys.stdin:
    if line.strip():
        buffer += line
        continue
    if not buffer.strip():
        continue
    command = json.loads(buffer)
    buffer = ""
    cmd = command["cmd"]
    if cmd.startswith("module"):
        reply = {"messages": [{"severity": "error", "data": "unknown module"}]} if "BADIMPORT" in cmd else {"env": 0}
    elif "SLEEP" in cmd:
        time.sleep(3600)
    elif "CRASH" in cmd:
        sys.exit(1)
    elif cmd.startswith("#check"):
        reply = {"env": 0, "messages": [{"severity": "info", "data": "Real.sin : ℝ → ℝ"}]}
    else:
        env += 1
        reply = {"env": env}
        if "ERROR" in cmd:
            reply["messages"] = [{"severity": "error", "pos": {"line": 1, "column": 0}, "data": "type mismatch"}]
        if "sorry" in cmd:
            reply["sorries"] = [{"pos": {"line": 2, "column": 4}, "goal": "⊢ False"}]
    sys.stdout.write(json.dumps(reply, indent=1) + "\n\n")
    sys.stdout.flush()
