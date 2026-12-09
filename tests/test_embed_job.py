from __future__ import annotations

import base64
import hashlib
import json
import struct

import pytest

import embed_job
from lean_server import embeddings, paths, search

N = 40


def vector(text: str) -> list[float]:
    seed = hashlib.sha256(text.encode()).digest()
    return [((seed[i % 32] + i) % 17 - 8) / 8 for i in range(embeddings.DIMENSIONS)]


def b64(text: str) -> str:
    return base64.b64encode(struct.pack(f"<{embeddings.DIMENSIONS}f", *vector(text))).decode()


class FakeOpenAI:
    """Files, batch jobs and synchronous embeddings, in memory."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.deleted: set[str] = set()
        self.jobs: dict[str, dict] = {}
        self.synced: list[str] = []
        self.uploaded_texts: list[str] = []
        self.create_error: Exception | None = None
        self.next = 0

    def _id(self, prefix: str) -> str:
        self.next += 1
        return f"{prefix}-{self.next}"

    def embed(self, texts: list[str]) -> list[bytes]:
        self.synced += texts
        return [embeddings.pack(vector(t)) for t in texts]

    def upload(self, name: str, content: bytes) -> str:
        file_id = self._id("file")
        self.files[file_id] = content
        for line in content.decode().splitlines():
            self.uploaded_texts += json.loads(line)["body"]["input"]
        return file_id

    def create_batch(self, input_file: str) -> str:
        if self.create_error:
            raise self.create_error
        job = self._id("batch")
        self.jobs[job] = {"id": job, "status": "in_progress", "input": input_file}
        return job

    def batch(self, job: str) -> dict:
        return dict(self.jobs[job])

    def content(self, file_id: str) -> bytes:
        return self.files[file_id]

    def delete_file(self, file_id: str) -> None:
        self.deleted.add(file_id)

    def complete(self, job: str) -> None:
        lines = []
        for line in self.files[self.jobs[job]["input"]].decode().splitlines():
            request = json.loads(line)
            data = [{"index": i, "embedding": b64(t)} for i, t in enumerate(request["body"]["input"])]
            response = {"status_code": 200, "body": {"data": data}}
            lines.append(json.dumps({"custom_id": request["custom_id"], "response": response, "error": None}))
        output = self._id("file")
        self.files[output] = ("\n".join(lines) + "\n").encode()
        self.jobs[job].update(status="completed", output_file_id=output)

    def complete_all(self) -> None:
        for job, state in self.jobs.items():
            if state["status"] == "in_progress":
                self.complete(job)


def constants(n: int = N, changed: int | None = None) -> list[tuple[str, str, str]]:
    rows = []
    for i in range(n):
        module = "Mathlib.Order.Basic" if i % 4 == 0 else f"Mathlib.Other.M{i % 3}"
        statement = f"statement {i}" + (" changed" if i == changed else "")
        rows.append((f"Area.c{i:02}", statement, module))
    return rows


@pytest.fixture
def instance(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "INDEX", str(tmp_path / "names.db"))
    monkeypatch.setattr(paths, "INDEX_VERSION", str(tmp_path / "version"))
    monkeypatch.setattr(paths, "INDEX_FORMAT", str(tmp_path / "format"))
    monkeypatch.setattr(paths, "EMBED_DB", str(tmp_path / "embed.db"))
    monkeypatch.setattr(paths, "SPOOL", str(tmp_path / "spool"))
    monkeypatch.setattr(paths, "CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setattr(embed_job, "BATCH_SIZE", 7)
    monkeypatch.setattr(embed_job, "INPUTS_PER_REQUEST", 3)
    # One job in flight at a time
    monkeypatch.setattr(embed_job, "TOKEN_CAP", 1)
    search.build(paths.INDEX, iter(constants()))
    (tmp_path / "version").write_text("v4.36.0\n")
    (tmp_path / "format").write_text(search.FORMAT + "\n")
    (tmp_path / "spool").mkdir()
    return tmp_path


def run(fake: FakeOpenAI) -> dict:
    store = embeddings.Store(paths.EMBED_DB)
    try:
        return embed_job.run(store, fake, now=lambda: 0.0)
    finally:
        store.close()


def stored() -> dict[bytes, bytes]:
    return embeddings.read_vectors(paths.EMBED_DB)


class TestDraining:
    def test_drains_to_full_coverage_without_searches(self, instance):
        fake = FakeOpenAI()
        coverage = []
        for _ in range(20):
            result = run(fake)
            coverage.append(result["coverage"])
            if result["coverage"] == 1.0 and result["jobs"] == 0:
                break
            fake.complete_all()
        assert coverage[-1] == 1.0
        assert coverage == sorted(coverage) and len(coverage) > 3
        assert len(stored()) == N
        assert fake.synced == []
        # Each constant went to OpenAI once
        assert sorted(fake.uploaded_texts) == sorted(embeddings.text(n, s) for n, s, _ in constants())

    def test_vectors_match_their_constants(self, instance):
        fake = FakeOpenAI()
        for _ in range(20):
            run(fake)
            fake.complete_all()
        name, statement, _ = constants()[5]
        vec = stored()[embeddings.key(name, statement)]
        assert vec == embeddings.pack(vector(embeddings.text(name, statement)))

    def test_common_areas_go_first(self, instance):
        fake = FakeOpenAI()
        run(fake)
        first_job = next(iter(fake.jobs))
        texts = fake.uploaded_texts[:7]
        assert fake.jobs[first_job]["status"] == "in_progress"
        assert all(t.startswith("Area c") for t in texts)
        common = {embeddings.text(n, s) for n, s, m in constants() if m.startswith("Mathlib.Order")}
        # The first job holds only constants from common areas
        assert set(texts) <= common


class TestRestarts:
    def test_resumes_after_restart(self, instance):
        fake = FakeOpenAI()
        run(fake)
        [job] = list(fake.jobs)
        # The instance stops; OpenAI finishes the job meanwhile
        fake.complete(job)
        result = run(FakeOpenAIView(fake))
        assert result["collected"] == 7
        assert len(fake.jobs) == 2  # collected the first, submitted one more
        assert len(fake.uploaded_texts) == len(set(fake.uploaded_texts))

    def test_failed_job_requeues(self, instance):
        fake = FakeOpenAI()
        run(fake)
        [job] = list(fake.jobs)
        fake.jobs[job]["status"] = "expired"
        result = run(fake)
        assert result["collected"] == 0 and result["queued"] == N
        assert fake.jobs[job]["input"] in fake.deleted
        # The same constants went out again in a new job
        assert len(fake.jobs) == 2

    def test_rate_limit_ends_the_run(self, instance):
        fake = FakeOpenAI()
        fake.create_error = embed_job.RateLimited(429, "slow down")
        result = run(fake)
        assert result["submitted"] == 0 and result["jobs"] == 0 and result["queued"] == N
        assert set(fake.files) <= fake.deleted

    def test_free_tier_embeds_synchronously(self, instance):
        fake = FakeOpenAI()
        fake.create_error = embed_job.OpenAIError(400, "batch queue limit exceeded")
        result = run(fake)
        assert result["coverage"] == 1.0 and len(fake.synced) == N


class TestPriority:
    def test_searched_constant_embedded_at_once(self, instance):
        (instance / "spool" / "1.jsonl").write_text(json.dumps({"searched": ["Area.c37"]}) + "\n")
        fake = FakeOpenAI()
        run(fake)
        name, statement, _ = constants()[37]
        assert embeddings.key(name, statement) in stored()
        assert fake.synced == [embeddings.text(name, statement)]
        assert not list((instance / "spool").iterdir())

    def test_searched_constant_in_a_batch_job_is_embedded_at_once(self, instance):
        fake = FakeOpenAI()
        run(fake)
        [job] = list(fake.jobs)
        name = "Area.c00"  # a common-area constant: in the first job
        (instance / "spool" / "1.jsonl").write_text(json.dumps({"searched": [name]}) + "\n")
        run(fake)
        statement = dict((n, s) for n, s, _ in constants())[name]
        assert embeddings.key(name, statement) in stored()
        # When the job completes, its copy is stored without harm
        fake.complete(job)
        result = run(fake)
        assert result["collected"] == 7 and stored()[embeddings.key(name, statement)]

    def test_used_constants_and_their_modules_come_next(self, instance):
        store = embeddings.Store(paths.EMBED_DB)
        embed_job.sync(store)
        (instance / "spool" / "1.jsonl").write_text(json.dumps({"used": ["Area.c01"]}) + "\n")
        embed_job.read_spool(store)
        order = [t.split(":")[0] for _, t in store.take(N)]
        store.close()
        same_module = [f"Area c{i:02}" for i in range(N) if i % 4 != 0 and i % 3 == 1 and i != 1]
        assert order[0] == "Area c01"
        assert set(order[1 : 1 + len(same_module)]) == set(same_module)


class TestUpgrades:
    def test_upgrade_keeps_unchanged_vectors(self, instance):
        fake = FakeOpenAI()
        for _ in range(20):
            run(fake)
            fake.complete_all()
        store = embeddings.Store(paths.EMBED_DB)
        queued = store.sync(constants(changed=3), "v4.37.0/2/1")
        assert queued == 1
        assert store.coverage() == pytest.approx((N - 1) / N)
        store.close()


class TestMain:
    def test_no_key_does_nothing(self, instance):
        (instance / "config.json").write_text(json.dumps({"version": "v4.36.0", "openai_key_parameter": None}))
        assert embed_job.main() == 0
        assert not (instance / "embed.db").exists()


class FakeOpenAIView:
    """A new client after a restart, sharing OpenAI's side of the state."""

    def __init__(self, fake: FakeOpenAI) -> None:
        self.fake = fake

    def __getattr__(self, name: str):
        return getattr(self.fake, name)


class TestEmbeddings:
    def test_key_depends_on_name_and_statement(self):
        assert embeddings.key("a", "b") != embeddings.key("a", "c") != embeddings.key("ab", "")
        assert len(embeddings.key("a", "b")) == 16

    def test_words(self):
        assert embeddings.words("Int.even_pow") == "Int even pow"
        assert embeddings.words("Int.negOnePow_even") == "Int neg One Pow even"

    def test_text_is_one_line(self):
        assert embeddings.text("Int.even_pow", "∀ {m : ℤ},\n  Even m") == "Int even pow: ∀ {m : ℤ}, Even m"

    def test_bands(self):
        assert embeddings.band_of("Mathlib.Order.Basic") == embeddings.COMMON
        assert embeddings.band_of("Mathlib.Orderly") == embeddings.REST

    def test_float16_round_trip(self):
        raw = struct.pack("<3f", 0.5, -1.0, 0.25)
        assert struct.unpack("<3e", embeddings.pack_float32(raw)) == (0.5, -1.0, 0.25)
