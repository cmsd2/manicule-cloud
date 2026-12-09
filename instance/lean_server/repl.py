"""One Lean REPL process: started with an import header, sent JSON commands,
and replaced when it times out, exits or has answered too many checks.

The REPL (leanprover-community/repl) reads one JSON command per blank-line
separated block and answers with one JSON object followed by a blank line.
"""

from __future__ import annotations

import json
import os
import selectors
import signal
import subprocess
import time
from typing import Any, Callable


class ReplError(RuntimeError):
    """The REPL failed: it exited, or answered something that isn't JSON."""


class ReplTimeout(ReplError):
    """A command took longer than its limit; the REPL was killed."""


class Repl:
    def __init__(
        self,
        command: list[str],
        header: str,
        env: Callable[[], dict[str, str]],
        import_timeout: float = 300.0,
        max_checks: int = 200,
        probe: str | None = "#check Real.sin",
    ) -> None:
        self.command = command
        self.header = header
        self.env = env
        self.import_timeout = import_timeout
        self.max_checks = max_checks
        self.probe = probe
        self.proc: subprocess.Popen[bytes] | None = None
        self.base_env: int | None = None
        self.checks = 0
        self.import_s: float | None = None
        self.starts = 0

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> None:
        """Start the REPL and import the header.  The import environment is
        the base every check starts from."""
        self.stop()
        began = time.monotonic()
        self.proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=self.env(),
            cwd="/tmp",
            start_new_session=True,
        )
        self.starts += 1
        reply = self._send({"cmd": self.header}, self.import_timeout)
        if "env" not in reply or _errors(reply):
            self.stop()
            raise ReplError(f"Importing failed: {_errors(reply) or reply}")
        self.base_env = reply["env"]
        # A failed import can still return an environment, empty and without
        # an error, so check that the imports are really there
        if self.probe:
            probe = self._send({"cmd": self.probe, "env": self.base_env}, self.import_timeout)
            if _errors(probe):
                self.stop()
                raise ReplError(f"The imports aren't loaded: {_errors(probe)}")
        self.checks = 0
        self.import_s = time.monotonic() - began

    def stop(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                # A group that has just exited can answer EPERM (macOS) or
                # ESRCH: either way it's gone
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except OSError:
                    pass
            self.proc.wait()
        self.proc = None
        self.base_env = None

    def run(self, cmd: str, timeout: float, env: int | None = None) -> dict[str, Any]:
        """Run cmd from the import environment (or env), starting or
        replacing the REPL first if needed."""
        if not self.alive or self.checks >= self.max_checks:
            self.start()
        self.checks += 1
        return self._send({"cmd": cmd, "env": self.base_env if env is None else env}, timeout)

    def _send(self, command: dict[str, Any], timeout: float) -> dict[str, Any]:
        assert self.proc is not None and self.proc.stdin is not None and self.proc.stdout is not None
        try:
            self.proc.stdin.write(json.dumps(command).encode() + b"\n\n")
            self.proc.stdin.flush()
        except BrokenPipeError:
            self.stop()
            raise ReplError("The REPL exited") from None
        deadline = time.monotonic() + timeout
        buffer = b""
        fd = self.proc.stdout.fileno()
        with selectors.DefaultSelector() as selector:
            selector.register(fd, selectors.EVENT_READ)
            while True:
                end = buffer.find(b"\n\n")
                if end >= 0 and buffer[:end].strip():
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    self.stop()
                    raise ReplTimeout(f"No answer within {timeout:g} s")
                if not selector.select(left):
                    continue
                chunk = os.read(fd, 1 << 16)
                if not chunk:
                    self.stop()
                    raise ReplError("The REPL exited")
                buffer += chunk
                if buffer.startswith(b"\n"):
                    buffer = buffer.lstrip(b"\n")
        try:
            return json.loads(buffer[:end])
        except ValueError:
            self.stop()
            raise ReplError(f"The REPL answered something that isn't JSON: {buffer[:200]!r}") from None


def _errors(reply: dict[str, Any]) -> list[str]:
    return [m.get("data", "") for m in reply.get("messages", []) if m.get("severity") == "error"]
