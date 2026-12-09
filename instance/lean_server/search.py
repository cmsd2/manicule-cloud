"""lean_search: find names in the default imports by fragments of the name.

The index is an SQLite FTS5 table with the trigram tokenizer, built at
install by build_index.py: one row per public constant, with its name and
its type pretty-printed.  A fragment of three or more characters narrows the
search through the index; shorter ones scan the table, about 0.1 s.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from typing import Any

FRAGMENT = re.compile(r"^[A-Za-z0-9_.']{1,64}$")
MAX_QUERIES = 10
MAX_FRAGMENTS = 4
DEFAULT_LIMIT = 25
MAX_LIMIT = 100
STATEMENT_CHARS = 400

SCHEMA = "CREATE VIRTUAL TABLE names USING fts5(name, statement, tokenize='trigram case_sensitive 0', detail=none)"


class Refused(ValueError):
    """A request the search can't run, with a message for the caller."""


def parse(body: dict[str, Any]) -> tuple[list[list[str]], int]:
    """The queries, lower-cased, and the limit from a request body."""
    queries = body.get("queries")
    if not isinstance(queries, list) or not 1 <= len(queries) <= MAX_QUERIES:
        raise Refused(f"queries must be a list of 1 to {MAX_QUERIES} queries")
    parsed = []
    for query in queries:
        if not isinstance(query, list) or not 1 <= len(query) <= MAX_FRAGMENTS:
            raise Refused(f"each query must be a list of 1 to {MAX_FRAGMENTS} fragments")
        for fragment in query:
            if not isinstance(fragment, str) or not FRAGMENT.match(fragment):
                raise Refused(f"fragments use only letters, digits, _ . and ': {fragment!r}")
        parsed.append([fragment.lower() for fragment in query])
    limit = body.get("limit", DEFAULT_LIMIT)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
        raise Refused(f"limit must be a whole number from 1 to {MAX_LIMIT}")
    return parsed, limit


def shorten(statement: str) -> str:
    """One line, at most STATEMENT_CHARS characters."""
    flat = " ".join(statement.split())
    return flat if len(flat) <= STATEMENT_CHARS else flat[: STATEMENT_CHARS - 1] + "…"


class Index:
    def __init__(self, path: str) -> None:
        self.path = path

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(f"file:{self.path}?mode=ro&immutable=1", uri=True)

    def count(self) -> int:
        with closing(self.connect()) as con:
            return con.execute("SELECT count(*) FROM names").fetchone()[0]

    def search(self, queries: list[list[str]], limit: int) -> list[list[str]]:
        """One list per query of "name : statement", shortest names first.
        Each name contains every fragment of its query, ignoring case."""
        results = []
        with closing(self.connect()) as con:
            for fragments in queries:
                # LIKE uses the trigram index (its _ matches any character);
                # instr then keeps only exact matches
                where = " AND ".join("name LIKE ? AND instr(lower(name), ?) > 0" for _ in fragments)
                params: list[Any] = []
                for fragment in fragments:
                    params += [f"%{fragment}%", fragment]
                rows = con.execute(
                    f"SELECT name, statement FROM names WHERE {where} ORDER BY length(name), name LIMIT ?",
                    [*params, limit],
                ).fetchall()
                results.append([f"{name} : {shorten(statement)}" for name, statement in rows])
        return results


def build(path: str, rows: Any) -> int:
    """Write an index of (name, statement) rows to path; the row count."""
    con = sqlite3.connect(path)
    try:
        con.execute(SCHEMA)
        con.executemany("INSERT INTO names(name, statement) VALUES (?, ?)", rows)
        con.execute("INSERT INTO names(names) VALUES ('optimize')")
        con.commit()
        return con.execute("SELECT count(*) FROM names").fetchone()[0]
    finally:
        con.close()
