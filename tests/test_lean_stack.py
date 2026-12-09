from __future__ import annotations

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from manicule_cloud.lean_stack import ManiculeCloudLeanStack
from manicule_cloud.settings import from_context

ENV = cdk.Environment(account="123456789012", region="eu-west-1")


def template(**context) -> Template:
    app = cdk.App()
    settings = from_context({"amiId": "ami-0123456789abcdef0", **context}.get)
    stack = ManiculeCloudLeanStack(app, "Test", settings=settings, env=ENV)
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def default() -> Template:
    return template()


def all_ingress(t: Template) -> list[dict]:
    rules = []
    for sg in t.find_resources("AWS::EC2::SecurityGroup").values():
        rules += sg["Properties"].get("SecurityGroupIngress", [])
    for rule in t.find_resources("AWS::EC2::SecurityGroupIngress").values():
        rules.append(rule["Properties"])
    return rules


class TestNothingExposed:
    def test_no_ingress_from_anywhere(self, default):
        rules = all_ingress(default)
        assert rules, "expected the forwarder's rule"
        for rule in rules:
            assert "CidrIp" not in rule and "CidrIpv6" not in rule, rule
            assert "SourceSecurityGroupId" in rule

    def test_only_the_servers_ports_from_the_forwarder(self, default):
        rules = all_ingress(default)
        assert sorted(r["FromPort"] for r in rules) == [8080, 8081]
        for rule in rules:
            assert rule["FromPort"] == rule["ToPort"] and rule["IpProtocol"] == "tcp"

    def test_nothing_that_charges_by_the_hour(self, default):
        for kind in (
            "AWS::EC2::NatGateway",
            "AWS::EC2::VPCEndpoint",
            "AWS::ElasticLoadBalancingV2::LoadBalancer",
            "AWS::EC2::EIP",
        ):
            default.resource_count_is(kind, 0)
        for fn in default.find_resources("AWS::Lambda::Function").values():
            assert "ProvisionedConcurrencyConfig" not in fn["Properties"]

    def test_function_url_requires_iam(self, default):
        default.resource_count_is("AWS::Lambda::Url", 1)
        default.has_resource_properties("AWS::Lambda::Url", {"AuthType": "AWS_IAM"})

    def test_instance_metadata_v2_with_one_hop(self, default):
        default.has_resource_properties(
            "AWS::EC2::Instance",
            {
                "MetadataOptions": {"HttpTokens": "required", "HttpPutResponseHopLimit": 1, "HttpEndpoint": "enabled"},
                "InstanceInitiatedShutdownBehavior": "stop",
            },
        )


class TestSettings:
    def test_defaults(self, default):
        default.has_resource_properties("AWS::EC2::Instance", {"InstanceType": "m7g.xlarge"})
        default.has_resource_properties(
            "AWS::EC2::Volume", {"Size": 30, "Throughput": 125, "VolumeType": "gp3", "Encrypted": True}
        )

    def test_switches(self):
        t = template(instanceType="m7g.large", volumeThroughput=250, dataVolumeGb=60, idleMinutes=45)
        t.has_resource_properties("AWS::EC2::Instance", {"InstanceType": "m7g.large"})
        t.has_resource_properties("AWS::EC2::Volume", {"Size": 60, "Throughput": 250})
        t.has_resource_properties(
            "AWS::Lambda::Function", {"Environment": {"Variables": Match.object_like({"IDLE_MINUTES": "45"})}}
        )

    def test_data_volume_is_separate_and_attached(self, default):
        default.resource_count_is("AWS::EC2::Volume", 1)
        default.resource_count_is("AWS::EC2::VolumeAttachment", 1)
        default.has_resource("AWS::EC2::Volume", {"DeletionPolicy": "Delete"})


class TestStopping:
    def test_reaper_runs_every_five_minutes(self, default):
        default.has_resource_properties("AWS::Events::Rule", {"ScheduleExpression": "rate(5 minutes)"})

    def test_reaper_may_stop_only_the_instance(self, default):
        policies = default.find_resources("AWS::IAM::Policy")
        stops = [
            s
            for p in policies.values()
            for s in p["Properties"]["PolicyDocument"]["Statement"]
            if s["Action"] == "ec2:StopInstances"
        ]
        assert len(stops) == 1 and stops[0]["Resource"] != "*"


class TestOutputs:
    def test_outputs(self, default):
        outputs = default.find_outputs("*")
        assert {
            "EndpointUrl",
            "InvokePolicyArn",
            "InstanceId",
            "DataVolumeId",
            "InstanceLogGroup",
            "FrontLogGroup",
            "ReaperLogGroup",
        } <= set(outputs)

    def test_invoke_policy(self, default):
        default.has_resource_properties(
            "AWS::IAM::ManagedPolicy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": "lambda:InvokeFunctionUrl",
                                    "Condition": {"StringEquals": {"lambda:FunctionUrlAuthType": "AWS_IAM"}},
                                }
                            )
                        ]
                    )
                }
            },
        )


def key_reads(t: Template) -> list[tuple[str, object]]:
    """(policy's logical id, resource) for every statement allowing ssm:GetParameter."""
    found = []
    for logical_id, policy in t.find_resources("AWS::IAM::Policy").items():
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            actions = statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]
            if "ssm:GetParameter" in actions:
                found.append((logical_id, statement["Resource"]))
    return found


class TestOpenAiKey:
    def test_no_key_no_access(self, default):
        assert not any("openai" in str(resource) for _, resource in key_reads(default))
        default.has_resource_properties(
            "AWS::Lambda::Function",
            {"Environment": {"Variables": Match.object_like({"OPENAI_KEY_PARAMETER": ""})}},
        )

    def test_key_readable_by_the_instance_and_the_front_only(self):
        t = template(openaiKeyParameter="/manicule/openai-key")
        reads = [(logical_id, resource) for logical_id, resource in key_reads(t) if "openai-key" in str(resource)]
        assert sorted(logical_id.split("DefaultPolicy")[0] for logical_id, _ in reads) == [
            "FrontServiceRole",
            "InstanceRole",
        ]
        for _, resource in reads:
            assert "parameter/manicule/openai-key" in str(resource)
        t.has_resource_properties(
            "AWS::Lambda::Function",
            {"Environment": {"Variables": Match.object_like({"OPENAI_KEY_PARAMETER": "/manicule/openai-key"})}},
        )


class TestMaxima:
    def ingress_ports(self, t: Template) -> set[int]:
        return {rule.get("FromPort") for rule in all_ingress(t)}

    def test_port_open_to_the_forwarder_only(self, default):
        assert self.ingress_ports(default) == {8080, 8081}
        default.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like({"MAXIMA": "on", "MAXIMA_PACKAGES": "ax-plots,fullsimp,polyfit"})
                }
            },
        )

    def test_off_closes_the_port(self):
        t = template(maxima="off")
        assert self.ingress_ports(t) == {8080}
        t.has_resource_properties(
            "AWS::Lambda::Function", {"Environment": {"Variables": Match.object_like({"MAXIMA": "off"})}}
        )

    def test_config_carries_the_settings(self):
        t = template(maximaPackages="ax-plots,numerics")
        configs = [
            p["Properties"]["Value"]
            for p in t.find_resources("AWS::SSM::Parameter").values()
            if "maxima" in str(p["Properties"].get("Value"))
        ]
        assert configs and '"packages":["ax-plots","numerics"]' in str(configs[0])


def test_rule_descriptions_use_allowed_characters(default):
    import re

    allowed = re.compile(r"^[a-zA-Z0-9. _\-:/()#,@\[\]+=&;{}!$*]{0,255}$")
    descriptions = []
    for kind in ("AWS::EC2::SecurityGroupIngress", "AWS::EC2::SecurityGroupEgress", "AWS::EC2::SecurityGroup"):
        for resource in default.find_resources(kind).values():
            props = resource["Properties"]
            descriptions.append(props.get("Description", ""))
            for rule in props.get("SecurityGroupIngress", []) + props.get("SecurityGroupEgress", []):
                descriptions.append(rule.get("Description", ""))
    bad = [d for d in descriptions if not allowed.match(d)]
    assert not bad, bad
