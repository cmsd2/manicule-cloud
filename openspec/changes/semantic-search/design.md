## Context

See proposal.md for why. What exists after lean-verification-mvp's task group 9:

- `build_index.py` (run by `lean-index.service` at boot) has Lean print every public constant of the default imports with its type, through the REPL's own `module` / `public import` header against the in-memory copy of the files, and loads them into an SQLite FTS5 trigram table, `/opt/lean/search/names.db`, keyed by version. About 296,000 constants, 8 minutes.
- The Lean server runs as the `lean` user, whose new outbound connections the firewall rejects, metadata service included. `/search` reads `names.db` without the REPL lock.
- The front Lambda runs outside the VPC (it has internet access) and reaches the instance through the forwarder.
- The idle timer stops the instance after the idle period with no requests (the activity file), and the reaper stops it from outside after the idle period plus 10 minutes with no activity parameter updates.

## Goals / Non-Goals

**Goals:**
- Lean and Maxima keep no network and no credentials.
- Indexing costs about $0.25 to $0.50 once per Mathlib version, plus changes.
- Search latency with `query` stays under a second: one embedding call plus a brute-force cosine pass.

**Non-Goals:**
- An approximate nearest-neighbour index. 296,000 vectors fit brute force.
- Tuning the ranking beyond rank fusion until there is evidence it needs it.

## Decisions

### The front embeds queries; the instance only compares vectors

The Lean server can't reach OpenAI (the `lean` user has no network), and giving it network would undo the isolation of the process that also drives untrusted Lean code. So the front Lambda embeds `query` with OpenAI's synchronous embeddings endpoint (text-embedding-3-small, `dimensions: 512`) and passes the vector to `/search` with the fragments. The front reads the key from the SecureString parameter once per container and keeps it for 5 minutes. If OpenAI fails or takes over 5 seconds, the front still searches names and adds `"semantic_error": "<sentence>"` to the result, so a name search never fails because of OpenAI.

*Alternative:* a separate network-enabled helper on the instance for query embedding. Rejected: it adds a second key reader and a local IPC path for no gain, since the front already has internet access.

### A separate `embed` user and service does the indexing

`lean-embed.service` (oneshot) runs every 2 minutes from `lean-embed.timer`, as a new `embed` user, with `Nice=19`. The firewall gives `embed` outbound TCP 443 and DNS only. It gets the key with `aws ssm get-parameter --with-decryption` through the instance role, which may read that one parameter. It touches neither the activity file nor the activity parameter, so it can't delay either stop. A stop mid-run loses at most the run in progress: every step commits before the next.

Each run:

1. **Collect.** Poll in-flight batch jobs. For each completed job, download its output file, store the vectors, and delete the job's files at OpenAI. Failed or expired jobs put their constants back on the queue.
2. **Requests.** Read the spool of priority requests the Lean server wrote (below) and move those constants up the queue.
3. **Urgent.** Embed up to 200 queued search hits through the synchronous endpoint, so searched names get vectors within a minute.
4. **Submit.** While tokens in flight are under the cap (default 10M, half the Build tier's batch queue limit of 20M tokens for this model), take up to 20,000 constants from the front of the queue, write a batch input file (100 inputs per request, `dimensions: 512`), upload it and create a batch job for `/v1/embeddings` with a 24-hour window. Record the job ID and its constants. OpenAI's limits per batch are 50,000 embedding inputs, 50,000 requests and 200 MB, and per request 2,048 inputs and 300,000 tokens, so these sizes stay well inside them.

An account on OpenAI's Free tier has no batch queue. When creating a batch fails for that reason, the job falls back to the synchronous endpoint for the whole queue, at up to 20,000 constants per run, and logs that it did.

A rate-limit or quota error ends the run without changes; the next run retries.

*Alternative:* the synchronous endpoint for everything. Rejected: twice the price, and it needs the instance up for the whole 24M tokens, while batch jobs finish at OpenAI while the instance is stopped.

### State lives in SQLite on the data volume

`/opt/lean/search/embed.db`, owned by `embed` and readable by `lean`:

- `vectors(key BLOB PRIMARY KEY, vec BLOB)`: key is SHA-256 of `name || '\0' || statement`, truncated to 16 bytes; vec is 512 float16 values (1 KB). About 300 MB at full coverage.
- `queue(key PRIMARY KEY, priority INTEGER, name, module, text)`: constants of the current index without a vector.
- `jobs(id PRIMARY KEY, input_file, submitted_at, tokens, status)` and `job_items(job, custom_id, position, key)`.

When `build_index.py` builds a new version's index, it records each constant's key, and `lean-embed` refills the queue with the keys that have no vector. Unchanged constants keep their vectors across upgrades. Vectors of constants no longer in the index stay until the next full rebuild; they cost disk only.

### Priority: four bands, and only the order changes

Lower numbers go first. The queue always holds every constant without a vector, so priority can't leave anything out.

| Band | Source |
|---|---|
| 0 | Name hits of searches, from the spool |
| 1 | Constants used by proofs `lean_verify` verified, then the other constants of their modules (band 1.5) |
| 2 | Constants whose module starts with a common-area prefix (`Mathlib.Algebra.Group`, `Mathlib.Algebra.Order`, `Mathlib.Order`, `Mathlib.Data.Nat`, `Mathlib.Data.Int`, `Mathlib.Data.Real`, `Mathlib.Analysis.SpecificLimits`, `Mathlib.Topology.Order`) |
| 3 | The rest |

The Lean server can't write `embed.db` (owned by `embed`), so it appends requests to a spool directory both can write, `/var/lib/manicule/embed-spool`: one JSON line per search (its name hits without vectors) and per verified proof (the constants its term uses). After a verified proof, the server asks the REPL for `(← getConstInfo `manicule_target).value!.getUsedConstants` in the proof's environment: one extra command, a few milliseconds.

The name index gains each constant's module (`env.getModuleIdxFor?`), for bands 1.5 and 2. The index format gets a number, so existing indexes rebuild once.

### Text to embed

`"<name split into words>: <statement>"`, for example `"Int even pow: ∀ {m : ℤ} {n : ℕ}, Even (m ^ n) ↔ Even m ∧ n ≠ 0"`. Names split at `.`, `_` and lower-to-upper case changes. About 80 tokens per constant.

### Search on the instance: numpy over float16

The server loads the vectors of the current index into a float16 numpy array (about 300 MB at full coverage) with a parallel array of row numbers into `names.db`, and reloads when `embed.db`'s vector count has changed, checked at most every 2 minutes. A query converts 50,000 rows at a time to float32 and takes dot products with the normalised query vector, keeping the top `4 × limit`. numpy comes from the Amazon Linux repository (`python3-numpy`, installed at boot like the other packages).

### Merging: reciprocal rank fusion

`matches` ranks each constant by `Σ 1 / (60 + rank)` over the matchers that found it: the semantic ranking, and the name hits of all `queries` in their order (shortest first). The top `limit` go out, each with `found_by` and, for semantic hits, `score`. A constant found by both ranks above one found by either alone at similar ranks, and the top hit of each matcher stays near the top.

### The setting, roles and status

- CDK setting `openaiKeyParameter`: the name of a SecureString parameter, optional, validated as a parameter name. When set: the config parameter carries it, the front gets it in its environment, and both roles get `ssm:GetParameter` on its ARN alone. Parameters encrypted with the default `aws/ssm` key need no KMS statement; a customer key would need `kms:Decrypt` (documented, not supported in this change). When unset: no permission exists, `lean-embed` exits at once, and the front refuses `query`.
- `/health` adds `semantic: {"state": "off"}` or `{"state": "on", "coverage": c}`; the front copies it into `lean_status` as `semantic_search`. Coverage comes from the server's last reload.

### Prices and limits (checked 2026-12-09)

From OpenAI's documentation (developers.openai.com, which platform.openai.com now redirects to):

- text-embedding-3-small costs $0.02 per 1M tokens on the synchronous endpoint ([pricing](https://developers.openai.com/api/docs/pricing), [model page](https://developers.openai.com/api/docs/models/text-embedding-3-small)). A full index of about 24M tokens costs about $0.48.
- The [Batch guide](https://developers.openai.com/api/docs/guides/batch) offers a 50% discount on synchronous prices and lists `/v1/embeddings`, but the pricing page has no batch row for embeddings, so $0.01 per 1M ($0.24 for a full index) is likely but unconfirmed. Either way the total is under $0.50.
- Batch queue limit for this model: none on Free, 20M tokens on Build, 500M on Launch ([model page](https://developers.openai.com/api/docs/models/text-embedding-3-small)).

## Risks / Trade-offs

- [Formal statements embed poorly against English queries] → Measured (spikes/semantic-quality): 20 questions in plain English found their answer in the top 10 for 8; the same questions as Lean-style statements, 16. So `query` is documented as a Lean-style statement, which the app's prover can write. Informal descriptions, which would help English, stay a later change.
- [The account's batch queue limit may be lower than the cap] → A limit error ends the run and the next one retries; a Free-tier account falls back to the synchronous endpoint.
- [The `embed` user has network on a box that runs untrusted code] → Only through its own processes: Lean runs as `lean`, with no network, and can't read `embed.db`'s directory for writing, or the key. The `embed` user's egress is limited to TCP 443 and DNS.
- [Memory: 300 MB of vectors in the server] → Fits the 70% cap on every allowed instance type alongside the REPL; the server loads vectors only when semantic search is on.
- [A batch job finishing after its 24-hour window] → Expired jobs requeue their constants; results already returned are kept.
- [Query text leaves the deployment] → Documented in the README and `docs/api.md`; unsetting the parameter stops it.

## Migration Plan

Deploying this change with no `openaiKeyParameter` changes nothing visible except `lean_status`'s new `"semantic_search": {"state": "off"}` and a one-off name index rebuild for the module field (8 minutes, `lean_search` answers `indexing` meanwhile). To turn semantic search on, create the SecureString parameter, set `-c openaiKeyParameter=<name>`, and deploy. To turn it off, deploy without it; `embed.db` stays on the data volume for the next time.
