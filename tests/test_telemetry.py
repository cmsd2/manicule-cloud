"""The front's and reaper's log lines: CloudWatch embedded metric format,
the right outcome, and never the caller's Lean code."""

from __future__ import annotations

import json

import pytest
from test_front import FakeAws, call, make_tools
from test_reaper import NOW
from test_reaper import FakeAws as ReaperAws

from manicule_reaper.handler import run as reap

SECRET = "theorem manicule_secret_lemma : 1 + 1 = 2 := by norm_num"


@pytest.fixture(autouse=True)
def deployment(monkeypatch):
    monkeypatch.setenv("DEPLOYMENT", "TestStack")


def lines(capsys) -> list[dict]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]


def check(tools, code=SECRET):
    return call(tools, {"method": "tools/call", "params": {"name": "lean_check", "arguments": {"code": code}}})


class TestFront:
    def test_answered_check(self, capsys):
        check(make_tools(FakeAws("running", health=["ready"])))
        (line,) = lines(capsys)
        metrics = line["_aws"]["CloudWatchMetrics"][0]
        assert metrics["Namespace"] == "ManiculeCloud/Lean" and metrics["Dimensions"] == [["Deployment"]]
        assert [m["Name"] for m in metrics["Metrics"]] == ["ServiceFailures"]
        assert line["Deployment"] == "TestStack" and line["ServiceFailures"] == 0
        assert line["tool"] == "lean_check" and line["outcome"] == "answered" and line["state"] == "ready"
        assert line["input_bytes"] == {"code": len(SECRET.encode())}

    def test_failed_service_counts(self, capsys):
        check(make_tools(FakeAws("running", health=["failed"])))
        (line,) = lines(capsys)
        assert line["ServiceFailures"] == 1 and line["outcome"] == "failed"

    def test_not_ready_counts(self, capsys):
        check(make_tools(FakeAws("running", health=["unpacking"])))
        (line,) = lines(capsys)
        assert line["ServiceFailures"] == 1 and line["outcome"] == "not_ready"

    def test_installing_doesnt_count(self, capsys):
        check(make_tools(FakeAws("running", health=["installing"])))
        (line,) = lines(capsys)
        assert line["ServiceFailures"] == 0 and line["outcome"] == "installing"

    def test_lean_errors_dont_count(self, capsys):
        aws = FakeAws("running", health=["ready"])
        aws.check_reply = {"status": 200, "body": {"ok": False, "messages": [{"severity": "error", "text": SECRET}]}}
        check(make_tools(aws))
        (line,) = lines(capsys)
        assert line["ServiceFailures"] == 0 and line["lean_ok"] is False

    def test_unreachable_counts(self, capsys):
        aws = FakeAws("running", health=["ready"])
        aws.check_reply = {"status": 0, "error": "timed out"}
        check(make_tools(aws))
        (line,) = lines(capsys)
        assert line["ServiceFailures"] == 1 and line["outcome"] == "unreachable"

    def test_no_code_in_any_line(self, capsys):
        aws = FakeAws("running", health=["ready"])
        aws.check_reply = {"status": 200, "body": {"ok": False, "messages": [{"severity": "error", "text": SECRET}]}}
        tools = make_tools(aws)
        check(tools)
        call(
            tools,
            {
                "method": "tools/call",
                "params": {"name": "lean_verify", "arguments": {"statement": SECRET, "proof": SECRET}},
            },
        )
        assert "manicule_secret_lemma" not in capsys.readouterr().out


class TestReaper:
    def test_stop_is_counted(self, capsys):
        aws = ReaperAws("running", str(NOW - 3600), NOW - 7200)
        reap(aws, aws, "i-1", "/p", 30, clock=lambda: NOW)
        (line,) = lines(capsys)
        assert line["ReaperStops"] == 1 and line["RunningHours"] == 2.0 and line["action"] == "stop"
        assert {m["Name"] for m in line["_aws"]["CloudWatchMetrics"][0]["Metrics"]} == {"ReaperStops", "RunningHours"}

    def test_stopped_instance_runs_zero_hours(self, capsys):
        aws = ReaperAws("stopped", "0", NOW - 7200)
        reap(aws, aws, "i-1", "/p", 30, clock=lambda: NOW)
        (line,) = lines(capsys)
        assert line["ReaperStops"] == 0 and line["RunningHours"] == 0.0
