"""Spike: embed every constant in lean_search's index with OpenAI's
text-embedding-3-small (512 dimensions) and check whether 20
natural-language queries find hand-picked answers in the top 10.

Runs on the instance as root (which has network), reading the key from the
SecureString parameter named by KEY_PARAM.  Stores the vectors keyed as the
semantic-search design says, so they can seed the real index later.

    KEY_PARAM=/manicule/openai-api-key REGION=eu-west-1 python3 embed_test.py
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request

import numpy as np

NAMES = "/opt/lean/search/names.db"
STORE = "/opt/lean/search/spike-vectors.db"
QUERIES = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.environ.get("QUERIES", "queries.json"))
MODEL, DIMS, BATCH = "text-embedding-3-small", 512, 1000


def key() -> str:
    out = subprocess.run(
        [
            "aws",
            "ssm",
            "get-parameter",
            "--region",
            os.environ.get("REGION", "eu-west-1"),
            "--with-decryption",
            "--name",
            os.environ["KEY_PARAM"],
            "--query",
            "Parameter.Value",
            "--output",
            "text",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def words(name: str) -> str:
    return " ".join(w for w in re.split(r"[._]|(?<=[a-z0-9])(?=[A-Z])", name) if w)


def text(name: str, statement: str) -> str:
    return f"{words(name)}: {' '.join(statement.split())[:1500]}"


def digest(name: str, statement: str) -> bytes:
    return hashlib.sha256(f"{name}\0{statement}".encode()).digest()[:16]


def embed(api_key: str, inputs: list[str]) -> tuple[list[list[float]], int]:
    body = json.dumps({"model": MODEL, "input": inputs, "dimensions": DIMS}).encode()
    for attempt in range(8):
        request = urllib.request.Request(
            "https://api.openai.com/v1/embeddings",
            data=body,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                reply = json.loads(response.read())
            return [d["embedding"] for d in sorted(reply["data"], key=lambda d: d["index"])], reply["usage"][
                "total_tokens"
            ]
        except urllib.error.HTTPError as err:
            if err.code in (429, 500, 502, 503) and attempt < 7:
                time.sleep(2**attempt)
                continue
            raise RuntimeError(f"OpenAI {err.code}: {err.read()[:300]!r}") from None
    raise RuntimeError("unreachable")


def main() -> None:
    api_key = key()
    names = sqlite3.connect(f"file:{NAMES}?mode=ro", uri=True).execute("SELECT name, statement FROM names").fetchall()
    store = sqlite3.connect(STORE)
    store.execute("CREATE TABLE IF NOT EXISTS vectors(key BLOB PRIMARY KEY, vec BLOB)")
    have = {row[0] for row in store.execute("SELECT key FROM vectors")}
    todo = [(n, s) for n, s in names if digest(n, s) not in have]
    print(f"{len(names)} constants, {len(have)} already embedded, {len(todo)} to go", flush=True)
    tokens, began = 0, time.monotonic()
    for i in range(0, len(todo), BATCH):
        chunk = todo[i : i + BATCH]
        vectors, used = embed(api_key, [text(n, s) for n, s in chunk])
        tokens += used
        store.executemany(
            "INSERT OR REPLACE INTO vectors VALUES (?, ?)",
            [(digest(n, s), np.asarray(v, dtype=np.float16).tobytes()) for (n, s), v in zip(chunk, vectors)],
        )
        store.commit()
        if (i // BATCH) % 20 == 0:
            print(f"{i + len(chunk)} done, {tokens} tokens, {time.monotonic() - began:.0f} s", flush=True)
    cost = tokens / 1e6 * 0.02
    took = time.monotonic() - began
    print(f"Embedded {len(todo)} constants: {tokens} tokens (${cost:.2f} at $0.02/1M) in {took:.0f} s", flush=True)

    vec_of = {k: v for k, v in store.execute("SELECT key, vec FROM vectors")}
    rows = [(n, s) for n, s in names if digest(n, s) in vec_of]
    matrix = np.stack([np.frombuffer(vec_of[digest(n, s)], dtype=np.float16) for n, s in rows]).astype(np.float32)
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    queries = json.load(open(QUERIES))
    qvecs, _ = embed(api_key, [q["q"] for q in queries])
    found, report = 0, []
    for q, qv in zip(queries, qvecs):
        v = np.asarray(qv, dtype=np.float32)
        v /= np.linalg.norm(v)
        began = time.monotonic()
        scores = matrix @ v
        top = np.argsort(-scores)[:10]
        took = (time.monotonic() - began) * 1000
        top_names = [rows[i][0] for i in top]
        rank = next((r + 1 for r, n in enumerate(top_names) if n in q["a"]), None)
        found += rank is not None
        report.append({"q": q["q"], "rank": rank, "top3": top_names[:3], "ms": round(took)})
    for r in report:
        print(json.dumps(r, ensure_ascii=False))
    print(f"FOUND {found}/20 in the top 10 (threshold 14)")


if __name__ == "__main__":
    main()
