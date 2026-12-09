from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from manicule_forwarder.handler import handler


class Instance(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self._reply(200, {"state": "ready"})

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body.get("code") == "busy":
            return self._reply(503, {"error": "the service is unpacking"})
        self._reply(200, {"echo": body, "path": self.path})

    def _reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def instance(monkeypatch):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Instance)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("INSTANCE_ADDRESS", "127.0.0.1")
    monkeypatch.setenv("INSTANCE_PORT", str(httpd.server_port))
    yield
    httpd.shutdown()


def test_get(instance):
    assert handler({"method": "GET", "path": "/health"}) == {"status": 200, "body": {"state": "ready"}}


def test_post(instance):
    result = handler({"method": "POST", "path": "/check", "body": {"code": "x"}})
    assert result == {"status": 200, "body": {"echo": {"code": "x"}, "path": "/check"}}


def test_search_is_allowed(instance):
    result = handler({"method": "POST", "path": "/search", "body": {"queries": [["x"]]}})
    assert result == {"status": 200, "body": {"echo": {"queries": [["x"]]}, "path": "/search"}}


def test_error_status_passes_through(instance):
    result = handler({"method": "POST", "path": "/check", "body": {"code": "busy"}})
    assert result["status"] == 503 and "unpacking" in result["body"]["error"]


def test_other_paths_are_refused(instance):
    assert handler({"method": "GET", "path": "/../etc/passwd"})["status"] == 0


def test_unreachable(monkeypatch):
    monkeypatch.setenv("INSTANCE_ADDRESS", "127.0.0.1")
    monkeypatch.setenv("INSTANCE_PORT", "9")
    result = handler({"method": "GET", "path": "/health", "timeout": 2})
    assert result["status"] == 0 and result["error"]
