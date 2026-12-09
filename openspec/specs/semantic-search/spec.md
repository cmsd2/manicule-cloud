# semantic-search Specification

## Purpose
Searching the default imports' constants by meaning: the `query` argument of
`lean_search`, the embedding index behind it and how it fills, the OpenAI key
that turns it on, and what clients see of its progress.

## Requirements

### Requirement: Searching by meaning
When semantic search is on, `lean_search` SHALL accept an optional `query`, a
string of 1 to 500 characters, alongside or instead of `queries`. The
documentation SHALL tell clients to write it as a Lean-style statement, which
finds lemmas about twice as often as plain English. With `query`, the result SHALL add `matches`: one list of at most
`limit` entries, each with the constant's `name`, its `statement` (one line,
cut at 400 characters), `found_by` (`["semantic"]`, `["name"]` or both) and,
for semantic hits, its cosine `score`. The list SHALL merge the semantic
ranking over the embedded constants with the hits of `queries`, if given.
`results` SHALL be unchanged and present only when `queries` is given.

#### Scenario: A query alone
- **WHEN** a client searches with only `query` "the square root of two is irrational", and `irrational_sqrt_two` is embedded
- **THEN** `matches` includes `irrational_sqrt_two` with `found_by` `["semantic"]` and a score, and the result has no `results`

#### Scenario: Both matchers find a constant
- **WHEN** a client searches with `queries` `[["irrational", "sqrt", "two"]]` and `query` "the square root of two is irrational"
- **THEN** `irrational_sqrt_two` appears once in `matches`, with `found_by` `["name", "semantic"]`, and `results` is as without `query`

#### Scenario: Merged ranking
- **WHEN** one constant is the top name hit and another the top semantic hit
- **THEN** both appear before any constant ranked lower by both matchers

### Requirement: Semantic search is off without a key
Semantic search SHALL be on only when the deployment names an OpenAI key
parameter that exists. When it is off, nothing SHALL be sent to OpenAI, a
search with `query` SHALL be refused with a message saying semantic search
isn't configured, and name searches SHALL work as before.

#### Scenario: No key
- **WHEN** the deployment has no `openaiKeyParameter` and a client searches with `query`
- **THEN** the result is an error saying semantic search isn't configured, and no request goes to OpenAI

#### Scenario: Names without a key
- **WHEN** the deployment has no key and a client searches with `queries` only
- **THEN** the result is the same as before this change

### Requirement: Only the embedding paths can read the key
The front Lambda and the instance's embedding job SHALL be the only readers of
the key. The instance's role SHALL be able to read that one parameter only.
Lean and Maxima processes SHALL have no way to read it.

#### Scenario: Lean can't reach the key
- **WHEN** a `lean_check` runs code that tries to read the key parameter through the AWS API or the instance metadata service
- **THEN** it fails for lack of network, and no file the lean user can read contains the key

#### Scenario: Roles
- **WHEN** the stack is synthesised with a key parameter
- **THEN** only the front's role and the instance's role allow reading it, each on that parameter's ARN alone

### Requirement: The index fills to complete coverage
While semantic search is on, the instance SHALL embed every indexed constant
over time, whether or not anyone searches. It SHALL keep a persistent queue of
constants without vectors, submit OpenAI batch jobs from its front while the
instance is up, within a cap on tokens in flight, and collect finished jobs
whenever the instance is up, including jobs that finished while it was
stopped. Progress SHALL survive restarts and stops.

#### Scenario: Coverage with no searches
- **WHEN** semantic search is turned on and the instance runs, stopping and starting, with no searches at all
- **THEN** coverage rises with each period of uptime until every constant has a vector

#### Scenario: A batch that finishes while the instance is stopped
- **WHEN** the instance stops after submitting a batch job, and OpenAI completes the job before the next start
- **THEN** the next start collects its vectors and coverage rises without resubmitting

### Requirement: Priority reorders the queue
The queue SHALL be ordered: constants among a search's name hits that lack
vectors first, then constants used by proofs `lean_verify` verified and other
constants of their modules, then constants in a configured list of common
areas, then the rest. Changing the order SHALL NOT change which constants are
queued. Search hits SHALL be embedded within 3 minutes of the search while
the instance is up.

#### Scenario: A searched name gets embedded
- **WHEN** a name search returns a constant without a vector and the instance stays up
- **THEN** the constant has a vector within 3 minutes

#### Scenario: Used lemmas come next
- **WHEN** `lean_verify` verifies a proof that uses `Nat.Prime.two_le`
- **THEN** `Nat.Prime.two_le` and the other constants of its module move ahead of constants not in common areas

### Requirement: Indexing never keeps the instance up
Embedding work SHALL NOT count as activity: it SHALL NOT postpone the idle
stop or the reaper, and the instance SHALL stop on schedule with work still
queued.

#### Scenario: Idle with work queued
- **WHEN** the queue holds constants and no client calls for the idle period
- **THEN** the instance stops on schedule

### Requirement: Upgrades re-embed only what changed
Each vector SHALL be keyed by a hash of the constant's name and statement.
After a Mathlib upgrade, constants whose name and statement are unchanged
SHALL keep their vectors; new and changed ones SHALL join the queue.

#### Scenario: An upgrade
- **WHEN** the version changes and 2% of constants are new or changed
- **THEN** coverage right after the new index is built is about 98%, and the queue holds the 2%

### Requirement: Clients see semantic search's progress
`lean_status`, when the service is ready, SHALL include `semantic_search`:
`{"state": "off"}` without a key, or `{"state": "on", "coverage": c}`, where
`c` is the fraction of indexed constants with vectors, from 0 to 1.

#### Scenario: Coverage in the status
- **WHEN** a third of the constants have vectors
- **THEN** `lean_status` reports `"semantic_search": {"state": "on", "coverage": 0.33}` (to two places)
