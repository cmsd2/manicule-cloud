from __future__ import annotations

import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import boto3
import pytest

from manicule_cloud.bridge import FORBIDDEN, Endpoint, region_of, run


@pytest.fixture
def server():
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"headers": dict(self.headers), "body": body})
            if body.get("method") == "denied":
                return self._send(403, b'{"Message":"Forbidden"}')
            if "id" not in body:
                return self._send(202, b"")
            self._send(
                200, json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": {"echo": body["method"]}}).encode()
            )

        def _send(self, status, data):
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/", seen
    httpd.shutdown()


def endpoint(url: str) -> Endpoint:
    session = boto3.Session(aws_access_key_id="AKIDEXAMPLE", aws_secret_access_key="secret", region_name="eu-west-1")
    return Endpoint(url, session, "eu-west-1", timeout=5)


def bridge(url: str, *messages: dict | str) -> list[dict]:
    lines = "".join((m if isinstance(m, str) else json.dumps(m)) + "\n" for m in messages)
    out = io.StringIO()
    run(endpoint(url), io.StringIO(lines), out)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_signs_and_forwards(server):
    url, seen = server
    replies = bridge(url, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert replies == [{"jsonrpc": "2.0", "id": 1, "result": {"echo": "tools/list"}}]
    auth = seen[0]["headers"]["Authorization"]
    assert auth.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/") and "/eu-west-1/lambda/aws4_request" in auth
    assert "X-Amz-Date" in seen[0]["headers"]


def test_notification_has_no_reply(server):
    url, _ = server
    assert bridge(url, {"jsonrpc": "2.0", "method": "notifications/initialized"}) == []


def test_forbidden_becomes_an_error_and_the_bridge_keeps_going(server):
    url, _ = server
    replies = bridge(
        url, {"jsonrpc": "2.0", "id": 1, "method": "denied"}, {"jsonrpc": "2.0", "id": 2, "method": "ping"}
    )
    assert replies[0]["error"]["code"] == FORBIDDEN and "Forbidden" in replies[0]["error"]["message"]
    assert replies[1]["result"] == {"echo": "ping"}


def test_unparseable_line(server):
    url, _ = server
    assert bridge(url, "{oops")[0]["error"]["code"] == -32700


def test_region_from_url():
    assert region_of("https://abc123.lambda-url.eu-west-1.on.aws/") == "eu-west-1"
    assert region_of("https://example.com/") is None
