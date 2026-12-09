"""The front Lambda: the MCP endpoint behind a Function URL with AWS_IAM
auth.  AWS checks the caller's SigV4 signature before this code runs."""

from __future__ import annotations

import base64
import json
import os
from typing import Any

import boto3  # at init, not on the first request
from botocore.config import Config

from . import mcp
from .embedder import QueryEmbedder
from .instance import InstanceControl
from .tools import LeanTools

_tools: LeanTools | None = None


def tools() -> LeanTools:
    global _tools
    if _tools is None:
        control = InstanceControl(
            ec2=boto3.client("ec2"),
            # The forwarder can take up to its 90 s timeout; botocore's default
            # 60 s read timeout would give up first and retry the check
            lambda_client=boto3.client(
                "lambda", config=Config(read_timeout=100, connect_timeout=5, retries={"max_attempts": 1})
            ),
            ssm=boto3.client("ssm"),
            instance_id=os.environ["INSTANCE_ID"],
            forwarder=os.environ["FORWARDER"],
            activity_param=os.environ["ACTIVITY_PARAM"],
        )
        ssm = control.ssm
        _tools = LeanTools(control, QueryEmbedder(ssm, os.environ.get("OPENAI_KEY_PARAMETER")))
    return _tools


def respond(status: int, body: Any = None) -> dict[str, Any]:
    response: dict[str, Any] = {"statusCode": status, "headers": {"Content-Type": "application/json"}}
    if body is not None:
        response["body"] = json.dumps(body, ensure_ascii=False)
    return response


def handler(event: dict[str, Any], context: Any = None, tool_runner: mcp.Tools | None = None) -> dict[str, Any]:
    method = event.get("requestContext", {}).get("http", {}).get("method", "POST")
    if method != "POST":
        return respond(405, {"error": "POST JSON-RPC messages to this endpoint"})
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode()
    try:
        message = json.loads(raw)
    except ValueError:
        return respond(400, mcp.error(None, mcp.PARSE_ERROR, "Parse error"))
    if isinstance(message, list):
        return respond(400, mcp.error(None, mcp.INVALID_REQUEST, "Batches aren't supported"))
    reply = mcp.handle(message, tool_runner or tools())
    if reply is None:
        return {"statusCode": 202}
    return respond(200, reply)
