## 1. Groundwork

- [x] 1.1 Confirm OpenAI's current prices for text-embedding-3-small (synchronous and Batch API) and the Batch API's enqueued-token limit for the lowest usage tier; record them in design.md and adjust the cap; verify the design's cost figures match (synchronous $0.02 per 1M tokens confirmed; the batch discount for embeddings is implied, not stated; Build tier queue 20M tokens)
- [x] 1.2 Add the module of each constant to `search_index.lean` and an index format number to `build_index.py`, so an older index rebuilds; verify on the instance that the rebuilt index has modules and `lean_search` results are unchanged (e2e `search-*` scenarios)
- [x] 1.3 Add the `openaiKeyParameter` setting with validation, the config field, the front's environment variable, and `ssm:GetParameter` on its ARN for the front's and instance's roles only when set; verify with settings tests and CDK assertion tests for both cases

## 2. Measure before embedding everything

- [x] 2.1 With a key in the development account, embed the constants through the synchronous endpoint from a script, and run 20 queries with hand-picked answers (such as "the square root of two is irrational" → `irrational_sqrt_two`); verify at least 14 of 20 answers rank in the top 10, or stop and report (embedded all 267,110 for $0.39; plain English found 8 of 20, Lean-style statements 16 of 20: see `spikes/semantic-quality/README.md`)

## 3. The embedding job

- [x] 3.1 Add `embed_store.py` (the SQLite schema, keys, the queue and its bands, vectors as float16) with unit tests `keys_ignore_order_of_fields`, `queue_holds_every_constant_without_a_vector`, `priority_reorders_only` and `upgrade_keeps_unchanged_vectors`
- [x] 3.2 Add `embed_job.py` with an OpenAI client over urllib (embeddings, file upload, batch create, batch status, file download and delete) and the four steps of a run, each committing before the next; verify with unit tests against a fake OpenAI: `drains_to_full_coverage_without_searches` (repeated runs with jobs completing between them, no spool entries, until coverage is 1.0), `resumes_after_restart` (state reopened mid-way, in-flight jobs collected, nothing resubmitted), `failed_job_requeues`, `rate_limit_ends_the_run` and `no_key_does_nothing`
- [x] 3.3 Add the `embed` user, `lean-embed.service` and `lean-embed.timer`, its firewall rules (TCP 443 and DNS only), its log file and CloudWatch stream; verify on the instance that `embed` reaches api.openai.com, `lean` still can't, and the job never changes the activity file's time (stat before and after a run) (checked 2026-12-09: rules in place, the job reached OpenAI, isolation e2e still pass, activity time unchanged)

## 4. Search

- [x] 4.1 Add the spool: the server writes search hits without vectors and the constants used by verified proofs (one extra REPL command after a verified proof); verify with server tests `search_hits_are_spooled` and `verified_proof_constants_are_spooled` (fake REPL), and a check that verification time grows by under 50 ms on the instance
- [x] 4.2 Load vectors into numpy in the server and add cosine search with rank fusion; verify with unit tests `query_alone_returns_matches`, `both_matchers_mark_found_by_both`, `top_hits_of_each_matcher_lead` and `coverage_counts_current_constants`
- [x] 4.3 Embed `query` in the front, pass the vector to `/search`, refuse `query` when off, and fall back to names with `semantic_error` when OpenAI fails; add `semantic_search` to `lean_status`; verify with front tests `query_without_key_is_refused`, `query_is_embedded_and_forwarded`, `openai_failure_still_returns_names` and `status_reports_coverage`

## 5. Documentation and rollout

- [x] 5.1 Document `query`, `matches`, `semantic_error` and `semantic_search` in `docs/api.md`; in the README, the setting, how to create the parameter, the costs, and that queries and Mathlib statements go to OpenAI while the key is set, and nothing does without it
- [x] 5.2 Deploy without a key; verify `lean_status` reports `semantic_search` off, all e2e scenarios pass, and nothing contacts OpenAI (the embed job's log) (all 18 e2e scenarios passed; no store was created)
- [x] 5.3 Deploy with a key; verify coverage rises across stop and start cycles with no searches, a searched name gets a vector within 3 minutes, a `query` search finds `irrational_sqrt_two`, and the job doesn't postpone the idle stop; add e2e scenarios `semantic-irrational-sqrt-two` and `semantic-off-refused` (2026-12-09, seeded with the spike's vectors minus 13,381 `Std` constants: two batch jobs; one collected in 2 minutes, the other while the instance was stopped for 10 minutes and collected 3 minutes after it started, to coverage 1.0; a searched constant got its vector in 40 s; the job left the activity file's time unchanged)
