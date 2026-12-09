"""Semantic search's store: vectors for the constants in lean_search's name
index, and the queue of constants still without one.

embed_job.py fills it (as the embed user); the Lean server reads it.  A
vector's key is a hash of the constant's name and statement, so a Mathlib
upgrade keeps the vectors of everything that didn't change.

    vectors(key, vec)     512 float16 values per constant
    queue(key, band, ...) constants of the current index without a vector;
                          lower bands go first; job names the batch job
                          that holds a constant, if any
    jobs(id, ...)         batch jobs submitted and not yet collected
    job_items(job, position, key)
    meta(k, v)            the name index the queue was built from, totals
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import struct
from collections.abc import Iterable
from typing import Any

DIMENSIONS = 512
MODEL = "text-embedding-3-small"

# Queue bands: lower goes first
SEARCHED = 0.0
USED = 1.0
USED_MODULE = 1.5
COMMON = 2.0
REST = 3.0

COMMON_AREAS = (
    "Mathlib.Algebra.Group",
    "Mathlib.Algebra.Order",
    "Mathlib.Algebra.Ring",
    "Mathlib.Order",
    "Mathlib.Data.Nat",
    "Mathlib.Data.Int",
    "Mathlib.Data.Real",
    "Mathlib.Analysis.SpecificLimits",
    "Mathlib.Topology.Order",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS vectors(key BLOB PRIMARY KEY, vec BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS queue(
    key BLOB PRIMARY KEY, band REAL NOT NULL, name TEXT NOT NULL, module TEXT NOT NULL,
    text TEXT NOT NULL, job TEXT);
CREATE INDEX IF NOT EXISTS queue_order ON queue(band, name);
CREATE INDEX IF NOT EXISTS queue_name ON queue(name);
CREATE INDEX IF NOT EXISTS queue_module ON queue(module);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, input_file TEXT, submitted REAL, tokens INTEGER);
CREATE TABLE IF NOT EXISTS job_items(job TEXT NOT NULL, position INTEGER NOT NULL, key BLOB NOT NULL,
    PRIMARY KEY(job, position));
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""


def key(name: str, statement: str) -> bytes:
    return hashlib.sha256(f"{name}\0{statement}".encode()).digest()[:16]


def words(name: str) -> str:
    """Int.even_pow -> "Int even pow"; negOnePow -> "neg One Pow"."""
    return " ".join(w for w in re.split(r"[._]|(?<=[a-z0-9])(?=[A-Z])", name) if w)


def text(name: str, statement: str) -> str:
    """What gets embedded for a constant."""
    return f"{words(name)}: {' '.join(statement.split())[:1500]}"


def estimate_tokens(texts: Iterable[str]) -> int:
    """About right for Mathlib statements, which run 3 to 4 characters per token."""
    return sum(len(t) // 3 + 4 for t in texts)


def band_of(module: str) -> float:
    return COMMON if any(module == a or module.startswith(a + ".") for a in COMMON_AREAS) else REST


def pack(values: Iterable[float]) -> bytes:
    floats = list(values)
    return struct.pack(f"<{len(floats)}e", *floats)


def pack_float32(raw: bytes) -> bytes:
    """float32 bytes, as OpenAI's base64 encoding gives them, to float16."""
    count = len(raw) // 4
    return pack(struct.unpack(f"<{count}f", raw))


class Store:
    def __init__(self, path: str) -> None:
        self.con = sqlite3.connect(path, timeout=30)
        self.con.executescript(SCHEMA)

    def close(self) -> None:
        self.con.close()

    def meta(self, name: str) -> str | None:
        row = self.con.execute("SELECT v FROM meta WHERE k = ?", (name,)).fetchone()
        return row[0] if row else None

    def set_meta(self, name: str, value: str) -> None:
        self.con.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (name, value))

    # -- the queue -----------------------------------------------------

    def sync(self, constants: Iterable[tuple[str, str, str]], source: str) -> int:
        """Make the queue hold exactly the given (name, statement, module)
        constants that have no vector, keeping the bands of those already
        queued.  source names the index they came from.  The number queued."""
        con = self.con
        con.execute("CREATE TEMP TABLE IF NOT EXISTS current(key BLOB PRIMARY KEY)")
        con.execute("DELETE FROM current")
        total = 0
        rows = []
        for name, statement, module in constants:
            k = key(name, statement)
            rows.append((k,))
            total += 1
            if not con.execute("SELECT 1 FROM vectors WHERE key = ?", (k,)).fetchone():
                con.execute(
                    "INSERT OR IGNORE INTO queue(key, band, name, module, text) VALUES (?, ?, ?, ?, ?)",
                    (k, band_of(module), name, module, text(name, statement)),
                )
        con.executemany("INSERT OR IGNORE INTO current VALUES (?)", rows)
        # Constants no longer in the index leave the queue, unless a batch
        # job holds them (its results are kept and do no harm)
        con.execute("DELETE FROM queue WHERE job IS NULL AND key NOT IN (SELECT key FROM current)")
        self.set_meta("source", source)
        self.set_meta("total", str(total))
        con.commit()
        return con.execute("SELECT count(*) FROM queue").fetchone()[0]

    def promote(self, names: Iterable[str], band: float) -> int:
        """Move the named constants up to band, if they're queued lower."""
        changed = 0
        for name in set(names):
            changed += self.con.execute(
                "UPDATE queue SET band = ? WHERE name = ? AND band > ?", (band, name, band)
            ).rowcount
        self.con.commit()
        return changed

    def promote_modules(self, modules: Iterable[str], band: float) -> int:
        changed = 0
        for module in set(modules):
            if module:
                changed += self.con.execute(
                    "UPDATE queue SET band = ? WHERE module = ? AND band > ?", (band, module, band)
                ).rowcount
        self.con.commit()
        return changed

    def take(self, limit: int, max_band: float | None = None, in_jobs: bool = False) -> list[tuple[bytes, str]]:
        """Up to limit (key, text) from the front of the queue: not in a
        batch job, unless in_jobs."""
        where = ("1" if in_jobs else "job IS NULL") + ("" if max_band is None else " AND band <= ?")
        params: list[Any] = [] if max_band is None else [max_band]
        return self.con.execute(
            f"SELECT key, text FROM queue WHERE {where} ORDER BY band, name LIMIT ?", [*params, limit]
        ).fetchall()

    def queued(self) -> int:
        return self.con.execute("SELECT count(*) FROM queue").fetchone()[0]

    def coverage(self) -> float:
        total = int(self.meta("total") or 0)
        return 0.0 if total == 0 else max(0.0, 1 - self.queued() / total)

    # -- vectors and jobs ----------------------------------------------

    def add_vectors(self, pairs: Iterable[tuple[bytes, bytes]]) -> int:
        """Store (key, float16 bytes) pairs and take them off the queue."""
        count = 0
        for k, vec in pairs:
            self.con.execute("INSERT OR REPLACE INTO vectors VALUES (?, ?)", (k, vec))
            self.con.execute("DELETE FROM queue WHERE key = ?", (k,))
            count += 1
        self.con.commit()
        return count

    def record_job(self, job: str, input_file: str, keys: list[bytes], tokens: int, now: float) -> None:
        self.con.execute("INSERT INTO jobs VALUES (?, ?, ?, ?)", (job, input_file, now, tokens))
        self.con.executemany("INSERT INTO job_items VALUES (?, ?, ?)", [(job, i, k) for i, k in enumerate(keys)])
        self.con.executemany("UPDATE queue SET job = ? WHERE key = ?", [(job, k) for k in keys])
        self.con.commit()

    def jobs(self) -> list[tuple[str, str, int]]:
        return self.con.execute("SELECT id, input_file, tokens FROM jobs ORDER BY submitted").fetchall()

    def job_keys(self, job: str) -> list[bytes]:
        return [r[0] for r in self.con.execute("SELECT key FROM job_items WHERE job = ? ORDER BY position", (job,))]

    def finish_job(self, job: str) -> None:
        """Forget a job; anything of it still queued goes back to the queue."""
        self.con.execute("UPDATE queue SET job = NULL WHERE job = ?", (job,))
        self.con.execute("DELETE FROM job_items WHERE job = ?", (job,))
        self.con.execute("DELETE FROM jobs WHERE id = ?", (job,))
        self.con.commit()

    def tokens_in_flight(self) -> int:
        return self.con.execute("SELECT coalesce(sum(tokens), 0) FROM jobs").fetchone()[0]


def read_vectors(path: str) -> dict[bytes, bytes]:
    """Every stored vector, for the server.  Opened read-only."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    try:
        return dict(con.execute("SELECT key, vec FROM vectors"))
    finally:
        con.close()


def stored_count(path: str) -> int:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    try:
        return con.execute("SELECT count(*) FROM vectors").fetchone()[0]
    finally:
        con.close()
