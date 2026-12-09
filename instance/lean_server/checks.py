"""lean_check and lean_verify: turning requests into REPL commands and REPL
replies into results.  See the lean-checking spec."""

from __future__ import annotations

import re
import time
from typing import Any, Callable

from .repl import ReplError, ReplTimeout

CHECK_TIMEOUT = 60.0
MAX_INPUT = 64 * 1024
MAX_OUTPUT = 64 * 1024
STANDARD_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
TARGET = "manicule_target"

# Any line that would change the imports.  Imports are fixed per check.
IMPORT_LINE = re.compile(r"^\s*(import|public\s+import|meta\s+import|module)\b", re.MULTILINE)

# Every Lean command starts with a keyword: rejecting all the ones that
# declare something, extend the syntax or run code means a statement or proof
# can't add a declaration or change how `#print axioms` is parsed.  The rest
# (such as `open`) are harmless after the theorem.  Matched as whole tokens.
FORBIDDEN_WORDS = (
    "theorem lemma def abbrev instance example axiom opaque structure class inductive mutual "
    "macro macro_rules syntax elab elab_rules notation infix infixl infixr prefix postfix "
    "declare_syntax_cat attribute initialize builtin_initialize unsafe implemented_by extern "
    "run_cmd run_elab run_meta namespace section end universe variable"
).split()
FORBIDDEN = re.compile(r"(?<![\w.'])(" + "|".join(FORBIDDEN_WORDS) + r")(?![\w'])|@\[|#[a-z_]+")

IMPORTS_FIXED = "Imports are fixed: remove import and module lines, and use full_mathlib for all of Mathlib"

Run = Callable[[str, float, "int | None"], dict]


class Refused(ValueError):
    """A request refused before running anything."""


def _limit(name: str, text: Any) -> str:
    if not isinstance(text, str):
        raise Refused(f"{name} must be a string")
    if len(text.encode()) > MAX_INPUT:
        raise Refused(f"{name} is longer than {MAX_INPUT // 1024} KB")
    return text


def messages(reply: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    """Lean's messages as results show them, cut to MAX_OUTPUT in total."""
    out, total, truncated = [], 0, False
    for m in reply.get("messages", []):
        item = {
            "severity": m.get("severity"),
            "line": m.get("pos", {}).get("line"),
            "column": m.get("pos", {}).get("column"),
            "text": m.get("data", ""),
        }
        total += len(item["text"].encode())
        if total > MAX_OUTPUT:
            truncated = True
            break
        out.append(item)
    return out, truncated


def sorries(reply: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"line": s.get("pos", {}).get("line"), "column": s.get("pos", {}).get("column"), "goal": s.get("goal", "")}
        for s in reply.get("sorries", [])
    ]


def check(run: Run, code: Any) -> dict[str, Any]:
    code = _limit("code", code)
    if IMPORT_LINE.search(code):
        return _failed(IMPORTS_FIXED, time.monotonic())
    began = time.monotonic()
    try:
        reply = run(code, CHECK_TIMEOUT, None)
    except ReplTimeout:
        return _failed(f"The check took longer than {CHECK_TIMEOUT:g} s and was stopped", began, timed_out=True)
    except ReplError as err:
        return _failed(f"Lean failed during the check: {err}", began)
    found, truncated = messages(reply)
    result = {
        "ok": not any(m["severity"] == "error" for m in found),
        "messages": found,
        "sorries": sorries(reply),
        "elapsed_s": round(time.monotonic() - began, 3),
    }
    if truncated:
        result["truncated"] = True
    return result


def _failed(text: str, began: float, timed_out: bool = False) -> dict[str, Any]:
    result = {
        "ok": False,
        "messages": [{"severity": "error", "line": None, "column": None, "text": text}],
        "sorries": [],
        "elapsed_s": round(time.monotonic() - began, 3),
    }
    if timed_out:
        result["timed_out"] = True
    return result


def guard(text: str) -> str | None:
    """The first forbidden keyword in text, or None."""
    found = FORBIDDEN.search(text)
    return found.group(0) if found else None


AXIOMS = re.compile(r"depends on axioms: \[(.*?)\]", re.DOTALL)


def parse_axioms(text: str) -> list[str] | None:
    """The axioms `#print axioms` reported, [] for none, or None if the text
    isn't its output."""
    if "does not depend on any axioms" in text:
        return []
    found = AXIOMS.search(text)
    if not found:
        return None
    return [name.strip() for name in found.group(1).split(",") if name.strip()]


def source(statement: str, proof: str) -> str:
    return f"theorem {TARGET} :\n{statement} :=\n{proof}"


USED_CONSTANTS = f"""#eval show Lean.Elab.Command.CommandElabM Unit from do
  let c ← Lean.getConstInfo `{TARGET}
  for n in c.value!.getUsedConstants do
    IO.println n"""


def used_constants(run: Run, env: Any) -> list[str]:
    """The constants a verified proof's term uses, for semantic search's
    queue.  Empty if Lean can't say."""
    try:
        reply = run(USED_CONSTANTS, CHECK_TIMEOUT, env)
    except ReplError:
        return []
    text = "\n".join(m.get("data", "") for m in reply.get("messages", []) if m.get("severity") == "info")
    return sorted({line.strip() for line in text.splitlines() if line.strip() and line.strip() != TARGET})


def verify(run: Run, statement: Any, proof: Any, used: list[str] | None = None) -> dict[str, Any]:
    """used, if given, receives the constants a verified proof uses."""
    statement = _limit("statement", statement)
    proof = _limit("proof", proof)
    for name, text in (("statement", statement), ("proof", proof)):
        word = guard(text)
        if word:
            return _unverified(
                f"The {name} contains `{word}`: a statement or proof may not declare anything, "
                "change Lean's syntax or run commands",
                "forbidden",
            )
        if IMPORT_LINE.search(text):
            return _unverified(f"The {name} contains an import or module line: imports are fixed", "forbidden")
    began = time.monotonic()
    try:
        reply = run(source(statement, proof), CHECK_TIMEOUT, None)
    except ReplTimeout:
        return _unverified(f"The check took longer than {CHECK_TIMEOUT:g} s and was stopped", "timeout", began)
    except ReplError as err:
        return _unverified(f"Lean failed during the check: {err}", "lean_failed", began)
    found, truncated = messages(reply)
    result: dict[str, Any] = {"messages": found, "sorries": sorries(reply)}
    if truncated:
        result["truncated"] = True
    if any(m["severity"] == "error" for m in found):
        return {**_unverified("The proof doesn't compile against the statement", "errors", began), **result}
    if result["sorries"]:
        return {**_unverified("The proof is incomplete: it uses sorry", "incomplete", began), **result}
    try:
        printed = run(f"#print axioms {TARGET}", CHECK_TIMEOUT, reply.get("env"))
    except ReplError as err:
        return {**_unverified(f"Couldn't list the theorem's axioms: {err}", "lean_failed", began), **result}
    text = "\n".join(m.get("data", "") for m in printed.get("messages", []))
    axioms = parse_axioms(text)
    if axioms is None:
        return {**_unverified(f"Couldn't read the theorem's axioms from: {text[:200]}", "lean_failed", began), **result}
    result["axioms"] = axioms
    if "sorryAx" in axioms:
        return {**_unverified("The proof is incomplete: it uses sorry", "incomplete", began), **result}
    extra = sorted(set(axioms) - STANDARD_AXIOMS)
    if extra:
        return {
            **_unverified(
                f"The proof depends on axioms beyond Lean's standard three: {', '.join(extra)}", "axioms", began
            ),
            **result,
        }
    if used is not None:
        used.extend(used_constants(run, reply.get("env")))
    return {
        "verified": True,
        "reason": "verified",
        "detail": "The proof proves the statement",
        **result,
        "elapsed_s": round(time.monotonic() - began, 3),
    }


def _unverified(detail: str, reason: str, began: float | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {"verified": False, "reason": reason, "detail": detail}
    if began is not None:
        result["elapsed_s"] = round(time.monotonic() - began, 3)
    return result
