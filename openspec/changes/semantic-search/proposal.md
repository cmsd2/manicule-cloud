## Why

`lean_search` (lean-verification-mvp, task group 9) finds a lemma when the caller can guess fragments of its name. Many useful lemmas have names nobody would guess, and the prover in Manicule then falls back to slow searches through `lean_check`. Searching by meaning ("the square root of two is irrational") needs embeddings of every statement. Mathlib's default imports hold about 296,000 public constants, about 24M tokens to embed, which costs about $0.48 with OpenAI's text-embedding-3-small at $0.02 per 1M tokens, or about half that through its Batch API, whose 50% discount OpenAI's batch guide implies for embeddings without its pricing page listing it.

The Manicule app asked for this, and the user approved sending natural-language queries to OpenAI for embedding. The same content already goes to OpenAI from the device, on the user's key, for voice and proving.

## What Changes

- **A `query`** for `lean_search`, alongside the existing name fragments: a Lean-style statement of what the lemma says, such as `Real.exp (x + y) = Real.exp x * Real.exp y`. A spike found that form twice as effective as plain English (16 against 8 of 20 test questions). When it is given, the result adds a merged list, `matches`, ranking constants by cosine similarity over whatever is embedded and by the name queries' hits, each marked with the matcher (or both) that found it. Without `query`, `lean_search` behaves exactly as today.
- **An embedding index that fills itself.** A background job on the instance keeps a persistent queue of every indexed constant without a vector and submits OpenAI Batch API jobs from the front of the queue while the instance is up, until coverage reaches 100%. It records batch IDs on the data volume and collects results at the next start, so coverage rises across sessions even when nobody searches. It never counts as activity: it neither keeps the instance awake nor delays the idle stop.
- **Priority reorders the queue, never its scope:** name hits of recent searches first (embedded within a minute through the synchronous endpoint), then constants used by proofs the service verified and their modules' neighbours, then common areas (basic algebra, order, `Nat`, `Int`, `Real`, limits), then everything else.
- **Upgrades re-embed only what changed:** each vector is keyed by a hash of the constant's name and statement.
- **`lean_status`** reports semantic search's state and coverage in a new field, `semantic_search`. The existing `search` field keeps its meaning.
- **The OpenAI key** is a SecureString SSM parameter the self-hoster creates and names in a new setting, `openaiKeyParameter`. Without it, semantic search is off, `query` is refused with a clear message, and nothing goes to OpenAI. Only the front (to embed queries) and the instance's embedding job can read it; Lean never can.
- **Documentation:** the README and `docs/api.md` say that queries and Mathlib statements go to OpenAI to be embedded, what it costs, and that leaving the key unset turns all of it off.

## Capabilities

### New Capabilities

- `semantic-search`: the `query` argument and the merged `matches` list; the embedding queue, its order and its progress across restarts; keeping clear of the idle stop; the OpenAI key setting and what happens without it; `lean_status`'s `semantic_search` field.

### Modified Capabilities

None. The name search's requirements live in the unarchived lean-verification-mvp change and don't change: `queries`, `limit` and `results` behave as specified there.

## Impact

- **Instance:** a new `embed` user and `lean-embed` timer and service, the only process with outbound network after installation besides the boot fetcher; a module field in the name index (rebuilt once); vectors and queue state in SQLite on the data volume (about 300 MB at full coverage, float16); numpy from the Amazon Linux repository for cosine search in the server.
- **Front Lambda:** embeds `query` through OpenAI's synchronous endpoint (it already has internet access, outside the VPC), passes the vector to the instance, and reads the key parameter.
- **CDK:** the `openaiKeyParameter` setting; read access to that one parameter for the front's role and the instance's role; nothing when the setting is absent.
- **Costs:** a one-off of about $0.25 to $0.50 per full embedding, then only what upgrades change; queries cost fractions of a cent per thousand. No new standing charge: SecureString parameters on the standard tier are free, and the storage fits the existing data volume.
- **Privacy:** queries leave the deployment for OpenAI when the key is set.

## Non-goals

- Other embedding providers or local models. The spike in the MVP's search work found a local model would add an ML runtime and about half an hour of CPU per install to the instance.
- Informal descriptions of lemmas (generated text to embed in place of formal statements), as LeanSearch does. A later change can add them if the formal-statement embeddings rank poorly.
- Semantic search over all of Mathlib (`full_mathlib`). The index covers the default imports, as the name search does.
- Docstrings: almost none are present in the REPL's environment.
