from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from lean_server import paths, server
from lean_server.repl import Repl

FAKE = [sys.executable, str(Path(__file__).with_name("fake_repl.py"))]


@pytest.fixture
def instance(tmp_path, monkeypatch):
    """The server's files in tmp_path, with the fake REPL for both imports."""
    monkeypatch.setattr(paths, "INSTALLED", str(tmp_path / "installed"))
    monkeypatch.setattr(paths, "FAST", str(tmp_path / "fast"))
    monkeypatch.setattr(paths, "CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setattr(paths, "ACTIVITY", str(tmp_path / "activity"))
    (tmp_path / "config.json").write_text(json.dumps({"version": "v4.36.0"}))
    (tmp_path / "fast").mkdir()
    service = server.Service()
    env = lambda: {"PATH": os.environ["PATH"]}  # noqa: E731
    service.default = Repl(FAKE, "module\n\npublic import Mathlib.Tactic", env, import_timeout=5)
    service.full = Repl(FAKE, "module\n\npublic import Mathlib", env, import_timeout=5)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(service))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield tmp_path, service, f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    service.default.stop()
    service.full.stop()


def call(url: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url + path, data=data), timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def make_ready(tmp: Path, service: server.Service) -> None:
    (tmp / "installed").write_text("v4.36.0\n")
    (tmp / "fast" / ".ready").touch()
    service.default.start()


class TestHealth:
    def test_states_in_order(self, instance):
        tmp, service, url = instance
        assert call(url, "/health")[1]["state"] == "installing"
        (tmp / "installed").write_text("v4.35.0\n")
        assert call(url, "/health")[1]["state"] == "installing"
        (tmp / "installed").write_text("v4.36.0\n")
        assert call(url, "/health")[1]["state"] == "unpacking"
        (tmp / "fast" / ".ready").touch()
        assert call(url, "/health")[1]["state"] == "starting"
        service.default.start()
        assert call(url, "/health")[1] == {
            "state": "ready",
            "version": "v4.36.0",
            "error": None,
            "search": "unavailable",
            "semantic": {"state": "off"},
            "maxima": "off",
        }

    def test_failed_unpack(self, instance):
        tmp, _, url = instance
        (tmp / "installed").write_text("v4.36.0\n")
        (tmp / "fast" / ".failed").touch()
        assert call(url, "/health")[1]["state"] == "failed"


class TestRequests:
    def test_not_ready(self, instance):
        _, _, url = instance
        status, body = call(url, "/check", {"code": "x"})
        assert status == 503 and body["state"] == "installing"

    def test_check(self, instance):
        tmp, service, url = instance
        make_ready(tmp, service)
        status, body = call(url, "/check", {"code": "example : True := trivial"})
        assert status == 200 and body["ok"] is True

    def test_verify_refuses_a_declaration(self, instance):
        tmp, service, url = instance
        make_ready(tmp, service)
        status, body = call(url, "/verify", {"statement": "True", "proof": "trivial\naxiom x : False"})
        assert status == 200 and body["verified"] is False and body["reason"] == "forbidden"

    def test_oversized_input(self, instance):
        tmp, service, url = instance
        make_ready(tmp, service)
        status, body = call(url, "/check", {"code": "x" * (64 * 1024 + 10)})
        assert status == 400 and "64 KB" in body["error"]

    def test_unknown_path(self, instance):
        _, _, url = instance
        assert call(url, "/nowhere", {})[0] == 404

    def test_requests_touch_the_activity_file(self, instance):
        tmp, _, url = instance
        activity = tmp / "activity"
        call(url, "/health")
        first = activity.stat().st_mtime
        os.utime(activity, (first - 600, first - 600))
        time.sleep(0.01)
        call(url, "/health")
        assert activity.stat().st_mtime > first - 600


class TestSearch:
    @pytest.fixture
    def ready(self, instance, monkeypatch):
        from lean_server import search

        tmp, service, url = instance
        monkeypatch.setattr(paths, "INDEX", str(tmp / "names.db"))
        monkeypatch.setattr(paths, "INDEX_VERSION", str(tmp / "index-version"))
        monkeypatch.setattr(paths, "INDEX_BUILDING", str(tmp / ".building"))
        make_ready(tmp, service)
        return tmp, service, url, search

    def test_installing(self, ready):
        tmp, service, url, _ = ready
        (tmp / "installed").unlink()
        assert call(url, "/search", {"queries": [["x"]]}) == (
            503,
            {"error": "the service is installing", "state": "installing"},
        )

    def test_building(self, ready):
        tmp, service, url, _ = ready
        (tmp / ".building").touch()
        assert call(url, "/search", {"queries": [["x"]]})[1]["state"] == "indexing"
        assert call(url, "/health")[1]["search"] == "building"

    def test_not_built(self, ready):
        tmp, service, url, _ = ready
        assert call(url, "/search", {"queries": [["x"]]})[1]["state"] == "failed"

    def test_old_version(self, ready):
        tmp, service, url, search = ready
        search.build(str(tmp / "names.db"), iter([("Int.even_pow", "P", "M")]))
        (tmp / "index-version").write_text("v4.35.0\n")
        assert call(url, "/search", {"queries": [["x"]]})[1]["state"] == "failed"

    def test_answers_while_a_check_runs(self, ready):
        tmp, service, url, search = ready
        search.build(str(tmp / "names.db"), iter([("Int.even_pow", "Even (m ^ n) ↔ Even m ∧ n ≠ 0", "M")]))
        (tmp / "index-version").write_text("v4.36.0\n")
        assert call(url, "/health")[1]["search"] == "ready"
        with service.lock:
            status, body = call(url, "/search", {"queries": [["int", "even", "pow"]], "limit": 5})
        assert (status, body) == (200, {"results": [["Int.even_pow : Even (m ^ n) ↔ Even m ∧ n ≠ 0"]]})

    def test_bad_request(self, ready):
        tmp, service, url, search = ready
        search.build(str(tmp / "names.db"), iter([("a", "b", "M")]))
        (tmp / "index-version").write_text("v4.36.0\n")
        assert call(url, "/search", {"queries": [["a b"]]})[0] == 400


class TestMaximaState:
    @pytest.fixture
    def maxima(self, instance, monkeypatch):
        tmp, service, url = instance
        monkeypatch.setattr(paths, "MAXIMA", str(tmp / "maxima"))
        (tmp / "config.json").write_text(json.dumps({"version": "v4.36.0", "maxima": {"enabled": True}}))
        (tmp / "maxima").mkdir()
        return tmp / "maxima", service

    def test_installing_until_installed(self, maxima):
        m, service = maxima
        assert service.maxima_state() == "installing"
        (m / "current").mkdir()
        (m / "current" / ".installed").touch()
        assert service.maxima_state() == "installed"

    def test_failed_without_an_installation(self, maxima):
        m, service = maxima
        (m / ".failed").touch()
        assert service.maxima_state() == "failed"
        (m / ".installing").touch()
        assert service.maxima_state() == "installing"

    def test_a_failed_upgrade_keeps_the_installation(self, maxima):
        m, service = maxima
        (m / "current").mkdir()
        (m / "current" / ".installed").touch()
        (m / ".failed").touch()
        assert service.maxima_state() == "installed"

    def test_off(self, instance):
        assert instance[1].maxima_state() == "off"
