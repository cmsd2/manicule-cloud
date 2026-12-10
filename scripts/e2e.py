"""End-to-end checks against a deployment, through the same signing code as
manicule-mcp-bridge.  Runs the lean-checking and lean-host spec scenarios and
prints one line per scenario.

    uv run python scripts/e2e.py --url <EndpointUrl> --profile <profile> [scenario ...]
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from typing import Any

import boto3
import click

from manicule_cloud.bridge import Endpoint, region_of

TRIG = "example (x : ℝ) : Real.sin x ^ 2 + Real.cos x ^ 2 = 1 := Real.sin_sq_add_cos_sq x"


class Client:
    def __init__(self, endpoint: Endpoint) -> None:
        self.endpoint = endpoint
        self.next_id = 0

    def call(self, tool: str, **arguments: Any) -> tuple[dict[str, Any], float]:
        self.next_id += 1
        message = {
            "jsonrpc": "2.0",
            "id": self.next_id,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
        began = time.monotonic()
        status, body = self.endpoint.post(json.dumps(message).encode())
        took = time.monotonic() - began
        if status != 200:
            raise RuntimeError(f"HTTP {status}: {body[:300]!r}")
        reply = json.loads(body)
        if "error" in reply:
            raise RuntimeError(f"JSON-RPC error: {reply['error']}")
        return reply["result"], took


def result(reply: dict[str, Any]) -> dict[str, Any]:
    return reply.get("structuredContent") or {}


def text_of(r: dict[str, Any]) -> str:
    return " ".join(m.get("text", "") for m in r.get("messages", []))


SCENARIOS: dict[str, Callable[[Client], tuple[bool, str]]] = {}


def scenario(name: str):
    def register(fn):
        SCENARIOS[name] = fn
        return fn

    return register


@scenario("check-true")
def _(c):
    reply, took = c.call("lean_check", code=TRIG)
    r = result(reply)
    return r.get("ok") is True and not reply.get("isError"), f"ok={r.get('ok')} in {took:.1f}s"


@scenario("check-false")
def _(c):
    r = result(c.call("lean_check", code="example : (2 : ℕ) + 2 = 5 := by norm_num")[0])
    errors = [m for m in r.get("messages", []) if m["severity"] == "error"]
    return r.get("ok") is False and bool(errors) and errors[0]["line"] == 1, text_of(r)[:120]


@scenario("check-sorry")
def _(c):
    r = result(c.call("lean_check", code="theorem t (n : ℕ) : n + 0 = n := by\n  sorry")[0])
    ok = r.get("ok") is True and len(r.get("sorries", [])) == 1 and "n + 0 = n" in r["sorries"][0]["goal"]
    return ok, f"sorries={r.get('sorries')}"


@scenario("check-import")
def _(c):
    r = result(c.call("lean_check", code="import Mathlib.Data.Nat.Basic\nexample : True := trivial")[0])
    return r.get("ok") is False and "Imports are fixed" in text_of(r), text_of(r)[:100]


@scenario("check-independent")
def _(c):
    first = result(c.call("lean_check", code="def manicule_f := 1")[0])
    second = result(c.call("lean_check", code="#check manicule_f")[0])
    ok = first.get("ok") is True and "Unknown identifier `manicule_f`" in text_of(second)
    return ok, text_of(second)[:100]


@scenario("check-timeout")
def _(c):
    r = result(c.call("lean_check", code="example : True := by\n  sleep 70000\n  trivial")[0])
    after = result(c.call("lean_check", code=TRIG)[0])
    return bool(r.get("timed_out")) and after.get(
        "ok"
    ) is True, f"timed_out={r.get('timed_out')}, next ok={after.get('ok')}"


@scenario("verify-correct")
def _(c):
    r = result(c.call("lean_verify", statement="∀ a b : ℕ, a + b = b + a", proof="by intro a b; omega")[0])
    ok = r.get("verified") is True and set(r.get("axioms", [])) <= {"propext", "Classical.choice", "Quot.sound"}
    return ok, f"verified={r.get('verified')} axioms={r.get('axioms')}"


@scenario("verify-sorry")
def _(c):
    r = result(c.call("lean_verify", statement="∀ n : ℕ, n + 0 = n", proof="by\n  intro n\n  sorry")[0])
    return r.get("verified") is False and r.get("reason") == "incomplete", f"reason={r.get('reason')}"


@scenario("verify-native-decide")
def _(c):
    r = result(c.call("lean_verify", statement="(2 : ℕ) + 2 = 4", proof="by native_decide")[0])
    return r.get("verified") is False and r.get("reason") in (
        "axioms",
        "errors",
    ), f"reason={r.get('reason')}: {r.get('detail')}"


@scenario("verify-smuggled")
def _(c):
    r = result(c.call("lean_verify", statement="True", proof="trivial\naxiom manicule_bad : False")[0])
    return r.get("verified") is False and r.get("reason") == "forbidden", r.get("detail", "")[:100]


@scenario("verify-different")
def _(c):
    r = result(c.call("lean_verify", statement="(1 : ℕ) = 2", proof="rfl")[0])
    return r.get("verified") is False and r.get("reason") == "errors", text_of(r)[:100]


def names(reply: dict[str, Any]) -> list[list[str]]:
    return [[entry.split(" : ")[0] for entry in hits] for hits in result(reply).get("results", [])]


@scenario("search-int-even-pow")
def _(c):
    reply, took = c.call("lean_search", queries=[["int", "even", "pow"]], limit=5)
    found = names(reply)
    return not reply.get("isError") and "Int.even_pow" in found[0], f"{found} in {took:.2f}s"


@scenario("search-irrational-sqrt-two")
def _(c):
    reply, took = c.call("lean_search", queries=[["irrational", "sqrt", "two"], ["dvd_of_dvd_pow"]])
    found = names(reply)
    ok = len(found) == 2 and "irrational_sqrt_two" in found[0] and "Nat.Prime.dvd_of_dvd_pow" in found[1]
    return ok, f"{[f[:3] for f in found]} in {took:.2f}s"


@scenario("search-short-and-long")
def _(c):
    # SQLite 3.40.0 crashed on this shape of query (a fragment under 3
    # characters with a longer one)
    reply, took = c.call("lean_search", queries=[["sq", "nonneg"], ["pi", "pos"]], limit=5)
    found = names(reply)
    ok = len(found) == 2 and "sq_nonneg" in found[0] and "Real.pi_pos" in found[1]
    return ok, f"{[f[:3] for f in found]} in {took:.2f}s"


@scenario("semantic-irrational-sqrt-two")
def _(c):
    status = result(c.call("lean_status", start=False)[0]).get("semantic_search", {})
    if status.get("state") != "on":
        return True, f"skipped: semantic search is {status}"
    reply, took = c.call("lean_search", query="Irrational √2", queries=[["irrational", "sqrt"]], limit=5)
    matches = result(reply).get("matches", [])
    top = next((m for m in matches if m["name"] == "irrational_sqrt_two"), None)
    ok = top is not None and top["found_by"] == ["name", "semantic"]
    return ok, f"{[(m['name'], m['found_by']) for m in matches[:3]]} in {took:.2f}s"


@scenario("semantic-off-refused")
def _(c):
    status = result(c.call("lean_status", start=False)[0]).get("semantic_search", {})
    if status.get("state") != "off":
        return True, f"skipped: semantic search is {status}"
    reply, _ = c.call("lean_search", query="Irrational √2")
    return bool(reply.get("isError")) and "isn't configured" in text_of_error(reply), text_of_error(reply)[:100]


def text_of_error(reply: dict[str, Any]) -> str:
    return str(result(reply).get("error", ""))


def maxima(c, *codes: str, ids: list[str] | None = None) -> tuple[dict[str, Any], float]:
    ids = ids or [f"c{i}" for i in range(len(codes))]
    reply, took = c.call("maxima_evaluate", cells=[{"id": i, "code": code} for i, code in zip(ids, codes, strict=True)])
    return reply, took


@scenario("maxima-state")
def _(c):
    reply, took = maxima(c, "f(x) := x^2$", "integrate(f(x), x, 0, 1);")
    r = result(reply)
    return r.get("text") == "1/3" and r.get("id") == "c1", f"{r.get('text')!r} latex={r.get('latex')!r} in {took:.2f}s"


@scenario("maxima-no-state-between-calls")
def _(c):
    maxima(c, "x: 5$", ids=["s1"])
    r = result(maxima(c, "x;", ids=["s2"])[0])
    return r.get("text") == "x", repr(r.get("text"))


@scenario("maxima-first-failure")
def _(c):
    r = result(maxima(c, "1/0;", "2;", ids=["bad", "after"])[0])
    return r.get("ok") is False and r.get("id") == "bad", f"{r.get('id')}: {str(r.get('error'))[:80]}"


@scenario("maxima-labels")
def _(c):
    r = result(maxima(c, "10;", "5;", "%o1 + %;")[0])
    return r.get("text") == "15", repr(r.get("text"))


@scenario("maxima-append")
def _(c):
    base = [f"a{i}: {i}$" for i in range(8)]
    ids = [f"append-{i}" for i in range(9)]
    first = result(maxima(c, *base, ids=ids[:8])[0])
    reply, took = maxima(c, *base, "a3 + a7;", ids=ids)
    r = result(reply)
    ok = r.get("text") == "10" and r.get("reused_cells") == 8
    return ok, f"reused {r.get('reused_cells')} of 9 in {took:.2f}s (first call reused {first.get('reused_cells')})"


@scenario("maxima-plot2d")
def _(c):
    r = result(maxima(c, "plot2d(sin(x), [x, 0, 6])$")[0])
    svg = (r.get("plot") or {}).get("svg", "")
    return svg.lstrip().startswith("<") and "svg" in svg[:400], f"{len(svg)} bytes of SVG"


@scenario("maxima-ax-plots")
def _(c):
    r = result(maxima(c, "ax_draw2d(explicit(sin(x), x, 0, 6))$")[0])
    plotly = (r.get("plot") or {}).get("plotly")
    return isinstance(plotly, dict) and "data" in plotly, f"keys {sorted(plotly) if isinstance(plotly, dict) else r}"


@scenario("maxima-package")
def _(c):
    r = result(maxima(c, "fullsimp(sin(x)^2 + cos(x)^2);")[0])
    return r.get("text") == "1", repr(r.get("text"))


@scenario("maxima-timeout")
def _(c):
    reply, took = maxima(c, "for i thru 10^12 do 1$", ids=["slow"])
    r = result(reply)
    after = result(maxima(c, "2 + 2;", ids=["after-slow"])[0])
    return r.get("ok") is False and after.get(
        "text"
    ) == "4", f"{took:.0f}s: {str(r.get('error'))[:80]}; next {after.get('text')}"


@scenario("maxima-share-lisp")
def _(c):
    # Share packages with Lisp sources (linearalgebra, through jacobian's
    # autoload, and lapack) load from the code compiled at install
    reply, took = maxima(
        c,
        "jacobian([r*sin(theta)*cos(phi), r*sin(theta)*sin(phi), r*cos(theta)], [r, theta, phi])$",
        "trigsimp(determinant(%));",
        ids=["jac", "det"],
    )
    r = result(reply)
    lapack, lapack_took = maxima(c, 'load("lapack")$', "dgeev(matrix([1, 2], [3, 4]));", ids=["lp1", "lp2"])
    ok = r.get("ok") and "r^2" in r.get("text", "") and result(lapack).get("ok") and lapack_took < 10
    return bool(ok), f"{r.get('text')!r} in {took:.2f}s; lapack in {lapack_took:.2f}s"


@scenario("maxima-load-unquoted")
def _(c):
    # aximar quotes a known package's bare name, so a binding of that name
    # can't redirect the load (cmsd2/aximar#153)
    plain = result(maxima(c, "load(linearalgebra)$", "rank(matrix([1, 2], [2, 4]));", ids=["lu1", "lu2"])[0])
    bound = result(
        maxima(c, 'linearalgebra: "/tmp/nefarious.mac"$', "load(linearalgebra)$", "rank(matrix([1, 2], [3, 4]));",
               ids=["lb1", "lb2", "lb3"])[0]
    )  # fmt: skip
    ok = plain.get("text") == "1" and bound.get("text") == "2"
    return (
        ok,
        f"plain {plain.get('text')!r} {plain.get('error', '')}; bound {bound.get('text')!r} {bound.get('error', '')}",
    )


@scenario("maxima-docs")
def _(c):
    r = result(c.call("maxima_docs", query="integrate")[0])
    names = [item.get("name") for item in r.get("results", []) if isinstance(item, dict)]
    return "integrate" in names, f"{names[:5]}"


@scenario("maxima-packages")
def _(c):
    r = result(c.call("maxima_packages", query="fullsimp")[0])
    return "fullsimp" in r.get("installed", []), json.dumps(r)[:120]


@scenario("maxima-isolation-system")
def _(c):
    # aximar-mcp's safety gate refuses system() before the firewall matters
    reply, _ = maxima(c, 'system("curl -sS -m 5 https://example.com");')
    text = json.dumps(result(reply))
    return bool(reply.get("isError")) and "blocked" in text.lower(), text[:160]


@scenario("maxima-isolation-environment")
def _(c):
    code = '[?maxima\\-getenv("AWS_ACCESS_KEY_ID"), ?maxima\\-getenv("AWS_SESSION_TOKEN"), ?maxima\\-getenv("PATH")];'
    text = result(maxima(c, code)[0]).get("text", "")
    return text.startswith("[false,false,") and "/opt/lean/maxima" in text, text[:160]


EVAL_NETWORK = """#eval show IO Unit from do
  let out ← IO.Process.output { cmd := "curl", args := #["-sS", "-m", "5", "URL"] }
  IO.println s!"exit={out.exitCode} out={out.stdout.take 80} err={out.stderr.take 120}\""""


@scenario("isolation-network")
def _(c):
    r = result(c.call("lean_check", code=EVAL_NETWORK.replace("URL", "https://example.com/"))[0])
    text = text_of(r)
    return "exit=0" not in text, text[:200]


@scenario("isolation-metadata")
def _(c):
    r = result(c.call("lean_check", code=EVAL_NETWORK.replace("URL", "http://169.254.169.254/latest/meta-data/"))[0])
    text = text_of(r)
    return "exit=0" not in text, text[:200]


@scenario("isolation-environment")
def _(c):
    code = """#eval show IO Unit from do
  let out ← IO.Process.output { cmd := "env" }
  IO.println out.stdout"""
    r = result(c.call("lean_check", code=code)[0])
    text = text_of(r)
    leaked = [k for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN") if k in text]
    return not leaked and "LEAN_PATH" in text, text.replace("\n", " ")[:200]


@click.command()
@click.option("--url", required=True)
@click.option("--profile", default=None)
@click.argument("names", nargs=-1)
def main(url: str, profile: str | None, names: tuple[str, ...]) -> None:
    session = boto3.Session(profile_name=profile)
    client = Client(Endpoint(url, session, region_of(url) or session.region_name))
    status, took = client.call("lean_status")
    print(f"status: {result(status)} ({took:.1f}s)")
    failures = 0
    for name in names or SCENARIOS:
        try:
            ok, detail = SCENARIOS[name](client)
        except Exception as err:  # noqa: BLE001 - report every scenario
            ok, detail = False, f"{type(err).__name__}: {err}"
        failures += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}", flush=True)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
