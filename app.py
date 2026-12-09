#!/usr/bin/env python3
"""The CDK app: one stack, ManiculeCloudLeanStack, in the account and
region the CDK CLI is using.  Settings come from cdk.json's context and
`-c name=value` (see manicule_cloud/settings.py)."""

import os
import sys

import aws_cdk as cdk

from manicule_cloud.lean_stack import ManiculeCloudLeanStack
from manicule_cloud.settings import SettingsError, from_context

app = cdk.App()
try:
    settings = from_context(app.node.try_get_context)
except SettingsError as err:
    sys.exit(f"Invalid setting: {err}")

ManiculeCloudLeanStack(
    app,
    "ManiculeCloudLeanStack",
    settings=settings,
    description="Lean 4 and Mathlib checking over MCP for Manicule (manicule-cloud)",
    env=cdk.Environment(account=os.environ.get("CDK_DEFAULT_ACCOUNT"), region=os.environ.get("CDK_DEFAULT_REGION")),
)
app.synth()
