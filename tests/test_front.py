from __future__ import annotations

import base64
import io
import json
from typing import Any

import pytest

from manicule_front import mcp
from manicule_front.handler import handler
from manicule_front.instance import InstanceControl
from manicule_front.tools import LeanTools


@pytest.fixture(autouse=True)
def maxima_off(monkeypatch):
    """These tests are about Lean; test_maxima_front.py turns Maxima on."""
    monkeypatch.setenv("MAXIMA", "off")


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class FakeAws:
    """EC2, Lambda (the forwarder) and SSM, with an instance that runs and
    becomes healthy after a set number of describe calls."""

    def __init__(self, state: str = "stopped", health: list[str] | None = None, boot_polls: int = 3) -> None:
        self.instance_state = state
        self.health_states = list(health or ["starting", "ready"])
        self.boot_polls = boot_polls
        self.started = 0
        self.forwarded: list[dict[str, Any]] = []
        self.params: dict[str, str] = {}
        self.puts = 0
        self.check_reply: dict[str, Any] = {"status": 200, "body": {"ok": True, "messages": []}}

    # EC2
    def describe_instances(self, InstanceIds):  # noqa: N803
        if self.instance_state == "pending":
            self.boot_polls -= 1
            if self.boot_polls <= 0:
                self.instance_state = "running"
        return {"Reservations": [{"Instances": [{"State": {"Name": self.instance_state}}]}]}

    def start_instances(self, InstanceIds):  # noqa: N803
        self.started += 1
        self.instance_state = "pending"

    # Lambda
    def invoke(self, FunctionName, Payload):  # noqa: N803
        event = json.loads(Payload)
        self.forwarded.append(event)
        if event["path"] == "/health":
            state = self.health_states.pop(0) if len(self.health_states) > 1 else self.health_states[0]
            body = {"state": state}
            if state == "failed":
                body["error"] = "The imports aren't loaded"
            result = {"status": 200, "body": body}
        else:
            result = self.check_reply
        return {"Payload": io.BytesIO(json.dumps(result).encode())}

    # SSM
    def put_parameter(self, Name, Value, Type, Overwrite):  # noqa: N803
        self.params[Name] = Value
        self.puts += 1


def make_tools(aws: FakeAws, clock: Clock | None = None) -> LeanTools:
    clock = clock or Clock()
    control = InstanceControl(aws, aws, aws, "i-1", "forwarder", "/activity", clock=clock, sleep=clock.sleep)
    return LeanTools(control)


def call(tools: LeanTools, message: dict) -> dict:
    return mcp.handle({"jsonrpc": "2.0", "id": 1, **message}, tools)


class TestProtocol:
    def test_initialize(self):
        reply = call(make_tools(FakeAws()), {"method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
        result = reply["result"]
        assert result["protocolVersion"] == "2025-06-18"
        assert result["capabilities"] == {"tools": {"listChanged": False}}
        assert result["serverInfo"]["name"] == "manicule-cloud-lean"

    def test_unknown_protocol_version_gets_the_latest(self):
        reply = call(make_tools(FakeAws()), {"method": "initialize", "params": {"protocolVersion": "1999-01-01"}})
        assert reply["result"]["protocolVersion"] == mcp.SUPPORTED_VERSIONS[0]

    def test_tools_list(self):
        tools = call(make_tools(FakeAws()), {"method": "tools/list"})["result"]["tools"]
        assert [t["name"] for t in tools] == ["lean_check", "lean_verify", "lean_search", "lean_status"]  # Maxima off
        assert all(t["description"] and t["inputSchema"]["type"] == "object" for t in tools)

    def test_ping(self):
        assert call(make_tools(FakeAws()), {"method": "ping"})["result"] == {}

    def test_notification_has_no_response(self):
        assert mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, make_tools(FakeAws())) is None

    def test_unknown_method(self):
        assert call(make_tools(FakeAws()), {"method": "resources/list"})["error"]["code"] == -32601

    def test_unknown_tool(self):
        reply = call(make_tools(FakeAws()), {"method": "tools/call", "params": {"name": "rm", "arguments": {}}})
        assert reply["error"]["code"] == -32602


class TestCalls:
    def test_cold_call_starts_waits_and_checks(self):
        aws = FakeAws("stopped")
        reply = call(
            make_tools(aws), {"method": "tools/call", "params": {"name": "lean_check", "arguments": {"code": "x"}}}
        )
        result = reply["result"]
        assert aws.started == 1
        assert result["structuredContent"] == {"ok": True, "messages": []} and "isError" not in result
        assert aws.forwarded[-1] == {
            "method": "POST",
            "path": "/check",
            "body": {"code": "x", "full_mathlib": False},
            "timeout": 75.0,
        }

    def test_warm_call_doesnt_start(self):
        aws = FakeAws("running", health=["ready"])
        call(make_tools(aws), {"method": "tools/call", "params": {"name": "lean_check", "arguments": {"code": "x"}}})
        assert aws.started == 0

    def test_installing(self):
        aws = FakeAws("running", health=["installing"])
        result = call(
            make_tools(aws),
            {
                "method": "tools/call",
                "params": {"name": "lean_verify", "arguments": {"statement": "True", "proof": "trivial"}},
            },
        )["result"]
        assert result["isError"] and result["structuredContent"]["state"] == "installing"
        assert "Try again later" in result["structuredContent"]["error"]
        assert all(f["path"] == "/health" for f in aws.forwarded)

    def test_not_ready_within_the_budget(self):
        aws = FakeAws("running", health=["unpacking"])
        result = call(
            make_tools(aws), {"method": "tools/call", "params": {"name": "lean_check", "arguments": {"code": "x"}}}
        )["result"]
        assert result["isError"] and result["structuredContent"]["state"] == "timeout"

    def test_lean_errors_are_results_not_errors(self):
        aws = FakeAws("running", health=["ready"])
        aws.check_reply = {"status": 200, "body": {"ok": False, "messages": [{"severity": "error", "text": "no"}]}}
        result = call(
            make_tools(aws), {"method": "tools/call", "params": {"name": "lean_check", "arguments": {"code": "x"}}}
        )["result"]
        assert "isError" not in result and result["structuredContent"]["ok"] is False

    def test_bad_arguments(self):
        result = call(
            make_tools(FakeAws()), {"method": "tools/call", "params": {"name": "lean_check", "arguments": {"code": 3}}}
        )["result"]
        assert result["isError"]


class TestStatus:
    def test_warms_a_stopped_service(self):
        aws = FakeAws("stopped")
        result = call(make_tools(aws), {"method": "tools/call", "params": {"name": "lean_status"}})["result"]
        assert aws.started == 1 and result["structuredContent"]["state"] == "starting"

    def test_only_asking(self):
        aws = FakeAws("stopped")
        result = call(
            make_tools(aws), {"method": "tools/call", "params": {"name": "lean_status", "arguments": {"start": False}}}
        )["result"]
        assert aws.started == 0 and result["structuredContent"]["state"] == "stopped"

    @pytest.mark.parametrize("health", ["ready", "installing"])
    def test_running(self, health):
        aws = FakeAws("running", health=[health])
        result = call(make_tools(aws), {"method": "tools/call", "params": {"name": "lean_status"}})["result"]
        assert result["structuredContent"]["state"] == health


class TestActivity:
    def test_recorded_at_most_once_a_minute(self):
        aws, clock = FakeAws("running", health=["ready"]), Clock()
        tools = make_tools(aws, clock)
        for _ in range(3):
            call(tools, {"method": "tools/call", "params": {"name": "lean_status"}})
        assert aws.puts == 1 and aws.params["/activity"] == str(int(clock.now))
        clock.now += 61
        call(tools, {"method": "tools/call", "params": {"name": "lean_status"}})
        assert aws.puts == 2


class TestHandler:
    def event(self, body: Any, method: str = "POST", b64: bool = False) -> dict:
        raw = body if isinstance(body, str) else json.dumps(body)
        if b64:
            raw = base64.b64encode(raw.encode()).decode()
        return {"requestContext": {"http": {"method": method}}, "body": raw, "isBase64Encoded": b64}

    def test_request(self):
        response = handler(self.event({"jsonrpc": "2.0", "id": 7, "method": "ping"}), tool_runner=make_tools(FakeAws()))
        assert response["statusCode"] == 200 and json.loads(response["body"]) == {
            "jsonrpc": "2.0",
            "id": 7,
            "result": {},
        }

    def test_base64_body(self):
        response = handler(
            self.event({"jsonrpc": "2.0", "id": 1, "method": "ping"}, b64=True), tool_runner=make_tools(FakeAws())
        )
        assert response["statusCode"] == 200

    def test_notification(self):
        response = handler(
            self.event({"jsonrpc": "2.0", "method": "notifications/initialized"}), tool_runner=make_tools(FakeAws())
        )
        assert response == {"statusCode": 202}

    def test_get(self):
        assert handler(self.event("", method="GET"), tool_runner=make_tools(FakeAws()))["statusCode"] == 405

    def test_parse_error(self):
        response = handler(self.event("{nope"), tool_runner=make_tools(FakeAws()))
        assert response["statusCode"] == 400 and json.loads(response["body"])["error"]["code"] == -32700

    def test_batch(self):
        response = handler(
            self.event([{"jsonrpc": "2.0", "id": 1, "method": "ping"}]), tool_runner=make_tools(FakeAws())
        )
        assert json.loads(response["body"])["error"]["code"] == -32600


class TestFailureReason:
    def test_status_carries_the_reason(self):
        aws = FakeAws("running", health=["failed"])
        result = call(make_tools(aws), {"method": "tools/call", "params": {"name": "lean_status"}})["result"]
        assert result["structuredContent"] == {
            "state": "failed",
            "detail": "The imports aren't loaded",
            "maxima": "off",
        }

    def test_check_error_carries_the_reason(self):
        aws = FakeAws("running", health=["failed"])
        result = call(
            make_tools(aws), {"method": "tools/call", "params": {"name": "lean_check", "arguments": {"code": "x"}}}
        )["result"]
        assert result["isError"] and "The imports aren't loaded" in result["structuredContent"]["error"]


class TestSearch:
    def search(self, aws: FakeAws, arguments: dict) -> dict:
        return call(
            make_tools(aws), {"method": "tools/call", "params": {"name": "lean_search", "arguments": arguments}}
        )["result"]

    def test_forwards_queries_and_limit(self):
        aws = FakeAws("running", health=["ready"])
        aws.check_reply = {"status": 200, "body": {"results": [["Int.even_pow : P"]]}}
        result = self.search(aws, {"queries": [["int", "even", "pow"]], "limit": 5})
        assert result["structuredContent"] == {"results": [["Int.even_pow : P"]]}
        [sent] = [e for e in aws.forwarded if e["path"] == "/search"]
        assert sent["body"] == {"queries": [["int", "even", "pow"]], "limit": 5}

    def test_default_limit(self):
        aws = FakeAws("running", health=["ready"])
        aws.check_reply = {"status": 200, "body": {"results": [[]]}}
        self.search(aws, {"queries": [["x"]]})
        assert [e for e in aws.forwarded if e["path"] == "/search"][0]["body"]["limit"] == 25

    @pytest.mark.parametrize(
        "arguments",
        [{}, {"queries": [["a b"]]}, {"queries": [[]]}, {"queries": [["x"]], "limit": 500}, {"queries": [["x"] * 5]}],
    )
    def test_refused_before_forwarding(self, arguments):
        aws = FakeAws("running", health=["ready"])
        result = self.search(aws, arguments)
        assert result["isError"] and not any(e["path"] == "/search" for e in aws.forwarded)

    def test_index_being_built(self):
        aws = FakeAws("running", health=["ready"])
        aws.check_reply = {"status": 503, "body": {"error": "the search index is being built", "state": "indexing"}}
        result = self.search(aws, {"queries": [["x"]]})
        assert result["isError"] and result["structuredContent"]["state"] == "indexing"

    def test_index_missing_is_a_failure(self):
        aws = FakeAws("running", health=["ready"])
        aws.check_reply = {"status": 503, "body": {"error": "the search index isn't built", "state": "failed"}}
        result = self.search(aws, {"queries": [["x"]]})
        assert result["structuredContent"] == {"error": "the search index isn't built", "state": "failed"}

    def test_status_reports_search(self):
        aws = FakeAws("running", health=["ready"])
        result = call(make_tools(aws), {"method": "tools/call", "params": {"name": "lean_status"}})["result"]
        assert result["structuredContent"] == {
            "state": "ready",
            "search": "unavailable",
            "semantic_search": {"state": "off"},
            "maxima": "off",
        }


class FakeSsm:
    def __init__(self) -> None:
        self.reads = 0

    def get_parameter(self, Name, WithDecryption):  # noqa: N803
        assert WithDecryption
        self.reads += 1
        return {"Parameter": {"Value": "sk-test"}}


class FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self) -> bytes:
        return self.body


class TestSemanticQuery:
    VECTOR = "AAAA" * 683

    def tools(self, aws: FakeAws, parameter: str | None = "/manicule/key", fail: bool = False):
        from manicule_front.embedder import QueryEmbedder

        self.sent: list = []

        def opener(request, timeout):
            self.sent.append((request.full_url, request.headers.get("Authorization"), json.loads(request.data)))
            if fail:
                raise OSError("network down")
            return FakeResponse(json.dumps({"data": [{"index": 0, "embedding": self.VECTOR}]}).encode())

        self.ssm = FakeSsm()
        clock = Clock()
        control = InstanceControl(aws, aws, aws, "i-1", "forwarder", "/activity", clock=clock, sleep=clock.sleep)
        return LeanTools(control, QueryEmbedder(self.ssm, parameter, opener=opener))

    def call(self, tools: LeanTools, arguments: dict) -> dict:
        message = {"method": "tools/call", "params": {"name": "lean_search", "arguments": arguments}}
        return call(tools, message)["result"]

    def test_query_without_key_is_refused(self):
        aws = FakeAws("running", health=["ready"])
        result = self.call(self.tools(aws, parameter=None), {"query": "Irrational √2"})
        assert result["isError"] and "isn't configured" in result["structuredContent"]["error"]
        assert not any(e["path"] == "/search" for e in aws.forwarded)

    def test_query_is_embedded_and_forwarded(self):
        aws = FakeAws("running", health=["ready"])
        aws.check_reply = {"status": 200, "body": {"matches": [{"name": "irrational_sqrt_two"}]}}
        result = self.call(self.tools(aws), {"query": "Irrational √2", "limit": 5})
        assert result["structuredContent"] == {"matches": [{"name": "irrational_sqrt_two"}]}
        [sent] = [e for e in aws.forwarded if e["path"] == "/search"]
        assert sent["body"] == {"limit": 5, "vector": self.VECTOR}
        url, auth, body = self.sent[0]
        assert url.endswith("/v1/embeddings") and auth == "Bearer sk-test"
        assert body["dimensions"] == 512 and body["input"] == ["Irrational √2"]

    def test_key_is_cached(self):
        aws = FakeAws("running", health=["ready"])
        aws.check_reply = {"status": 200, "body": {"matches": []}}
        tools = self.tools(aws)
        self.call(tools, {"query": "a"})
        self.call(tools, {"query": "b"})
        assert self.ssm.reads == 1

    def test_openai_failure_still_returns_names(self):
        aws = FakeAws("running", health=["ready"])
        aws.check_reply = {"status": 200, "body": {"results": [["Int.even_pow : P"]]}}
        result = self.call(self.tools(aws, fail=True), {"query": "x", "queries": [["int", "even"]]})
        content = result["structuredContent"]
        assert not result.get("isError") and content["results"] == [["Int.even_pow : P"]]
        assert "only name matches" in content["semantic_error"]
        [sent] = [e for e in aws.forwarded if e["path"] == "/search"]
        assert "vector" not in sent["body"]

    def test_openai_failure_with_query_alone_is_an_error(self):
        aws = FakeAws("running", health=["ready"])
        result = self.call(self.tools(aws, fail=True), {"query": "x"})
        assert result["isError"] and "Couldn't embed" in result["structuredContent"]["error"]

    @pytest.mark.parametrize("arguments", [{"query": ""}, {"query": "x" * 501}, {"query": 3}])
    def test_bad_query(self, arguments):
        aws = FakeAws("running", health=["ready"])
        assert self.call(self.tools(aws), arguments)["isError"]

    def test_status_reports_coverage(self):
        aws = FakeAws("running", health=["ready"])
        original = aws.invoke

        def invoke(FunctionName, Payload):  # noqa: N803
            event = json.loads(Payload)
            if event["path"] == "/health":
                body = {"state": "ready", "search": "ready", "semantic": {"state": "on", "coverage": 0.34}}
                return {"Payload": io.BytesIO(json.dumps({"status": 200, "body": body}).encode())}
            return original(FunctionName, Payload)

        aws.invoke = invoke
        result = call(make_tools(aws), {"method": "tools/call", "params": {"name": "lean_status"}})["result"]
        assert result["structuredContent"]["semantic_search"] == {"state": "on", "coverage": 0.34}


class TestStatements:
    call = TestSemanticQuery.call

    def tools(self, aws: FakeAws, parameter: str | None = "/manicule/key", fail: bool = False, count: int = 2):
        from manicule_front.embedder import QueryEmbedder

        self.sent = []

        def opener(request, timeout):
            body = json.loads(request.data)
            self.sent.append(body)
            if fail:
                raise OSError("network down")
            # Out of order, as OpenAI may return them
            data = [{"index": i, "embedding": f"V{i}"} for i in reversed(range(len(body["input"])))]
            return FakeResponse(json.dumps({"data": data}).encode())

        self.ssm = FakeSsm()
        clock = Clock()
        control = InstanceControl(aws, aws, aws, "i-1", "forwarder", "/activity", clock=clock, sleep=clock.sleep)
        return LeanTools(control, QueryEmbedder(self.ssm, parameter, opener=opener))

    def test_statements_in_one_request(self):
        aws = FakeAws("running", health=["ready"])
        aws.check_reply = {"status": 200, "body": {"matches_by_statement": [[], []]}}
        result = self.call(self.tools(aws), {"statements": ["Irrational √2", "0 < Real.pi"], "queries": [["pi"]]})
        assert result["structuredContent"] == {"matches_by_statement": [[], []]}
        assert len(self.sent) == 1 and self.sent[0]["input"] == ["Irrational √2", "0 < Real.pi"]
        [sent] = [e for e in aws.forwarded if e["path"] == "/search"]
        assert sent["body"]["vectors"] == ["V0", "V1"] and sent["body"]["queries"] == [["pi"]]

    @pytest.mark.parametrize(
        "arguments",
        [
            {"statements": []},
            {"statements": ["x"] * 11},
            {"statements": [""]},
            {"statements": ["x"], "query": "y"},
            {"statements": "x"},
        ],
    )
    def test_bad_statements(self, arguments):
        aws = FakeAws("running", health=["ready"])
        assert self.call(self.tools(aws), arguments)["isError"]

    def test_statements_without_key_refused(self):
        aws = FakeAws("running", health=["ready"])
        result = self.call(self.tools(aws, parameter=None), {"statements": ["x"]})
        assert result["isError"] and "isn't configured" in result["structuredContent"]["error"]
