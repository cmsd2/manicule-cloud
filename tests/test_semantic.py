from __future__ import annotations

import base64
import json

import numpy as np
import pytest

from lean_server import checks, embeddings, paths, search, semantic

DIM = embeddings.DIMENSIONS


def unit(i: int) -> np.ndarray:
    v = np.zeros(DIM, dtype=np.float32)
    v[i] = 1.0
    return v


ROWS = [
    ("irrational_sqrt_two", "Irrational √2", "Mathlib.Data.Real.Irrational"),
    ("Real.exp_add", "∀ (x y : ℝ), Real.exp (x + y) = Real.exp x * Real.exp y", "Mathlib.Analysis.Exp"),
    ("Real.log_mul", "x ≠ 0 → y ≠ 0 → Real.log (x * y) = Real.log x + Real.log y", "Mathlib.Analysis.Log"),
    ("sq_nonneg", "∀ (a : α), 0 ≤ a ^ 2", "Mathlib.Algebra.Order.Ring"),
]


@pytest.fixture
def instance(tmp_path, monkeypatch):
    for name, file in [
        ("INDEX", "names.db"),
        ("INDEX_VERSION", "version"),
        ("EMBED_DB", "embed.db"),
        ("SPOOL", "spool"),
        ("CONFIG", "config.json"),
    ]:
        monkeypatch.setattr(paths, name, str(tmp_path / file))
    search.build(paths.INDEX, iter(ROWS))
    (tmp_path / "version").write_text("v4.36.0\n")
    (tmp_path / "spool").mkdir()
    (tmp_path / "config.json").write_text(json.dumps({"openai_key_parameter": "/k"}))
    store = embeddings.Store(paths.EMBED_DB)
    # Every constant but sq_nonneg has a vector: the i-th along axis i
    store.add_vectors((embeddings.key(n, s), unit(i).astype("<f2").tobytes()) for i, (n, s, _) in enumerate(ROWS[:3]))
    store.close()
    return tmp_path


def loaded() -> semantic.Semantic:
    s = semantic.Semantic()
    s.refresh(force=True)
    return s


class TestNearest:
    def test_coverage(self, instance):
        assert loaded().status() == {"state": "on", "coverage": 0.75}

    def test_off_without_a_key(self, instance):
        (instance / "config.json").write_text(json.dumps({"openai_key_parameter": None}))
        assert semantic.Semantic().status() == {"state": "off"}

    def test_nearest_first(self, instance):
        query = unit(1) * 0.9 + unit(2) * 0.1
        hits = loaded().nearest(query / np.linalg.norm(query), 2)
        assert [h[0] for h in hits] == ["Real.exp_add", "Real.log_mul"]
        assert hits[0][2] > hits[1][2]

    def test_missing(self, instance):
        assert loaded().missing(["sq_nonneg", "Real.exp_add"]) == ["sq_nonneg"]

    def test_reloads_when_vectors_grow(self, instance):
        s = loaded()
        store = embeddings.Store(paths.EMBED_DB)
        store.add_vectors([(embeddings.key(*ROWS[3][:2]), unit(3).astype("<f2").tobytes())])
        store.close()
        s.refresh(force=True)
        assert s.status()["coverage"] == 1.0


class TestMerge:
    def test_query_alone(self):
        matches = semantic.merge([], [("irrational_sqrt_two", "Irrational √2", 0.81)], 5)
        assert matches == [
            {"name": "irrational_sqrt_two", "statement": "Irrational √2", "found_by": ["semantic"], "score": 0.81}
        ]

    def test_both_matchers(self):
        matches = semantic.merge(
            [[("irrational_sqrt_two", "Irrational √2")]], [("irrational_sqrt_two", "Irrational √2", 0.8)], 5
        )
        assert matches[0]["found_by"] == ["name", "semantic"] and len(matches) == 1

    def test_top_hits_of_each_matcher_lead(self):
        names = [[("a_top_name", "A")] + [(f"name{i}", "N") for i in range(10)]]
        nearest = [("s_top", "S", 0.9)] + [(f"sem{i}", "N", 0.5) for i in range(10)]
        top_two = {m["name"] for m in semantic.merge(names, nearest, 25)[:2]}
        assert top_two == {"a_top_name", "s_top"}

    def test_found_by_both_beats_either(self):
        names = [[("x", "X"), ("both", "B")]]
        nearest = [("y", "Y", 0.9), ("both", "B", 0.8)]
        assert semantic.merge(names, nearest, 3)[0]["name"] == "both"


class TestSpool:
    def test_spool_writes_a_finished_file(self, instance):
        semantic.spool({"searched": ["sq_nonneg"]})
        [file] = list((instance / "spool").iterdir())
        assert file.suffix == ".jsonl" and json.loads(file.read_text()) == {"searched": ["sq_nonneg"]}

    def test_nothing_without_a_key_or_names(self, instance):
        semantic.spool({"searched": []})
        (instance / "config.json").write_text("{}")
        semantic.spool({"searched": ["x"]})
        assert not list((instance / "spool").iterdir())


class TestVector:
    def test_decode(self):
        v = semantic.decode_vector(base64.b64encode((unit(0) * 3).astype("<f4").tobytes()).decode())
        assert v is not None and float(np.linalg.norm(v)) == pytest.approx(1.0)

    @pytest.mark.parametrize("text", ["not base64!", base64.b64encode(b"short").decode(), None])
    def test_malformed(self, text):
        assert semantic.decode_vector(text) is None


class TestUsedConstants:
    def test_parses_names_and_drops_the_target(self):
        reply = {"messages": [{"severity": "info", "data": "manicule_target\nNat.Prime.two_le\nNat.le_refl\n"}]}
        assert checks.used_constants(lambda cmd, timeout, env: reply, 1) == ["Nat.Prime.two_le", "Nat.le_refl"]

    def test_lean_failure_gives_nothing(self):
        def fail(cmd, timeout, env):
            raise checks.ReplError("gone")

        assert checks.used_constants(fail, 1) == []


class TestServerSearch:
    @pytest.fixture
    def service(self, instance, monkeypatch):
        from lean_server import server

        monkeypatch.setattr(paths, "INSTALLED", str(instance / "installed"))
        monkeypatch.setattr(paths, "INDEX_BUILDING", str(instance / ".building"))
        (instance / "installed").write_text("v4.36.0\n")
        (instance / "config.json").write_text(json.dumps({"version": "v4.36.0", "openai_key_parameter": "/k"}))
        s = server.Service()
        s.semantic.refresh(force=True)
        return s

    def vector(self, i: int) -> str:
        return base64.b64encode(unit(i).astype("<f4").tobytes()).decode()

    def test_query_and_names_merge(self, service):
        status, body = service.run_search({"queries": [["sqrt"]], "vector": self.vector(0), "limit": 3})
        assert status == 200
        assert body["results"] == [["irrational_sqrt_two : Irrational √2"]]
        assert body["matches"][0]["name"] == "irrational_sqrt_two"
        assert body["matches"][0]["found_by"] == ["name", "semantic"]

    def test_vector_alone(self, service):
        status, body = service.run_search({"vector": self.vector(1), "limit": 1})
        assert status == 200 and "results" not in body
        assert body["matches"][0]["name"] == "Real.exp_add"

    def test_name_hits_without_vectors_are_spooled(self, service, instance):
        service.run_search({"queries": [["sq_nonneg"]]})
        [file] = list((instance / "spool").iterdir())
        assert json.loads(file.read_text()) == {"searched": ["sq_nonneg"]}

    def test_vector_refused_without_a_key(self, service, instance):
        (instance / "config.json").write_text(json.dumps({"version": "v4.36.0"}))
        status, body = service.run_search({"vector": self.vector(0)})
        assert status == 400 and "isn't configured" in body["error"]

    def test_bad_vector(self, service):
        assert service.run_search({"vector": "AAAA"})[0] == 400


class TestServerStatements:
    @pytest.fixture
    def service(self, instance, monkeypatch):
        from lean_server import server

        monkeypatch.setattr(paths, "INSTALLED", str(instance / "installed"))
        monkeypatch.setattr(paths, "INDEX_BUILDING", str(instance / ".building"))
        (instance / "installed").write_text("v4.36.0\n")
        (instance / "config.json").write_text(json.dumps({"version": "v4.36.0", "openai_key_parameter": "/k"}))
        s = server.Service()
        s.semantic.refresh(force=True)
        return s

    def vector(self, i: int) -> str:
        return base64.b64encode(unit(i).astype("<f4").tobytes()).decode()

    def test_one_list_per_statement_in_order(self, service):
        status, body = service.run_search({"vectors": [self.vector(1), self.vector(0)], "limit": 1})
        assert status == 200
        assert [m[0]["name"] for m in body["matches_by_statement"]] == ["Real.exp_add", "irrational_sqrt_two"]

    def test_each_list_fused_with_names(self, service):
        status, body = service.run_search({"vectors": [self.vector(0)], "queries": [["sqrt"]], "limit": 2})
        assert body["matches_by_statement"][0][0]["found_by"] == ["name", "semantic"]
        assert body["results"] == [["irrational_sqrt_two : Irrational √2"]]

    @pytest.mark.parametrize("vectors", [[], ["AAAA"], "x"])
    def test_bad_vectors(self, service, vectors):
        assert service.run_search({"vectors": vectors})[0] == 400


class TestAfterBoot:
    """After a start from stopped, time.monotonic() reads seconds, not hours:
    the first load must not wait for the reload interval."""

    def test_first_refresh_loads_right_after_boot(self, instance, monkeypatch):
        monkeypatch.setattr(semantic.time, "monotonic", lambda: 30.0)
        s = semantic.Semantic()
        assert s.status() == {"state": "loading"}
        s.refresh()
        assert s.status() == {"state": "on", "coverage": 0.75}

    def test_later_refreshes_still_wait(self, instance, monkeypatch):
        clock = [30.0]
        monkeypatch.setattr(semantic.time, "monotonic", lambda: clock[0])
        s = semantic.Semantic()
        s.refresh()
        store = embeddings.Store(paths.EMBED_DB)
        store.add_vectors([(embeddings.key(*ROWS[3][:2]), unit(3).astype("<f2").tobytes())])
        store.close()
        clock[0] = 60.0
        s.refresh()
        assert s.status()["coverage"] == 0.75
        clock[0] = 30.0 + semantic.RELOAD_SECONDS + 1
        s.refresh()
        assert s.status()["coverage"] == 1.0


class TestSearchSaysWhenSemanticIsPartial:
    @pytest.fixture
    def service(self, instance, monkeypatch):
        from lean_server import server

        monkeypatch.setattr(paths, "INSTALLED", str(instance / "installed"))
        monkeypatch.setattr(paths, "INDEX_BUILDING", str(instance / ".building"))
        (instance / "installed").write_text("v4.36.0\n")
        (instance / "config.json").write_text(json.dumps({"version": "v4.36.0", "openai_key_parameter": "/k"}))
        return server.Service()

    def vector(self) -> str:
        return base64.b64encode(unit(0).astype("<f4").tobytes()).decode()

    def test_still_loading(self, service):
        status, body = service.run_search({"vectors": [self.vector()], "queries": [["sqrt"]]})
        assert status == 200 and "still loading" in body["semantic_error"]
        assert body["results"] == [["irrational_sqrt_two : Irrational √2"]]

    def test_partial_coverage(self, service):
        service.semantic.refresh(force=True)
        status, body = service.run_search({"vector": self.vector()})
        assert body["semantic_coverage"] == 0.75 and "semantic_error" not in body

    def test_names_only_say_nothing(self, service):
        status, body = service.run_search({"queries": [["sqrt"]]})
        assert "semantic_error" not in body and "semantic_coverage" not in body
