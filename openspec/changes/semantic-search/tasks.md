## 1. Groundwork

- [ ] 1.1 Confirm OpenAI's current prices for text-embedding-3-small (synchronous and Batch API) and the Batch API's enqueued-token limit for the lowest usage tier; record them in design.md and adjust the cap; verify the design's cost figures match
- [ ] 1.2 Add the module of each constant to `search_index.lean` and an index format number to `build_index.py`, so an older index rebuilds; verify on the instance that the rebuilt index has modules and `lean_search` results are unchanged (e2e `search-*` scenarios)
- [ ] 1.3 Add the `openaiKeyParameter` setting with validation, the config field, the front's environment variable, and `ssm:GetParameter` on its ARN for the front's and instance's roles only when set; verify with settings tests and CDK assertion tests for both cases

## 2. Measure before embedding everything

- [ ] 2.1 With a key in the development account, embed the band-2 constants through the synchronous endpoint from a script, and run 20 natural-language queries with hand-picked answers (such as "the square root of two is irrational" → `irrational_sqrt_two`); verify at least 14 of 20 answers rank in the top 10, or stop and report

## 3. The embedding job

- [ ] 3.1 Add `embed_store.py` (the SQLite schema, keys, the queue and its bands, vectors as float16) with unit tests `keys_ignore_order_of_fields`, `queue_holds_every_constant_without_a_vector`, `priority_reorders_only` and `upgrade_keeps_unchanged_vectors`
- [ ] 3.2 Add `embed_job.py` with an OpenAI client over urllib (embeddings, file upload, batch create, batch status, file download and delete) and the four steps of a run, each committing before the next; verify with unit tests against a fake OpenAI: `drains_to_full_coverage_without_searches` (repeated runs with jobs completing between them, no spool entries, until coverage is 1.0), `resumes_after_restart` (state reopened mid-way, in-flight jobs collected, nothing resubmitted), `failed_job_requeues`, `rate_limit_ends_the_run` and `no_key_does_nothing`
- [ ] 3.3 Add the `embed` user, `lean-embed.service` and `lean-embed.timer`, its firewall rules (TCP 443 and DNS only), its log file and CloudWatch stream; verify on the instance that `embed` reaches api.openai.com, `lean` still can't, and the job never changes the activity file's time (stat before and after a run)

## 4. Search

- [ ] 4.1 Add the spool: the server writes search hits without vectors and the constants used by verified proofs (one extra REPL command after a verified proof); verify with server tests `search_hits_are_spooled` and `verified_proof_constants_are_spooled` (fake REPL), and a check that verification time grows by under 50 ms on the instance
- [ ] 4.2 Load vectors into numpy in the server and add cosine search with rank fusion; verify with unit tests `query_alone_returns_matches`, `both_matchers_mark_found_by_both`, `top_hits_of_each_matcher_lead` and `coverage_counts_current_constants`
- [ ] 4.3 Embed `query` in the front, pass the vector to `/search`, refuse `query` when off, and fall back to names with `semantic_error` when OpenAI fails; add `semantic_search` to `lean_status`; verify with front tests `query_without_key_is_refused`, `query_is_embedded_and_forwarded`, `openai_failure_still_returns_names` and `status_reports_coverage`

## 5. Documentation and rollout

- [ ] 5.1 Document `query`, `matches`, `semantic_error` and `semantic_search` in `docs/api.md`; in the README, the setting, how to create the parameter, the costs, and that queries and Mathlib statements go to OpenAI while the key is set, and nothing does without it
- [ ] 5.2 Deploy without a key; verify `lean_status` reports `semantic_search` off, all e2e scenarios pass, and nothing contacts OpenAI (the embed job's log)
- [ ] 5.3 Deploy with a key; verify coverage rises across two stop and start cycles with no searches, a searched name gets a vector within a minute, a `query` search finds `irrational_sqrt_two`, and the instance still stops on schedule with work queued; add e2e scenarios `semantic-irrational-sqrt-two` and `semantic-off-refused`
