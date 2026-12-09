"""Fill semantic search's store, a little at a time, while the instance is up.

Run every 2 minutes by lean-embed.timer as the embed user, the only user with
outbound HTTPS besides root.  It never touches the activity file or the
activity parameter, so it can't keep the instance up.  Each run:

1. syncs the queue with lean_search's name index, after an install or upgrade;
2. collects finished batch jobs, including ones that finished while the
   instance was stopped, and requeues failed or expired ones;
3. reads the server's spool: constants searched for, and constants used by
   verified proofs (and their modules), move up the queue;
4. embeds searched constants at once, through the synchronous endpoint;
5. submits batch jobs from the front of the queue while the tokens in flight
   are under the cap.

Every step commits before the next, so a stop mid-run loses at most the step
in progress.  Does nothing unless the deployment names an OpenAI key.
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Callable

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lean_server import embeddings, paths, search  # noqa: E402

BATCH_SIZE = 10_000  # constants per batch job
INPUTS_PER_REQUEST = 100  # constants per request within a batch job
TOKEN_CAP = 10_000_000  # half the Build tier's batch queue limit for the model
URGENT = 200  # searched constants embedded at once, per run
SYNC_CHUNK = 1_000  # constants per synchronous request
FALLBACK = 20_000  # constants per run when batch jobs aren't available


def log(message: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {message}", flush=True)


class OpenAIError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"OpenAI {status}: {message}")
        self.status = status


class RateLimited(OpenAIError):
    pass


class OpenAI:
    """The few OpenAI endpoints the job uses, over urllib."""

    def __init__(self, key: str, base: str = "https://api.openai.com/v1", timeout: float = 120) -> None:
        self.key, self.base, self.timeout = key, base, timeout

    def request(self, method: str, path: str, data: bytes | None = None, content_type: str | None = None) -> bytes:
        headers = {"Authorization": f"Bearer {self.key}"}
        if content_type:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.read()
        except urllib.error.HTTPError as err:
            detail = err.read()[:300].decode(errors="replace")
            raise (RateLimited if err.code == 429 else OpenAIError)(err.code, detail) from None
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise OpenAIError(0, str(err)) from None

    def json(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        data = json.dumps(body).encode() if body is not None else None
        return json.loads(self.request(method, path, data, "application/json" if data else None))

    def embed(self, texts: list[str]) -> list[bytes]:
        """float16 vectors for texts, in order."""
        reply = self.json(
            "POST",
            "/embeddings",
            {
                "model": embeddings.MODEL,
                "input": texts,
                "dimensions": embeddings.DIMENSIONS,
                "encoding_format": "base64",
            },
        )
        ordered = sorted(reply["data"], key=lambda d: d["index"])
        return [embeddings.pack_float32(base64.b64decode(d["embedding"])) for d in ordered]

    def upload(self, name: str, content: bytes) -> str:
        boundary = uuid.uuid4().hex
        body = (
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\nbatch\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                "Content-Type: application/jsonl\r\n\r\n"
            ).encode()
            + content
            + f"\r\n--{boundary}--\r\n".encode()
        )
        reply = self.request("POST", "/files", body, f"multipart/form-data; boundary={boundary}")
        return json.loads(reply)["id"]

    def create_batch(self, input_file: str) -> str:
        return self.json(
            "POST", "/batches", {"input_file_id": input_file, "endpoint": "/v1/embeddings", "completion_window": "24h"}
        )["id"]

    def batch(self, job: str) -> dict[str, Any]:
        return self.json("GET", f"/batches/{job}")

    def content(self, file_id: str) -> bytes:
        return self.request("GET", f"/files/{file_id}/content")

    def delete_file(self, file_id: str) -> None:
        try:
            self.request("DELETE", f"/files/{file_id}")
        except OpenAIError as err:
            log(f"Couldn't delete file {file_id}: {err}")


# -- steps -------------------------------------------------------------


def index_source() -> str | None:
    """Which name index is current: its version, format and time.  None
    while there is none, or only one in an older format (no modules)."""
    try:
        if paths.read(paths.INDEX_FORMAT) != search.FORMAT:
            return None
        return f"{paths.read(paths.INDEX_VERSION)}/{search.FORMAT}/{os.path.getmtime(paths.INDEX):.0f}"
    except OSError:
        return None


def sync(store: embeddings.Store) -> None:
    source = index_source()
    if source is None or store.meta("source") == source:
        return
    con = sqlite3.connect(f"file:{paths.INDEX}?mode=ro", uri=True)
    try:
        queued = store.sync(con.execute("SELECT name, statement, module FROM names"), source)
    finally:
        con.close()
    log(f"Synced with the name index {source}: {queued} constants queued")


def collect(store: embeddings.Store, client: OpenAI) -> int:
    collected = 0
    for job, input_file, _ in store.jobs():
        batch = client.batch(job)
        status = batch.get("status")
        if status == "completed":
            keys = store.job_keys(job)
            pairs = []
            if batch.get("output_file_id"):
                for line in client.content(batch["output_file_id"]).splitlines():
                    entry = json.loads(line)
                    response = entry.get("response") or {}
                    if response.get("status_code") != 200:
                        continue
                    chunk = int(entry["custom_id"][1:])
                    for item in response["body"]["data"]:
                        position = chunk * INPUTS_PER_REQUEST + item["index"]
                        if position < len(keys):
                            pairs.append((keys[position], embeddings.pack_float32(base64.b64decode(item["embedding"]))))
                client.delete_file(batch["output_file_id"])
            if batch.get("error_file_id"):
                client.delete_file(batch["error_file_id"])
            collected += store.add_vectors(pairs)
            store.finish_job(job)
            client.delete_file(input_file)
            log(f"Collected job {job}: {len(pairs)} of {len(keys)} vectors")
        elif status in ("failed", "expired", "cancelled"):
            store.finish_job(job)
            client.delete_file(input_file)
            log(f"Job {job} {status}; its constants are back on the queue")
    return collected


def read_spool(store: embeddings.Store) -> None:
    try:
        names = sorted(os.listdir(paths.SPOOL))
    except OSError:
        return
    searched: set[str] = set()
    used: set[str] = set()
    for name in names:
        if not name.endswith(".jsonl"):
            continue
        path = os.path.join(paths.SPOOL, name)
        try:
            with open(path) as f:
                for line in f:
                    entry = json.loads(line)
                    searched.update(entry.get("searched", []))
                    used.update(entry.get("used", []))
            os.remove(path)
        except (OSError, ValueError) as err:
            log(f"Skipped spool file {name}: {err}")
    if searched:
        store.promote(searched, embeddings.SEARCHED)
    if used:
        store.promote(used, embeddings.USED)
        con = sqlite3.connect(f"file:{paths.INDEX}?mode=ro", uri=True)
        try:
            modules = {
                row[0]
                for n in used
                for row in con.execute("SELECT module FROM names WHERE name LIKE ? AND name = ?", (f"%{n}%", n))
            }
        finally:
            con.close()
        store.promote_modules(modules, embeddings.USED_MODULE)


def embed_now(
    store: embeddings.Store, client: OpenAI, limit: int, max_band: float | None, in_jobs: bool = False
) -> int:
    done = 0
    while done < limit:
        items = store.take(min(SYNC_CHUNK, limit - done), max_band, in_jobs)
        if not items:
            break
        vectors = client.embed([t for _, t in items])
        done += store.add_vectors(zip([k for k, _ in items], vectors))
    return done


def submit(store: embeddings.Store, client: OpenAI, now: Callable[[], float]) -> int:
    submitted = 0
    while store.tokens_in_flight() < TOKEN_CAP:
        items = store.take(BATCH_SIZE)
        if not items:
            break
        lines = []
        for chunk, start in enumerate(range(0, len(items), INPUTS_PER_REQUEST)):
            body = {
                "model": embeddings.MODEL,
                "input": [t for _, t in items[start : start + INPUTS_PER_REQUEST]],
                "dimensions": embeddings.DIMENSIONS,
                "encoding_format": "base64",
            }
            lines.append(
                json.dumps({"custom_id": f"c{chunk}", "method": "POST", "url": "/v1/embeddings", "body": body})
            )
        input_file = client.upload("embed.jsonl", ("\n".join(lines) + "\n").encode())
        try:
            job = client.create_batch(input_file)
        except RateLimited:
            client.delete_file(input_file)
            raise
        except OpenAIError as err:
            client.delete_file(input_file)
            if 400 <= err.status < 500 and err.status not in (401, 403):
                # No batch queue on this account (OpenAI's Free tier): embed
                # synchronously instead, at the full price
                log(f"Batch jobs aren't available ({err}); embedding synchronously")
                return submitted + embed_now(store, client, FALLBACK, None)
            raise
        store.record_job(job, input_file, [k for k, _ in items], embeddings.estimate_tokens(t for _, t in items), now())
        submitted += len(items)
    return submitted


def run(store: embeddings.Store, client: OpenAI, now: Callable[[], float] = time.time) -> dict[str, Any]:
    """One run of the job; what it did."""
    sync(store)
    result: dict[str, Any] = {"collected": collect(store, client)}
    read_spool(store)
    # Searched constants can't wait for a batch job, even one that holds them
    result["urgent"] = embed_now(store, client, URGENT, embeddings.SEARCHED, in_jobs=True)
    try:
        result["submitted"] = submit(store, client, now)
    except RateLimited as err:
        log(f"Rate limited; trying again next run: {err}")
        result["submitted"] = 0
    result["queued"] = store.queued()
    result["coverage"] = round(store.coverage(), 4)
    result["jobs"] = len(store.jobs())
    return result


# -- main --------------------------------------------------------------


def key_parameter() -> str | None:
    try:
        with open(paths.CONFIG) as f:
            return json.load(f).get("openai_key_parameter") or None
    except (OSError, ValueError):
        return None


def read_key(parameter: str) -> str:
    region = "eu-west-1"
    try:
        with open("/etc/manicule/bootstrap.env") as f:
            for line in f:
                if line.startswith("REGION="):
                    region = line.strip().split("=", 1)[1]
    except OSError:
        pass
    done = subprocess.run(
        ["aws", "ssm", "get-parameter", "--region", region, "--with-decryption", "--name", parameter,
         "--query", "Parameter.Value", "--output", "text"],
        capture_output=True, text=True, timeout=30,
    )  # fmt: skip
    if done.returncode != 0:
        raise RuntimeError(f"couldn't read the key parameter {parameter}: {done.stderr.strip()[:300]}")
    return done.stdout.strip()


def main() -> int:
    parameter = key_parameter()
    if not parameter:
        return 0
    if not os.path.exists(paths.INDEX):
        log("lean_search's name index isn't built yet")
        return 0
    try:
        client = OpenAI(read_key(parameter))
        store = embeddings.Store(paths.EMBED_DB)
        try:
            result = run(store, client)
        finally:
            store.close()
    except OpenAIError as err:
        log(f"{'ERROR ' if err.status in (401, 403) else ''}OpenAI refused a request: {err}")
        return 1
    except Exception as err:
        log(f"ERROR the embedding job failed: {err!r}")
        return 1
    log("Run: " + json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
