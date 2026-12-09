from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from lean_server.repl import Repl, ReplError, ReplTimeout

FAKE = [sys.executable, str(Path(__file__).with_name("fake_repl.py"))]


def repl(header: str = "module\n\npublic import Mathlib.Tactic", **kwargs) -> Repl:
    return Repl(FAKE, header, lambda: {"PATH": os.environ["PATH"]}, import_timeout=5, **kwargs)


class TestStart:
    def test_imports_then_runs_from_the_import_environment(self):
        r = repl()
        try:
            reply = r.run("example : True := trivial", 5)
            assert r.alive and r.base_env == 0 and reply["env"] == 1
        finally:
            r.stop()

    def test_failed_import(self):
        r = repl("module\n\npublic import BADIMPORT")
        with pytest.raises(ReplError, match="Importing failed"):
            r.start()
        assert not r.alive


class TestFailures:
    def test_timeout_kills_and_the_next_check_restarts(self):
        r = repl()
        try:
            with pytest.raises(ReplTimeout):
                r.run("SLEEP", 0.5)
            assert not r.alive
            assert r.run("example : True := trivial", 5)["env"] == 1
            assert r.starts == 2
        finally:
            r.stop()

    def test_crash_and_recovery(self):
        r = repl()
        try:
            with pytest.raises(ReplError, match="exited"):
                r.run("CRASH", 5)
            assert r.run("fine", 5)["env"] == 1
        finally:
            r.stop()


class TestRestartLimit:
    def test_replaced_after_max_checks(self):
        r = repl(max_checks=3)
        try:
            for _ in range(3):
                r.run("x", 5)
            assert r.starts == 1
            r.run("x", 5)
            assert r.starts == 2 and r.checks == 1
        finally:
            r.stop()
