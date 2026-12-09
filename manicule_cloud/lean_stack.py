"""ManiculeCloudLeanStack: the Lean checking service.

- A VPC with one public subnet and no NAT gateway.
- One EC2 instance (Graviton), stopped when idle, with a separate gp3 data
  volume for Lean and Mathlib.  Its security group admits only the
  forwarder, on port 8080.
- The front Lambda: the MCP endpoint, a Function URL with AWS_IAM auth.
- The forwarder Lambda, in the VPC: relays requests to the instance.
- The reaper Lambda, every 5 minutes: stops an instance left running.

See openspec/changes/lean-verification-mvp/design.md.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Size, Stack
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_ssm as ssm
from constructs import Construct

from .settings import Settings

ROOT = Path(__file__).resolve().parent.parent
PORT = 8080
# aximar-mcp, Maxima's server (maxima-tools)
MAXIMA_PORT = 8081
EXCLUDE = ["**/__pycache__", "**/*.pyc", "ruff.toml"]

# Installed by user data at first boot, run at every boot: fetch this
# deployment's instance files (named in the config parameter) when they
# changed, then hand over to their boot.sh.
FETCHER = r"""#!/bin/bash
set -euo pipefail
# shellcheck disable=SC1091
. /etc/manicule/bootstrap.env
aws ssm get-parameter --region "$REGION" --name "$CONFIG_PARAM" --query Parameter.Value --output text \
  > /etc/manicule/config.json.new
mv /etc/manicule/config.json.new /etc/manicule/config.json
ASSET=$(python3 -c 'import json; print(json.load(open("/etc/manicule/config.json"))["asset"])')
rm -f /run/manicule-code-changed
if [ "$(cat /opt/manicule/.asset 2> /dev/null)" != "$ASSET" ]; then
  tmp=$(mktemp -d)
  aws s3 cp --region "$REGION" "$ASSET" "$tmp/files.zip"
  rm -rf /opt/manicule.new
  mkdir -p /opt/manicule.new
  python3 -m zipfile -e "$tmp/files.zip" /opt/manicule.new
  echo "$ASSET" > /opt/manicule.new/.asset
  rm -rf /opt/manicule
  mv /opt/manicule.new /opt/manicule
  rm -rf "$tmp"
  touch /run/manicule-code-changed
fi
chmod -R a+rX /opt/manicule
exec bash /opt/manicule/boot.sh
"""

BOOT_UNIT = """[Unit]
Description=Fetch the Lean service's files and start it
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/manicule-boot
TimeoutStartSec=infinity
StandardOutput=journal+console

[Install]
WantedBy=multi-user.target
"""


class ManiculeCloudLeanStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, *, settings: Settings, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self.settings = settings

        vpc = ec2.Vpc(
            self,
            "Vpc",
            ip_addresses=ec2.IpAddresses.cidr("10.44.0.0/16"),
            max_azs=1,
            nat_gateways=0,
            subnet_configuration=[
                ec2.SubnetConfiguration(name="public", subnet_type=ec2.SubnetType.PUBLIC, cidr_mask=24)
            ],
        )
        subnet = vpc.public_subnets[0]
        placement = ec2.SubnetSelection(subnets=[subnet])

        forwarder_sg = ec2.SecurityGroup(
            self, "ForwarderSg", vpc=vpc, description="Lean forwarder Lambda", allow_all_outbound=False
        )
        instance_sg = ec2.SecurityGroup(
            self,
            "InstanceSg",
            vpc=vpc,
            description="Lean instance: port 8080 from the forwarder only",
            allow_all_outbound=True,
        )
        instance_sg.add_ingress_rule(forwarder_sg, ec2.Port.tcp(PORT), "Lean server, from the forwarder")
        forwarder_sg.add_egress_rule(instance_sg, ec2.Port.tcp(PORT), "To the Lean server")
        if settings.maxima:
            instance_sg.add_ingress_rule(
                forwarder_sg, ec2.Port.tcp(MAXIMA_PORT), "Maxima server (aximar-mcp), from the forwarder"
            )
            forwarder_sg.add_egress_rule(instance_sg, ec2.Port.tcp(MAXIMA_PORT), "To the Maxima server")

        # Lean and Mathlib live here, so throughput and size change in place
        data = ec2.Volume(
            self,
            "DataVolume",
            availability_zone=subnet.availability_zone,
            size=Size.gibibytes(settings.data_volume_gb),
            volume_type=ec2.EbsDeviceVolumeType.GP3,
            iops=3000,
            throughput=settings.volume_throughput,
            encrypted=True,
            removal_policy=RemovalPolicy.DESTROY,
        )

        activity = ssm.StringParameter(
            self,
            "Activity",
            string_value="0",
            description="When the Lean service was last used (Unix time), for the reaper",
        )
        files = s3_assets.Asset(self, "InstanceFiles", path=str(ROOT / "instance"), exclude=EXCLUDE)
        # The instance's own logs, shipped by the CloudWatch agent
        self.instance_logs = logs.LogGroup(
            self, "InstanceLogs", retention=logs.RetentionDays.ONE_MONTH, removal_policy=RemovalPolicy.DESTROY
        )
        config = ssm.StringParameter(
            self,
            "Config",
            description="The Lean instance's configuration, read at every boot",
            string_value=Stack.of(self).to_json_string(
                {
                    "asset": files.s3_object_url,
                    "version": settings.lean_version,
                    "idle_minutes": settings.idle_minutes,
                    "activity_param": activity.parameter_name,
                    "log_group": self.instance_logs.log_group_name,
                    "openai_key_parameter": settings.openai_key_parameter,
                    "maxima": {
                        "enabled": settings.maxima,
                        "version": settings.maxima_version,
                        "packages": list(settings.maxima_packages),
                    },
                }
            ),
        )

        role = iam.Role(
            self,
            "InstanceRole",
            assumed_by=iam.ServicePrincipal("ec2.amazonaws.com"),
            managed_policies=[iam.ManagedPolicy.from_aws_managed_policy_name("AmazonSSMManagedInstanceCore")],
        )
        files.grant_read(role)
        config.grant_read(role)
        activity.grant_write(role)
        self.instance_logs.grant_write(role)
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["logs:DescribeLogStreams", "logs:DescribeLogGroups"],
                resources=[self.instance_logs.log_group_arn],
            )
        )
        # Semantic search's OpenAI key, if the deployer named one: read by
        # the instance's embedding job and the front, and nothing else
        key_read = None
        if settings.openai_key_parameter:
            key_arn = Stack.of(self).format_arn(
                service="ssm", resource="parameter", resource_name=settings.openai_key_parameter.lstrip("/")
            )
            key_read = iam.PolicyStatement(actions=["ssm:GetParameter"], resources=[key_arn])
            role.add_to_policy(key_read)

        user_data = ec2.UserData.for_linux()
        user_data.add_commands(
            "set -euo pipefail",
            "mkdir -p /etc/manicule",
            f"printf 'REGION=%s\\nCONFIG_PARAM=%s\\nDATA_VOLUME_ID=%s\\n' '{self.region}' "
            f"'{config.parameter_name}' '{data.volume_id}' > /etc/manicule/bootstrap.env",
            f"cat > /usr/local/sbin/manicule-boot <<'FETCHER'\n{FETCHER}FETCHER",
            "chmod 755 /usr/local/sbin/manicule-boot",
            f"cat > /etc/systemd/system/manicule-boot.service <<'UNIT'\n{BOOT_UNIT}UNIT",
            "systemctl daemon-reload",
            "systemctl enable manicule-boot.service",
            "systemctl start --no-block manicule-boot.service",
        )

        if settings.ami_id:
            image: ec2.IMachineImage = ec2.MachineImage.generic_linux({self.region: settings.ami_id})
        else:
            # Looked up once and kept in cdk.context.json: a new AMI would
            # replace the instance
            image = ec2.MachineImage.latest_amazon_linux2023(
                cpu_type=ec2.AmazonLinuxCpuType.ARM_64, cached_in_context=True
            )

        instance = ec2.Instance(
            self,
            "Instance",
            vpc=vpc,
            vpc_subnets=placement,
            instance_type=ec2.InstanceType(settings.instance_type),
            machine_image=image,
            security_group=instance_sg,
            role=role,
            user_data=user_data,
            associate_public_ip_address=True,
            instance_initiated_shutdown_behavior=ec2.InstanceInitiatedShutdownBehavior.STOP,
            block_devices=[
                ec2.BlockDevice(
                    device_name="/dev/xvda",
                    volume=ec2.BlockDeviceVolume.ebs(
                        16, volume_type=ec2.EbsDeviceVolumeType.GP3, encrypted=True, delete_on_termination=True
                    ),
                )
            ],
        )
        cfn_instance = instance.node.default_child
        assert isinstance(cfn_instance, ec2.CfnInstance)
        cfn_instance.add_property_override(
            "MetadataOptions",
            {"HttpEndpoint": "enabled", "HttpTokens": "required", "HttpPutResponseHopLimit": 1},
        )
        ec2.CfnVolumeAttachment(
            self, "DataAttachment", instance_id=instance.instance_id, volume_id=data.volume_id, device="/dev/sdf"
        )
        instance_arn = Stack.of(self).format_arn(service="ec2", resource="instance", resource_name=instance.instance_id)

        self.log_groups: dict[str, logs.LogGroup] = {}

        def function(
            name: str, directory: str, handler: str, timeout: int, memory: int = 256, **kwargs: Any
        ) -> lambda_.Function:
            log_group = logs.LogGroup(
                self, f"{name}Logs", retention=logs.RetentionDays.ONE_MONTH, removal_policy=RemovalPolicy.DESTROY
            )
            self.log_groups[name] = log_group
            return lambda_.Function(
                self,
                name,
                runtime=lambda_.Runtime.PYTHON_3_12,
                architecture=lambda_.Architecture.ARM_64,
                code=lambda_.Code.from_asset(str(ROOT / "lambdas" / directory), exclude=EXCLUDE),
                handler=handler,
                timeout=Duration.seconds(timeout),
                memory_size=memory,
                log_group=log_group,
                **kwargs,
            )

        forwarder = function(
            "Forwarder",
            "forwarder",
            "manicule_forwarder.handler.handler",
            90,
            vpc=vpc,
            vpc_subnets=placement,
            allow_public_subnet=True,
            security_groups=[forwarder_sg],
            environment={
                "INSTANCE_ADDRESS": instance.instance_private_ip,
                "INSTANCE_PORT": str(PORT),
                "MAXIMA_PORT": str(MAXIMA_PORT) if settings.maxima else "",
            },
        )

        front = function(
            "Front",
            "front",
            "manicule_front.handler.handler",
            120,
            # A Lambda's CPU grows with its memory: at 256 MB a fresh
            # instance's first request took about 4 s, mostly boto3 and TLS
            memory=1024,
            environment={
                "INSTANCE_ID": instance.instance_id,
                "FORWARDER": forwarder.function_name,
                "ACTIVITY_PARAM": activity.parameter_name,
                "DEPLOYMENT": self.stack_name,
                "OPENAI_KEY_PARAMETER": settings.openai_key_parameter or "",
                "MAXIMA": "on" if settings.maxima else "off",
                "MAXIMA_PACKAGES": ",".join(settings.maxima_packages),
            },
        )
        if key_read:
            front.add_to_role_policy(key_read)
        front.add_to_role_policy(iam.PolicyStatement(actions=["ec2:StartInstances"], resources=[instance_arn]))
        front.add_to_role_policy(iam.PolicyStatement(actions=["ec2:DescribeInstances"], resources=["*"]))
        forwarder.grant_invoke(front)
        activity.grant_write(front)
        url = front.add_function_url(auth_type=lambda_.FunctionUrlAuthType.AWS_IAM)

        reaper = function(
            "Reaper",
            "reaper",
            "manicule_reaper.handler.handler",
            30,
            environment={
                "INSTANCE_ID": instance.instance_id,
                "ACTIVITY_PARAM": activity.parameter_name,
                "IDLE_MINUTES": str(settings.idle_minutes),
                "DEPLOYMENT": self.stack_name,
            },
        )
        reaper.add_to_role_policy(iam.PolicyStatement(actions=["ec2:StopInstances"], resources=[instance_arn]))
        reaper.add_to_role_policy(iam.PolicyStatement(actions=["ec2:DescribeInstances"], resources=["*"]))
        activity.grant_read(reaper)
        events.Rule(
            self,
            "ReaperSchedule",
            description="Stop the Lean instance if it was left running",
            schedule=events.Schedule.rate(Duration.minutes(5)),
            targets=[targets.LambdaFunction(reaper)],
        )

        invoke = iam.ManagedPolicy(
            self,
            "InvokePolicy",
            description="May call the Lean service's MCP endpoint",
            statements=[
                iam.PolicyStatement(
                    actions=["lambda:InvokeFunctionUrl"],
                    resources=[front.function_arn],
                    conditions={"StringEquals": {"lambda:FunctionUrlAuthType": "AWS_IAM"}},
                ),
                iam.PolicyStatement(actions=["lambda:InvokeFunction"], resources=[front.function_arn]),
            ],
        )

        self.instance = instance
        self.front = front
        self.reaper = reaper
        CfnOutput(self, "EndpointUrl", value=url.url, description="The MCP endpoint (SigV4, service lambda)")
        CfnOutput(
            self,
            "InvokePolicyArn",
            value=invoke.managed_policy_arn,
            description="Attach to the principals that may call the endpoint",
        )
        CfnOutput(self, "InstanceId", value=instance.instance_id)
        CfnOutput(self, "DataVolumeId", value=data.volume_id)
        CfnOutput(self, "InstanceLogGroup", value=self.instance_logs.log_group_name)
        CfnOutput(self, "FrontLogGroup", value=self.log_groups["Front"].log_group_name)
        CfnOutput(self, "ReaperLogGroup", value=self.log_groups["Reaper"].log_group_name)
