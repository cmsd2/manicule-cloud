"""manicule-mcp-bridge: a stdio MCP server that forwards each JSON-RPC
message to the Lean service's endpoint, signed with SigV4 using the
caller's AWS credentials, and writes each reply back.

    manicule-mcp-bridge --url https://<id>.lambda-url.eu-west-1.on.aws/ --profile my-profile

Diagnostics go to stderr; stdout carries only MCP messages.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.request
from typing import IO, Any

import click

FORBIDDEN = -32001
UNAVAILABLE = -32002
REGION = re.compile(r"\.lambda-url\.([a-z0-9-]+)\.on\.aws")


def region_of(url: str) -> str | None:
    found = REGION.search(url)
    return found.group(1) if found else None


class Endpoint:
    def __init__(self, url: str, session: Any, region: str, timeout: float = 150.0) -> None:
        self.url = url
        self.session = session
        self.region = region
        self.timeout = timeout

    def post(self, body: bytes) -> tuple[int, bytes]:
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest

        credentials = self.session.get_credentials()
        if credentials is None:
            raise PermissionError("No AWS credentials found")
        request = AWSRequest(
            method="POST",
            url=self.url,
            data=body,
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        )
        SigV4Auth(credentials.get_frozen_credentials(), "lambda", self.region).add_auth(request)
        outgoing = urllib.request.Request(self.url, data=body, method="POST", headers=dict(request.headers.items()))
        try:
            with urllib.request.urlopen(outgoing, timeout=self.timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as err:
            return err.code, err.read()


def error(id_: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def forward(endpoint: Endpoint, line: str) -> dict[str, Any] | None:
    """The reply to one line read from the client, or None if there's none."""
    try:
        message = json.loads(line)
    except ValueError:
        return error(None, -32700, "Parse error")
    id_ = message.get("id") if isinstance(message, dict) else None
    try:
        status, body = endpoint.post(line.encode())
    except PermissionError as err:
        return error(id_, FORBIDDEN, str(err)) if id_ is not None else None
    except (urllib.error.URLError, OSError) as err:
        print(f"Couldn't reach {endpoint.url}: {err}", file=sys.stderr)
        return error(id_, UNAVAILABLE, f"Couldn't reach the endpoint: {err}") if id_ is not None else None
    if status == 202 or (status == 200 and not body.strip()):
        return None
    if status in (401, 403):
        print(f"Forbidden ({status}): {body[:300]!r}", file=sys.stderr)
        detail = "the request was forbidden: check the credentials hold the deployment's invoke policy"
        return error(id_, FORBIDDEN, f"Forbidden: {detail}") if id_ is not None else None
    try:
        return json.loads(body)
    except ValueError:
        print(f"Unexpected reply ({status}): {body[:300]!r}", file=sys.stderr)
        return error(id_, UNAVAILABLE, f"The endpoint answered {status}") if id_ is not None else None


def run(endpoint: Endpoint, stdin: IO[str], stdout: IO[str]) -> None:
    for line in stdin:
        if not line.strip():
            continue
        reply = forward(endpoint, line.strip())
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()


@click.command()
@click.option("--url", required=True, envvar="MANICULE_MCP_URL", help="The stack's EndpointUrl output")
@click.option("--profile", default=None, envvar="AWS_PROFILE", help="AWS profile holding the invoke policy")
@click.option("--region", default=None, help="Defaults to the region in the URL")
def main(url: str, profile: str | None, region: str | None) -> None:
    """Serve the Lean service's MCP tools over stdio, signing requests with
    your AWS credentials."""
    import boto3

    session = boto3.Session(profile_name=profile)
    region = region or region_of(url) or session.region_name
    if not region:
        raise click.UsageError("Couldn't tell the region from the URL: pass --region")
    print(f"Forwarding MCP messages to {url} ({region})", file=sys.stderr)
    run(Endpoint(url, session, region), sys.stdin, sys.stdout)
