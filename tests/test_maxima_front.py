from __future__ import annotations

import io
import json

import pytest
from test_front import FakeAws, call, make_tools

AXIMAR_RESULT = {
    "cell_id": "b",
    "text_output": "",
    "text_plain": "1/3",
    "latex": "\\\\frac{1}{3}",
    "plot_svg": None,
    "plot_data": None,
    "image_png": None,
    "error": None,
    "is_error": False,
    "duration_ms": 12,
    "output_label": "%o2",
    "execution_count": 2,
    "reused_cells": 1,
}


class FakeMaxima(FakeAws):
    """FakeAws whose forwarder also fronts aximar-mcp on /mcp."""

    def __init__(self, *args, maxima: str = "installed", alive: bool = True, result: dict | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.maxima = maxima
        self.alive = alive
        self.result = result or AXIMAR_RESULT
        self.mcp_calls: list[dict] = []

    def invoke(self, FunctionName, Payload):  # noqa: N803
        event = json.loads(Payload)
        if event["path"] == "/health":
            self.forwarded.append(event)
            state = self.health_states.pop(0) if len(self.health_states) > 1 else self.health_states[0]
            body = {"state": state, "maxima": self.maxima}
            return {"Payload": io.BytesIO(json.dumps({"status": 200, "body": body}).encode())}
        if event["path"] == "/mcp":
            self.mcp_calls.append(event["body"])
            if not self.alive:
                return {"Payload": io.BytesIO(json.dumps({"status": 0, "error": "refused"}).encode())}
            message = event["body"]
            if message["method"] == "ping":
                reply = {"jsonrpc": "2.0", "id": 1, "result": {}}
            else:
                name = message["params"]["name"]
                payload = {
                    "evaluate_cells": self.result,
                    "search_functions": {"results": [{"name": "invert", "signature": "invert(M)"}]},
                    "get_function_docs": {"name": "invert", "body": "Returns the inverse."},
                    "search_packages": {"results": [{"name": "distrib"}]},
                    "list_packages": [{"name": "distrib"}, {"name": "fft"}],
                }[name]
                reply = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {"content": [{"type": "text", "text": json.dumps(payload)}]},
                }
            return {"Payload": io.BytesIO(json.dumps({"status": 200, "body": reply}).encode())}
        return super().invoke(FunctionName, Payload)


@pytest.fixture(autouse=True)
def maxima_on(monkeypatch):
    monkeypatch.setenv("MAXIMA", "on")
    monkeypatch.setenv("MAXIMA_PACKAGES", "ax-plots,fullsimp,polyfit")


def tool(tools, name: str, arguments: dict) -> dict:
    return call(tools, {"method": "tools/call", "params": {"name": name, "arguments": arguments}})["result"]


CELLS = [{"id": "a", "code": "f(x) := x^2$"}, {"id": "b", "code": "integrate(f(x), x, 0, 1);"}]


class TestEvaluate:
    def test_result_reshaped(self):
        aws = FakeMaxima("running", health=["starting"])
        result = tool(make_tools(aws), "maxima_evaluate", {"cells": CELLS})
        assert result["structuredContent"] == {
            "id": "b",
            "ok": True,
            "text": "1/3",
            "latex": "\\\\frac{1}{3}",
            "elapsed_s": 0.012,
            "reused_cells": 1,
        }
        [sent] = [m for m in aws.mcp_calls if m["method"] == "tools/call"]
        assert sent["params"] == {"name": "evaluate_cells", "arguments": {"cells": CELLS}}

    def test_does_not_wait_for_lean(self):
        # Lean is still starting; Maxima answers
        aws = FakeMaxima("running", health=["starting"])
        assert not tool(make_tools(aws), "maxima_evaluate", {"cells": CELLS}).get("isError")

    def test_starts_a_stopped_instance(self):
        aws = FakeMaxima("stopped", health=["starting"])
        assert not tool(make_tools(aws), "maxima_evaluate", {"cells": CELLS}).get("isError")
        assert aws.started == 1

    def test_error_cell(self):
        aws = FakeMaxima(
            "running",
            health=["ready"],
            result={**AXIMAR_RESULT, "cell_id": "a", "is_error": True, "error": "Division by 0", "text_plain": None},
        )
        content = tool(make_tools(aws), "maxima_evaluate", {"cells": CELLS})["structuredContent"]
        assert content["id"] == "a" and content["ok"] is False and content["error"] == "Division by 0"

    def test_svg_plot(self):
        aws = FakeMaxima("running", health=["ready"], result={**AXIMAR_RESULT, "plot_svg": "<svg/>"})
        assert tool(make_tools(aws), "maxima_evaluate", {"cells": CELLS})["structuredContent"]["plot"] == {
            "svg": "<svg/>"
        }

    def test_plotly_plot(self):
        aws = FakeMaxima("running", health=["ready"], result={**AXIMAR_RESULT, "plot_data": '{"data": []}'})
        assert tool(make_tools(aws), "maxima_evaluate", {"cells": CELLS})["structuredContent"]["plot"] == {
            "plotly": {"data": []}
        }

    def test_oversized_plot_left_out(self):
        aws = FakeMaxima("running", health=["ready"], result={**AXIMAR_RESULT, "plot_svg": "x" * (3 * 2**20)})
        content = tool(make_tools(aws), "maxima_evaluate", {"cells": CELLS})["structuredContent"]
        assert "plot" not in content and "over 2 MB" in content["plot_error"]

    @pytest.mark.parametrize(
        "cells",
        [
            [],
            [{"id": "a"}],
            [{"id": "a", "code": "1;"}, {"id": "a", "code": "2;"}],
            [{"id": "", "code": "1;"}],
            [{"id": "a", "code": "x" * (65 * 1024)}],
            [{"id": "a", "code": "1;", "extra": 1}],
            "1+1;",
        ],
    )
    def test_refused_before_reaching_maxima(self, cells):
        aws = FakeMaxima("running", health=["ready"])
        result = tool(make_tools(aws), "maxima_evaluate", {"cells": cells})
        assert result["isError"] and not aws.mcp_calls

    def test_installing(self):
        aws = FakeMaxima("running", health=["ready"], maxima="installing")
        result = tool(make_tools(aws), "maxima_evaluate", {"cells": CELLS})
        assert result["isError"] and result["structuredContent"]["state"] == "installing"

    def test_server_not_answering_times_out(self):
        aws = FakeMaxima("running", health=["ready"], alive=False)
        result = tool(make_tools(aws), "maxima_evaluate", {"cells": CELLS})
        assert result["isError"] and result["structuredContent"]["state"] == "timeout"


class TestDocsAndPackages:
    def test_search(self):
        aws = FakeMaxima("running", health=["ready"])
        content = tool(make_tools(aws), "maxima_docs", {"query": "matrix inverse"})["structuredContent"]
        assert content["results"][0]["name"] == "invert"

    def test_one_function(self):
        aws = FakeMaxima("running", health=["ready"])
        content = tool(make_tools(aws), "maxima_docs", {"function": "invert"})["structuredContent"]
        assert content["documentation"]["body"] == "Returns the inverse."

    def test_query_or_function(self):
        aws = FakeMaxima("running", health=["ready"])
        assert tool(make_tools(aws), "maxima_docs", {})["isError"]
        assert tool(make_tools(aws), "maxima_docs", {"query": "a", "function": "b"})["isError"]

    def test_packages(self):
        aws = FakeMaxima("running", health=["ready"])
        content = tool(make_tools(aws), "maxima_packages", {"query": "full"})["structuredContent"]
        assert content["installed"] == ["fullsimp"] and content["share_packages"] == [{"name": "distrib"}]


class TestListingAndStatus:
    def test_listed_when_on(self):
        names = [t["name"] for t in call(make_tools(FakeMaxima()), {"method": "tools/list"})["result"]["tools"]]
        assert {"maxima_evaluate", "maxima_docs", "maxima_packages"} <= set(names)

    def test_hidden_and_refused_when_off(self, monkeypatch):
        monkeypatch.setenv("MAXIMA", "off")
        tools = make_tools(FakeMaxima())
        names = [t["name"] for t in call(tools, {"method": "tools/list"})["result"]["tools"]]
        assert not any(n.startswith("maxima_") for n in names)
        reply = call(tools, {"method": "tools/call", "params": {"name": "maxima_evaluate", "arguments": {}}})
        assert reply["error"]["code"] == -32602

    @pytest.mark.parametrize(
        ("maxima", "alive", "expected"),
        [("installed", True, "ready"), ("installed", False, "starting"), ("installing", True, "installing")],
    )
    def test_status(self, maxima, alive, expected):
        aws = FakeMaxima("running", health=["ready"], maxima=maxima, alive=alive)
        assert tool(make_tools(aws), "lean_status", {})["structuredContent"]["maxima"] == expected

    def test_status_when_stopped(self):
        aws = FakeMaxima("stopped")
        assert tool(make_tools(aws), "lean_status", {"start": False})["structuredContent"]["maxima"] == "stopped"


def test_status_reports_maxima_ready_while_lean_starts():
    aws = FakeMaxima("running", health=["starting"])
    content = tool(make_tools(aws), "lean_status", {"start": False})["structuredContent"]
    assert content["state"] == "starting" and content["maxima"] == "ready"
