from __future__ import annotations

from datetime import UTC, datetime

import pytest

from manicule_reaper.handler import decide, run

NOW = 2_000_000_000.0
IDLE = 30


class TestDecide:
    def test_running_and_idle_past_the_grace(self):
        assert decide("running", NOW - 41 * 60, NOW - 3600 * 5, NOW, IDLE) == "stop"

    def test_running_and_recently_active(self):
        assert decide("running", NOW - 39 * 60, NOW - 3600 * 5, NOW, IDLE) == "none"

    def test_a_recent_start_counts_as_activity(self):
        assert decide("running", 0, NOW - 60, NOW, IDLE) == "none"

    @pytest.mark.parametrize("state", ["stopped", "stopping", "pending"])
    def test_not_running(self, state):
        assert decide(state, 0, 0, NOW, IDLE) == "none"


class FakeAws:
    def __init__(self, state: str, last: str, launched: float) -> None:
        self.state, self.last, self.launched, self.stopped = state, last, launched, 0

    def describe_instances(self, InstanceIds):  # noqa: N803
        launch = datetime.fromtimestamp(self.launched, tz=UTC)
        return {"Reservations": [{"Instances": [{"State": {"Name": self.state}, "LaunchTime": launch}]}]}

    def stop_instances(self, InstanceIds):  # noqa: N803
        self.stopped += 1

    def get_parameter(self, Name):  # noqa: N803
        return {"Parameter": {"Value": self.last}}


def test_stops_an_idle_instance():
    aws = FakeAws("running", str(NOW - 3600), NOW - 7200)
    assert run(aws, aws, "i-1", "/p", IDLE, clock=lambda: NOW)["action"] == "stop" and aws.stopped == 1


def test_leaves_an_active_instance():
    aws = FakeAws("running", str(NOW - 60), NOW - 7200)
    assert run(aws, aws, "i-1", "/p", IDLE, clock=lambda: NOW)["action"] == "none" and aws.stopped == 0


def test_leaves_a_stopped_instance():
    aws = FakeAws("stopped", "0", 0)
    assert run(aws, aws, "i-1", "/p", IDLE, clock=lambda: NOW)["action"] == "none" and aws.stopped == 0
