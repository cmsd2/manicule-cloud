"""Semantic search in the server: cosine similarity between a query's vector
(embedded by the front) and the stored vectors of the name index's
constants, merged with name matches by reciprocal rank fusion.

The vectors come from embed_job.py through embeddings.py's store.  The server
reloads them when their number has changed, at most every 2 minutes, so
coverage grows while it runs.  It also asks the job, through the spool, to
embed constants sooner: name hits that have no vector yet, and constants
used by verified proofs.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import sqlite3
import threading
import time
from typing import Any

from . import embeddings, paths, search

log = logging.getLogger("lean_server.semantic")

RELOAD_SECONDS = 120.0
FUSION_K = 60
CHUNK = 50_000


def enabled() -> bool:
    try:
        with open(paths.CONFIG) as f:
            return bool(json.load(f).get("openai_key_parameter"))
    except (OSError, ValueError):
        return False


def decode_vector(text: Any) -> Any:
    """A query vector sent as base64 float32, normalised; None if malformed."""
    import numpy as np

    try:
        raw = base64.b64decode(text, validate=True)
    except (TypeError, ValueError):
        return None
    if len(raw) != 4 * embeddings.DIMENSIONS:
        return None
    vector = np.frombuffer(raw, dtype="<f4").astype(np.float32)
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 0 else None


class Semantic:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.source: str | None = None
        self.keys: list[bytes] = []
        self.rows: list[tuple[str, str]] = []
        self.stored = -1
        # None until the first check: time.monotonic() starts near 0 at boot,
        # so a 0.0 here held off the first load for RELOAD_SECONDS
        self.checked: float | None = None
        self.loaded = False
        # Loaded state, swapped whole
        self.matrix: Any = None
        self.row_of: list[int] = []
        self.embedded: set[str] = set()
        self.total = 0

    def status(self) -> dict[str, Any]:
        if not enabled():
            return {"state": "off"}
        if not self.loaded:
            return {"state": "loading"}
        return {"state": "on", "coverage": round(self.coverage(), 2)}

    def coverage(self) -> float:
        return 0.0 if self.total == 0 else len(self.embedded) / self.total

    def refresh(self, force: bool = False) -> None:
        """Reload the vectors if there are more, at most every RELOAD_SECONDS."""
        if not enabled() or not os.path.exists(paths.INDEX):
            return
        now = time.monotonic()
        if not force and self.checked is not None and now - self.checked < RELOAD_SECONDS:
            return
        self.checked = now
        try:
            source = f"{paths.read(paths.INDEX_VERSION)}/{os.path.getmtime(paths.INDEX):.0f}"
            stored = embeddings.stored_count(paths.EMBED_DB) if os.path.exists(paths.EMBED_DB) else 0
        except (OSError, sqlite3.Error) as err:
            log.warning("Couldn't check the stored vectors: %s", err)
            return
        if source == self.source and stored == self.stored:
            return
        began = time.monotonic()
        if source != self.source:
            con = sqlite3.connect(f"file:{paths.INDEX}?mode=ro", uri=True)
            try:
                self.rows = con.execute("SELECT name, statement FROM names").fetchall()
            finally:
                con.close()
            self.keys = [embeddings.key(n, s) for n, s in self.rows]
            self.source = source
        vectors = embeddings.read_vectors(paths.EMBED_DB) if stored else {}
        self.load(vectors)
        self.stored = stored
        log.info("Loaded %d of %d vectors in %.1f s", len(self.row_of), self.total, time.monotonic() - began)

    def load(self, vectors: dict[bytes, bytes]) -> None:
        import numpy as np

        row_of = [i for i, k in enumerate(self.keys) if k in vectors]
        matrix = np.empty((len(row_of), embeddings.DIMENSIONS), dtype=np.float16)
        for j, i in enumerate(row_of):
            matrix[j] = np.frombuffer(vectors[self.keys[i]], dtype="<f2")
        norms = np.linalg.norm(matrix.astype(np.float32), axis=1)
        norms[norms == 0] = 1
        matrix = (matrix.astype(np.float32) / norms[:, None]).astype(np.float16)
        with self.lock:
            self.matrix, self.row_of = matrix, row_of
            self.embedded = {self.rows[i][0] for i in row_of}
            self.total = len(self.rows)
            self.loaded = True

    def nearest(self, vector: Any, count: int) -> list[tuple[str, str, float]]:
        """The count constants most similar to a normalised vector."""
        import numpy as np

        with self.lock:
            matrix, row_of = self.matrix, self.row_of
        if matrix is None or len(row_of) == 0:
            return []
        scores = np.empty(len(row_of), dtype=np.float32)
        for start in range(0, len(row_of), CHUNK):
            scores[start : start + CHUNK] = matrix[start : start + CHUNK].astype(np.float32) @ vector
        count = min(count, len(row_of))
        top = np.argpartition(-scores, count - 1)[:count]
        top = top[np.argsort(-scores[top])]
        return [(*self.rows[row_of[j]], float(scores[j])) for j in top]

    def missing(self, names: list[str]) -> list[str]:
        with self.lock:
            return [n for n in names if n not in self.embedded]


def merge(
    name_rows: list[list[tuple[str, str]]], semantic_rows: list[tuple[str, str, float]], limit: int
) -> list[dict[str, Any]]:
    """One list from name matches and semantic matches, by reciprocal rank
    fusion: each matcher adds 1 / (FUSION_K + rank) for each constant."""
    score: dict[str, float] = {}
    found: dict[str, set[str]] = {}
    statement: dict[str, str] = {}
    similarity: dict[str, float] = {}
    for rows in name_rows:
        for rank, (name, text) in enumerate(rows, 1):
            score[name] = score.get(name, 0) + 1 / (FUSION_K + rank)
            found.setdefault(name, set()).add("name")
            statement[name] = text
    for rank, (name, text, cosine) in enumerate(semantic_rows, 1):
        score[name] = score.get(name, 0) + 1 / (FUSION_K + rank)
        found.setdefault(name, set()).add("semantic")
        statement[name] = text
        similarity[name] = cosine
    ranked = sorted(score, key=lambda n: (-score[n], len(n), n))[:limit]
    matches = []
    for name in ranked:
        match: dict[str, Any] = {
            "name": name,
            "statement": search.shorten(statement[name]),
            "found_by": sorted(found[name]),
        }
        if name in similarity:
            match["score"] = round(similarity[name], 4)
        matches.append(match)
    return matches


def spool(entry: dict[str, list[str]]) -> None:
    """Ask the embedding job to embed these constants sooner."""
    if not enabled() or not any(entry.values()):
        return
    name = f"{time.time_ns()}-{os.getpid()}-{threading.get_ident()}"
    temporary = os.path.join(paths.SPOOL, name + ".tmp")
    try:
        with open(temporary, "w") as f:
            f.write(json.dumps(entry) + "\n")
        os.chmod(temporary, 0o660)
        os.replace(temporary, os.path.join(paths.SPOOL, name + ".jsonl"))
    except OSError as err:
        log.warning("Couldn't write to the embedding spool: %s", err)
