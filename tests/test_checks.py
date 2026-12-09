from __future__ import annotations

from typing import Any

import pytest

from lean_server import checks
from lean_server.repl import ReplError, ReplTimeout


class FakeLean:
    """Answers checks.run calls from a script: replies keyed by a substring of
    the command, and #print axioms answered with `axioms`."""

    def __init__(self, replies: dict[str, Any] | None = None, axioms: str | None = None) -> None:
        self.replies = replies or {}
        self.axioms = axioms
        self.commands: list[tuple[str, int | None]] = []

    def __call__(self, cmd: str, timeout: float, env: int | None) -> dict[str, Any]:
        self.commands.append((cmd, env))
        if cmd.startswith("#print axioms"):
            return {"env": 9, "messages": [{"severity": "info", "data": self.axioms or ""}]}
        for key, reply in self.replies.items():
            if key in cmd:
                if isinstance(reply, Exception):
                    raise reply
                return reply
        return {"env": 5}


STANDARD = "'manicule_target' depends on axioms: [propext, Classical.choice, Quot.sound]"


class TestCheck:
    def test_success(self):
        result = checks.check(FakeLean(), "example : True := trivial")
        assert result["ok"] and result["messages"] == [] and result["sorries"] == []

    def test_error_message_with_position(self):
        lean = FakeLean(
            {
                "5": {
                    "env": 5,
                    "messages": [{"severity": "error", "pos": {"line": 1, "column": 30}, "data": "unsolved goals"}],
                }
            }
        )
        result = checks.check(lean, "example : (2 : ℕ) + 2 = 5 := by norm_num")
        assert not result["ok"]
        assert result["messages"] == [{"severity": "error", "line": 1, "column": 30, "text": "unsolved goals"}]

    def test_sorry_is_a_warning_with_its_goal(self):
        lean = FakeLean(
            {
                "sorry": {
                    "env": 5,
                    "messages": [
                        {"severity": "warning", "pos": {"line": 1, "column": 0}, "data": "declaration uses 'sorry'"}
                    ],
                    "sorries": [{"pos": {"line": 1, "column": 20}, "goal": "⊢ 1 = 1"}],
                }
            }
        )
        result = checks.check(lean, "theorem t : 1 = 1 := sorry")
        assert result["ok"] and result["sorries"] == [{"line": 1, "column": 20, "goal": "⊢ 1 = 1"}]

    @pytest.mark.parametrize(
        "code",
        [
            "import Mathlib.Data.Nat.Basic\nexample : True := trivial",
            "module\nexample : True := trivial",
            "public import Mathlib",
        ],
    )
    def test_import_lines_are_refused(self, code):
        lean = FakeLean()
        result = checks.check(lean, code)
        assert not result["ok"] and "Imports are fixed" in result["messages"][0]["text"]
        assert lean.commands == []

    def test_runs_from_the_import_environment(self):
        lean = FakeLean()
        checks.check(lean, "def f := 1")
        assert lean.commands == [("def f := 1", None)]

    def test_timeout(self):
        result = checks.check(FakeLean({"loop": ReplTimeout("slow")}), "loop")
        assert not result["ok"] and result["timed_out"] and "60 s" in result["messages"][0]["text"]

    def test_lean_crash(self):
        result = checks.check(FakeLean({"boom": ReplError("The REPL exited")}), "boom")
        assert not result["ok"] and "exited" in result["messages"][0]["text"]

    def test_input_limit(self):
        with pytest.raises(checks.Refused, match="64 KB"):
            checks.check(FakeLean(), "x" * (64 * 1024 + 1))

    def test_output_limit(self):
        big = [{"severity": "info", "pos": {"line": i, "column": 0}, "data": "y" * 1000} for i in range(100)]
        result = checks.check(FakeLean({"many": {"env": 5, "messages": big}}), "many")
        assert result["truncated"] and len(result["messages"]) == 65


class TestGuard:
    @pytest.mark.parametrize(
        "text",
        [
            "by\n  trivial\naxiom bad : False",
            "trivial\ntheorem other : True := trivial",
            "by simp\n#eval 1",
            "by\n  exact h\n@[simp] lemma x : True := trivial",
            'macro "x" : tactic => `(tactic| rfl)',
            "by native_decide\ninstance : Foo := ⟨⟩",
            "fun _ => rfl\nend",
            "x\nopaque o : Nat",
            "True := trivial\nexample : False := sorry",
            "by run_tac (pure ())\nrun_cmd pure ()",
            "#print axioms manicule_target",
            'by\n  exact (by decide : True)\nnotation "⊥" => False',
        ],
    )
    def test_command_keywords(self, text):
        assert checks.guard(text)

    @pytest.mark.parametrize(
        "text",
        [
            "by intro a b; omega",
            "fun a b => Nat.add_comm a b",
            "by\n  have h : 1 = 1 := rfl\n  exact h",
            "by simp [Real.sin_sq_add_cos_sq]",
            "by\n  open Real in exact sin_sq_add_cos_sq x",
            "Nat.le_refl _",
            "by rcases h with ⟨x, hx⟩ <;> simp_all",
            "∀ a b : ℕ, a + b = b + a",
            "Set.mem_def",
            "by exact h.end_le",
            "by exact Nat.instDecidableEq",
            "by exact theorem_name'.symm",
        ],
    )
    def test_ordinary_proofs_pass(self, text):
        assert checks.guard(text) is None


class TestParseAxioms:
    def test_standard(self):
        assert checks.parse_axioms(STANDARD) == ["propext", "Classical.choice", "Quot.sound"]

    def test_none(self):
        assert checks.parse_axioms("'manicule_target' does not depend on any axioms") == []

    def test_wrapped_over_lines(self):
        assert checks.parse_axioms("depends on axioms: [propext,\n sorryAx]") == ["propext", "sorryAx"]

    def test_unrecognised(self):
        assert checks.parse_axioms("unknown constant") is None


class TestVerify:
    def test_verified(self):
        lean = FakeLean(axioms=STANDARD)
        result = checks.verify(lean, "∀ a b : ℕ, a + b = b + a", "by intro a b; omega")
        assert result["verified"] and result["axioms"] == ["propext", "Classical.choice", "Quot.sound"]
        assert lean.commands[0][0] == "theorem manicule_target :\n∀ a b : ℕ, a + b = b + a :=\nby intro a b; omega"
        # The axioms are read from the environment the theorem was added to
        assert lean.commands[1] == ("#print axioms manicule_target", 5)

    def test_no_axioms_is_verified(self):
        result = checks.verify(FakeLean(axioms="'manicule_target' does not depend on any axioms"), "True", "trivial")
        assert result["verified"] and result["axioms"] == []

    def test_sorry(self):
        lean = FakeLean({"sorry": {"env": 5, "sorries": [{"pos": {"line": 3, "column": 0}, "goal": "⊢ True"}]}})
        result = checks.verify(lean, "True", "sorry")
        assert not result["verified"] and result["reason"] == "incomplete"

    def test_sorry_reported_only_through_axioms(self):
        result = checks.verify(FakeLean(axioms="depends on axioms: [sorryAx]"), "True", "by exact?")
        assert not result["verified"] and result["reason"] == "incomplete"

    def test_native_decide(self):
        lean = FakeLean(axioms="depends on axioms: [propext, Lean.ofReduceBool]")
        result = checks.verify(lean, "2 + 2 = 4", "by native_decide")
        assert not result["verified"] and result["reason"] == "axioms" and "Lean.ofReduceBool" in result["detail"]

    def test_smuggled_declaration(self):
        lean = FakeLean(axioms=STANDARD)
        result = checks.verify(lean, "True", "trivial\naxiom bad : False")
        assert not result["verified"] and result["reason"] == "forbidden" and "axiom" in result["detail"]
        assert lean.commands == []

    def test_forbidden_word_in_statement(self):
        result = checks.verify(FakeLean(), "True := trivial\ntheorem x : False", "sorry")
        assert result["reason"] == "forbidden" and "statement" in result["detail"]

    def test_different_statement(self):
        lean = FakeLean(
            {
                "rfl": {
                    "env": 5,
                    "messages": [{"severity": "error", "pos": {"line": 3, "column": 0}, "data": "type mismatch"}],
                }
            }
        )
        result = checks.verify(lean, "1 = 2", "rfl")
        assert not result["verified"] and result["reason"] == "errors"
        assert result["messages"][0]["text"] == "type mismatch"

    def test_timeout(self):
        result = checks.verify(FakeLean({"slow": ReplTimeout("x")}), "True", "by slow")
        assert not result["verified"] and result["reason"] == "timeout"
