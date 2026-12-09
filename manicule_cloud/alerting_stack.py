"""ManiculeCloudAlertingStack: detecting that the Lean service isn't right.

Alarms on the front's and reaper's metrics and errors, the instance's
status checks and the errors it logs, all to one SNS topic, with an
optional email subscription.  Troubleshooting is separate: see the README's
runbook.
"""

from __future__ import annotations

from aws_cdk import CfnOutput, Duration, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as actions
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sns_subscriptions as subscriptions
from constructs import Construct

from .lean_stack import ManiculeCloudLeanStack
from .settings import Settings

NAMESPACE = "ManiculeCloud/Lean"
RUNBOOK = "See the runbook in the manicule-cloud README."


class ManiculeCloudAlertingStack(Stack):
    def __init__(
        self, scope: Construct, construct_id: str, *, lean: ManiculeCloudLeanStack, settings: Settings, **kwargs
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self.topic = sns.Topic(self, "Alerts", display_name="Manicule cloud Lean service alerts")
        if settings.alert_email:
            self.topic.add_subscription(subscriptions.EmailSubscription(settings.alert_email))
        action = actions.SnsAction(self.topic)
        deployment = {"Deployment": lean.stack_name}

        def metric(name: str, statistic: str = "Sum", period: int = 5) -> cloudwatch.Metric:
            return cloudwatch.Metric(
                namespace=NAMESPACE,
                metric_name=name,
                dimensions_map=deployment,
                statistic=statistic,
                period=Duration.minutes(period),
            )

        instance_errors = logs.MetricFilter(
            self,
            "InstanceErrorsFilter",
            log_group=lean.instance_logs,
            filter_pattern=logs.FilterPattern.literal('"ERROR"'),
            metric_namespace=NAMESPACE,
            metric_name="InstanceErrors",
            metric_value="1",
            default_value=0,
        )

        def alarm(
            name: str,
            metric_: cloudwatch.IMetric,
            description: str,
            threshold: float = 1,
            comparison=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            missing=cloudwatch.TreatMissingData.NOT_BREACHING,
            periods: int = 1,
        ) -> cloudwatch.Alarm:
            created = cloudwatch.Alarm(
                self,
                name,
                metric=metric_,
                threshold=threshold,
                evaluation_periods=periods,
                comparison_operator=comparison,
                treat_missing_data=missing,
                alarm_description=f"{description} {RUNBOOK}",
            )
            created.add_alarm_action(action)
            return created

        alarm(
            "FrontErrors",
            lean.front.metric_errors(period=Duration.minutes(5)),
            "The MCP endpoint's Lambda failed while handling a request: check the front's log group.",
        )
        alarm(
            "ServiceFailures",
            metric("ServiceFailures"),
            "Tool calls failed because of the service (not ready in time, unreachable or failed), not the Lean "
            "code: check the front's log lines for the outcome, then the instance's server and boot logs.",
        )
        alarm(
            "ReaperStops",
            metric("ReaperStops"),
            "The reaper had to stop the instance: its own idle stop didn't work. Check the instance's idle log.",
        )
        alarm(
            "ReaperErrors",
            lean.reaper.metric_errors(period=Duration.minutes(15)),
            "The reaper failed, so an idle instance might not be stopped. Check the reaper's log group.",
        )
        alarm(
            "ReaperNotRunning",
            lean.reaper.metric_invocations(period=Duration.minutes(15)),
            "The reaper hasn't run for 15 minutes: check its EventBridge schedule.",
            threshold=1,
            comparison=cloudwatch.ComparisonOperator.LESS_THAN_THRESHOLD,
            missing=cloudwatch.TreatMissingData.BREACHING,
        )
        alarm(
            "RunningTooLong",
            metric("RunningHours", statistic="Maximum"),
            f"The instance has been running for over {settings.max_running_hours} hours. Check whether it's in "
            "use (the front's log), then stop it if not.",
            threshold=settings.max_running_hours,
        )
        alarm(
            "InstanceStatusCheck",
            cloudwatch.Metric(
                namespace="AWS/EC2",
                metric_name="StatusCheckFailed",
                dimensions_map={"InstanceId": lean.instance.instance_id},
                statistic="Maximum",
                period=Duration.minutes(5),
            ),
            "The instance failed its EC2 status checks. Check its console output and boot log.",
        )
        alarm(
            "InstanceErrors",
            instance_errors.metric(statistic="Sum", period=Duration.minutes(5)),
            "The instance logged an error, such as a failed installation or a REPL that won't start. Search its "
            "log group for ERROR.",
        )

        CfnOutput(
            self,
            "AlertTopicArn",
            value=self.topic.topic_arn,
            description="Subscribe to receive alerts about the Lean service",
        )
