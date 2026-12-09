from __future__ import annotations

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from manicule_cloud.alerting_stack import ManiculeCloudAlertingStack
from manicule_cloud.lean_stack import ManiculeCloudLeanStack
from manicule_cloud.settings import from_context

ENV = cdk.Environment(account="123456789012", region="eu-west-1")


def templates(**context) -> tuple[Template, Template]:
    app = cdk.App(context={"@aws-cdk/core:defaultCrossStackReferences": "strong"})
    settings = from_context({"amiId": "ami-0123456789abcdef0", **context}.get)
    lean = ManiculeCloudLeanStack(app, "Lean", settings=settings, env=ENV)
    alerting = ManiculeCloudAlertingStack(app, "Alerting", lean=lean, settings=settings, env=ENV)
    return Template.from_stack(lean), Template.from_stack(alerting)


@pytest.fixture(scope="module")
def default() -> tuple[Template, Template]:
    return templates()


def alarms(t: Template) -> dict[str, dict]:
    return {key: value["Properties"] for key, value in t.find_resources("AWS::CloudWatch::Alarm").items()}


def by_name(t: Template, prefix: str) -> dict:
    (found,) = [props for key, props in alarms(t).items() if key.startswith(prefix)]
    return found


class TestTopic:
    def test_every_alarm_notifies_the_topic(self, default):
        _, t = default
        t.resource_count_is("AWS::SNS::Topic", 1)
        found = alarms(t)
        assert len(found) == 8
        for props in found.values():
            assert len(props["AlarmActions"]) == 1 and "Ref" in props["AlarmActions"][0]
            assert "runbook" in props["AlarmDescription"]

    def test_no_email_by_default(self, default):
        default[1].resource_count_is("AWS::SNS::Subscription", 0)

    def test_email(self):
        _, t = templates(alertEmail="ops@example.com")
        t.has_resource_properties("AWS::SNS::Subscription", {"Protocol": "email", "Endpoint": "ops@example.com"})


class TestAlarms:
    def test_service_failures(self, default):
        props = by_name(default[1], "ServiceFailures")
        assert props["MetricName"] == "ServiceFailures" and props["Namespace"] == "ManiculeCloud/Lean"
        assert props["Threshold"] == 1 and props["TreatMissingData"] == "notBreaching"

    def test_reaper_stops(self, default):
        assert by_name(default[1], "ReaperStops")["MetricName"] == "ReaperStops"

    def test_reaper_not_running_treats_silence_as_breaching(self, default):
        props = by_name(default[1], "ReaperNotRunning")
        assert props["MetricName"] == "Invocations" and props["ComparisonOperator"] == "LessThanThreshold"
        assert props["TreatMissingData"] == "breaching" and props["Period"] == 900

    def test_running_too_long_uses_the_setting(self):
        _, t = templates(maxRunningHours=12)
        props = by_name(t, "RunningTooLong")
        assert props["MetricName"] == "RunningHours" and props["Threshold"] == 12 and props["Statistic"] == "Maximum"

    def test_status_check(self, default):
        props = by_name(default[1], "InstanceStatusCheck")
        assert props["Namespace"] == "AWS/EC2" and props["MetricName"] == "StatusCheckFailed"
        assert props["TreatMissingData"] == "notBreaching"

    def test_instance_errors_from_the_log_group(self, default):
        lean, t = default
        t.has_resource_properties(
            "AWS::Logs::MetricFilter",
            {
                "FilterPattern": '"ERROR"',
                "MetricTransformations": [Match.object_like({"MetricName": "InstanceErrors", "MetricValue": "1"})],
            },
        )
        assert by_name(t, "InstanceErrors")["MetricName"] == "InstanceErrors"

    def test_lambda_errors(self, default):
        _, t = default
        for prefix in ("FrontErrors", "ReaperErrors"):
            assert by_name(t, prefix)["MetricName"] == "Errors"


class TestInstanceLogs:
    def test_log_group_kept_a_month(self, default):
        lean, _ = default
        lean.has_resource_properties("AWS::Logs::LogGroup", {"RetentionInDays": 30})

    def test_config_names_the_log_group(self, default):
        lean, _ = default
        config = [
            p
            for p in lean.find_resources("AWS::SSM::Parameter").values()
            if "configuration" in p["Properties"].get("Description", "")
        ]
        assert "log_group" in str(config[0]["Properties"]["Value"])
