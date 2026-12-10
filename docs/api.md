# Lean service API, for client implementers

This document specifies how a client calls the manicule-cloud Lean service:
the transport, authentication, the four tools, their results and errors,
and how a client should handle the service starting and stopping. It is
written for implementing the client in Manicule (Swift, Apple frameworks
only, no third-party packages), but applies to any client.

The service is a Model Context Protocol (MCP) server. A client that already
speaks MCP over Streamable HTTP can use it as is; this document also gives
everything needed to call it with plain HTTP requests.

Version: service 0.1.0 (`serverInfo.version`).

## 1. What the service does

Each user deploys their own copy into their own AWS account. It checks Lean 4
code against Mathlib, and runs the Maxima computer algebra system:

- `lean_check`: does this Lean code compile? Returns Lean's errors, warnings
  and the goals left at each `sorry`.
- `lean_verify`: does this proof prove exactly this statement, using no
  `sorry` and no axioms beyond Lean's standard three?
- `lean_search`: which Mathlib names contain these fragments? Returns each
  name with its statement, in milliseconds.
- `lean_status`: is the service ready? Also starts it.
- `maxima_evaluate`: run Maxima on a note's cells and return the last cell's
  result, with any plot.
- `maxima_docs` and `maxima_packages`: Maxima's documentation and packages.

It runs on a server that is stopped while idle. **The first request after a
pause takes 15 to 30 seconds** while the server starts; later requests take
well under a second. Clients should start the service early (section 7).

Checks run against fixed imports: `Mathlib.Tactic` and
`Mathlib.Analysis.SpecialFunctions.Integrals.Basic`, which cover algebra,
inequalities, real and natural number arithmetic, trigonometry, derivatives
and basic integrals. A request can ask for all of Mathlib instead
(`full_mathlib`), but the first such request after a start takes minutes.

## 2. Configuration the client needs

| Item | Example | Where it comes from |
|---|---|---|
| Endpoint URL | `https://abc123….lambda-url.eu-west-1.on.aws/` | The deployment's `EndpointUrl` output |
| AWS region | `eu-west-1` | The URL's host: `<id>.lambda-url.<region>.on.aws` |
| AWS credentials | access key id, secret access key, and a session token if temporary | See section 4 |

Store the credentials in the Keychain. The URL and region are not secret.

## 3. Transport

Every message is one HTTPS request:

- **Method:** `POST` to the endpoint URL (path `/`).
- **Headers:** `Content-Type: application/json` and
  `Accept: application/json, text/event-stream`, plus the SigV4 headers
  (section 4).
- **Body:** one JSON-RPC 2.0 message, UTF-8. Batches (JSON arrays) are
  rejected.
- **Response:** for a request (a message with an `id`), HTTP 200 with one
  JSON-RPC response as `application/json`. For a notification (no `id`),
  HTTP 202 with no body. The service never answers with an event stream.
- **Sessions:** none. The service doesn't issue `Mcp-Session-Id`, and each
  request stands alone, so requests may be sent in any order and retried
  freely. `initialize` is optional (section 5).
- **Timeouts:** a request can take up to about 2 minutes: up to 90 seconds
  waiting for the service to start, then up to 60 seconds for the check.
  **Set the client's request timeout to 130 seconds.** Callers that can't
  wait that long should call `lean_status` first and poll it (section 7).
- **Methods supported:** `initialize`, `notifications/initialized`, `ping`,
  `tools/list`, `tools/call`. Anything else gets JSON-RPC error -32601.

## 4. Authentication

The endpoint is a Lambda Function URL with IAM authentication. Every request
must be signed with AWS Signature Version 4 by credentials whose IAM policy
allows invoking it (the deployment's `InvokePolicyArn` output). AWS rejects
anything else with HTTP 403 before the service sees it.

### Credentials

- **Now (MVP):** an IAM user that holds only the deployment's invoke policy.
  Its long-lived access key is entered once in the app's settings and kept in
  the Keychain. This is an interim arrangement.
- **Planned:** a Cognito identity pool that exchanges the user's Sign in with
  Apple identity token for temporary credentials (access key id, secret key,
  session token, expiry) limited to invoking this endpoint. Build the client
  so the credential source is replaceable: signing must accept an optional
  session token, and credentials must be refreshed before they expire.

### Signing

Sign each request with SigV4 for **service `lambda`** and the endpoint's
region. With CryptoKit (`HMAC<SHA256>`, `SHA256`):

1. `x-amz-date`: the current UTC time as `YYYYMMDD'T'HHMMSS'Z'`. The date
   part (`YYYYMMDD`) is used in the scope.
2. Payload hash: lowercase hex SHA-256 of the exact body bytes.
3. Canonical request, lines joined with `\n`:
   ```
   POST
   /
   (empty line: no query string)
   content-type:application/json
   host:<host>
   x-amz-date:<x-amz-date>
   x-amz-security-token:<token>      (only with temporary credentials)
   (empty line)
   content-type;host;x-amz-date[;x-amz-security-token]
   <payload hash>
   ```
   Header names are lowercase and sorted; values are trimmed.
4. String to sign:
   ```
   AWS4-HMAC-SHA256
   <x-amz-date>
   <date>/<region>/lambda/aws4_request
   <hex SHA-256 of the canonical request>
   ```
5. Signing key: `kDate = HMAC("AWS4" + secret, date)`,
   `kRegion = HMAC(kDate, region)`, `kService = HMAC(kRegion, "lambda")`,
   `kSigning = HMAC(kService, "aws4_request")`. Signature: lowercase hex
   `HMAC(kSigning, stringToSign)`.
6. Headers to send: `x-amz-date`, `x-amz-security-token` (if any), and
   ```
   Authorization: AWS4-HMAC-SHA256 Credential=<access key id>/<date>/<region>/lambda/aws4_request, SignedHeaders=content-type;host;x-amz-date[;x-amz-security-token], Signature=<signature>
   ```

Sign the bytes that are sent: don't let anything re-encode the body after
signing. If the device clock is more than a few minutes off, AWS rejects the
signature; report that as a clock problem.

To check an implementation, curl can sign the same request:

```bash
curl -sS --aws-sigv4 "aws:amz:eu-west-1:lambda" --user "$AWS_ACCESS_KEY_ID:$AWS_SECRET_ACCESS_KEY" \
  -H "x-amz-security-token: $AWS_SESSION_TOKEN" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' "$ENDPOINT_URL"
```

(Leave out the `x-amz-security-token` header with long-lived keys.)

## 5. Protocol messages

### initialize (optional)

The service is stateless, so `initialize` is only needed by MCP libraries that
insist on it. Request:

```json
{"jsonrpc": "2.0", "id": 1, "method": "initialize",
 "params": {"protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "Manicule", "version": "1.0"}}}
```

Response: `protocolVersion` (the requested one if supported: `2025-11-25`,
`2025-06-18` or `2025-03-26`; otherwise `2025-11-25`), `capabilities`
(`{"tools": {"listChanged": false}}`), `serverInfo`
(`{"name": "manicule-cloud-lean", "version": "0.1.0"}`) and `instructions`.
Follow it with the notification `{"jsonrpc": "2.0", "method":
"notifications/initialized"}` (HTTP 202).

### tools/list

```json
{"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
```

Returns `result.tools`: the four tools of section 6, each with `name`,
`description` and `inputSchema` (JSON Schema). The descriptions are written
for language models and can be passed to them as tool descriptions.

### tools/call

```json
{"jsonrpc": "2.0", "id": 3, "method": "tools/call",
 "params": {"name": "lean_check", "arguments": {"code": "example : 2 + 2 = 4 := by norm_num"}}}
```

`result` is an MCP tool result:

```json
{"content": [{"type": "text", "text": "<the same object as structuredContent, as JSON>"}],
 "structuredContent": { ... },
 "isError": true}
```

- **`structuredContent`** carries the result object described in section 6.
  Clients should read this; `content[0].text` is the same object serialised,
  for clients and models that only read text.
- **`isError`** is present and `true` only when the *service* couldn't run the
  check (section 8). A check that ran is never `isError`, even when the Lean
  code has errors or the proof isn't verified.

## 6. Tools

### lean_status

Reports the service's state without running Lean. Unless `start` is `false`,
also starts a stopped service and returns at once, without waiting.

Arguments: `{"start": true}` (optional, default `true`).

Result (`structuredContent`):

| Field | Type | Meaning |
|---|---|---|
| `state` | string | `stopped`, `starting`, `stopping`, `installing`, `ready` or `failed` |
| `detail` | string, optional | For `failed`, the server's reason (for example "Importing failed: …"); otherwise a note such as "Started the instance" |
| `search` | string, only with `ready` | Whether `lean_search` can answer: `ready`, `building` (the index is being built, about 10 minutes after an install or upgrade) or `unavailable` (it wasn't built; the deployment's owner is alerted) |
| `maxima` | string | Maxima's own state, which doesn't wait for Lean: `off` (this deployment has no Maxima), `stopped`, `starting`, `stopping`, `installing` (about 10 minutes after the first deployment or a Maxima change), `ready` or `failed` |
| `semantic_search` | object, only with `ready` | `{"state": "off"}` when the deployment has no OpenAI key, so `query` is refused; `{"state": "loading"}` for the few seconds after a start while the server loads its vectors; otherwise `{"state": "on", "coverage": 0.34}`, the fraction of constants `query` can find so far (it rises while the service runs, until 1) |

- `starting`: the server is booting or loading Lean (15 to 30 seconds).
- `stopping`: it is shutting down after being idle; call again in a few
  seconds to start it.
- `installing`: Lean and Mathlib are being installed after the first
  deployment or a version change (about 15 minutes).
- `failed`: the service is broken. `detail` says why, in the server's
  words; show it to the user as a technical detail. The deployment's owner is
  alerted. The server retries a failed start once a minute.

### lean_search

Finds names in the default imports (Mathlib.Tactic and
Mathlib.Analysis.SpecialFunctions.Integrals.Basic), such as lemmas to use in
a proof. It reads a prebuilt index, takes milliseconds, and doesn't wait for
a check that is running. A client can tell a deployment has it from
`tools/list`.

Arguments:

```json
{"queries": [["int", "even", "pow"], ["dvd_of_dvd_pow"]], "limit": 25}
{"query": "Real.exp (x + y) = Real.exp x * Real.exp y", "queries": [["exp", "add"]], "limit": 10}
```

| Field | Type | Meaning |
|---|---|---|
| `queries` | array of 1 to 10 queries, optional if `query` is given | Each query is an array of 1 to 4 fragments, each 1 to 64 characters from `A-Z a-z 0-9 _ . '` |
| `query` | string, 1 to 500 characters, optional | Semantic search: what the lemma says. Only where `lean_status` reports `semantic_search` on; refused otherwise |
| `statements` | array of 1 to 10 strings, each 1 to 500 characters, optional | Several semantic searches in one call, in place of `query` (not with it): one OpenAI request, and one list in `matches_by_statement` per statement |
| `limit` | integer, optional | Results per query, and the length of `matches`; 1 to 100, default 25 |

A name matches a query when it contains every fragment, ignoring case, as a
plain substring (`_` and `.` are literal). Fragments of three or more
characters are fastest; a query of only one- or two-character fragments
takes about 0.1 seconds.

Result (`structuredContent`):

```json
{"results": [
  ["Int.even_pow : ∀ {m : ℤ} {n : ℕ}, Even (m ^ n) ↔ Even m ∧ n ≠ 0", "Int.even_pow' : …"],
  ["Prime.dvd_of_dvd_pow : …", "Nat.Prime.dvd_of_dvd_pow : ∀ {p m n : ℕ}, Nat.Prime p → p ∣ m ^ n → p ∣ m"]
]}
```

One list per query, in the order given: shortest names first, then
alphabetical, at most `limit` entries. Each entry is `name : statement`, the
statement on one line and cut at 400 characters (ending in `…` when cut). A
query with no matches gives an empty list. `results` is present only when
`queries` is given.

**Semantic search.** With `query`, the result adds `matches`, one list of at
most `limit` constants ranked by meaning and merged with the name matches of
`queries`:

```json
{"matches": [
  {"name": "Real.exp_add", "statement": "∀ (x y : ℝ), Real.exp (x + y) = Real.exp x * Real.exp y",
   "found_by": ["name", "semantic"], "score": 0.7412},
  {"name": "Real.exp_sum", "statement": "…", "found_by": ["semantic"], "score": 0.6533}
]}
```

| Field | Meaning |
|---|---|
| `name`, `statement` | As in `results`, the statement cut at 400 characters |
| `found_by` | `["name"]`, `["semantic"]` or both: which matchers found it |
| `score` | For semantic hits, the cosine similarity to the query, from -1 to 1 |

Write `query` as a Lean statement of what the lemma says, in Mathlib's
notation: `Real.exp (x + y) = Real.exp x * Real.exp y`, not "the exponential
of a sum". In a test of 20 questions with known answers, statements found the
answer in the top 10 for 16, plain English for 8. Send name fragments too
when you can guess them: some lemmas, such as `sq_nonneg`, are easier to find
by name, and a constant both matchers find ranks first.

**Several statements.** With `statements`, the result has
`matches_by_statement` in place of `matches`: one list per statement, in the
order given, each ranked as `matches` is and fused with the same name
matches of `queries`:

```json
{"statements": ["Irrational √2", "0 < Real.pi"], "queries": [["pi", "pos"]], "limit": 5}
```

```json
{"results": [["Real.pi_pos : 0 < Real.pi", "…"]],
 "matches_by_statement": [
   [{"name": "irrational_sqrt_two", "statement": "Irrational √2", "found_by": ["semantic"], "score": 0.82}, "…"],
   [{"name": "Real.pi_pos", "statement": "0 < Real.pi", "found_by": ["name", "semantic"], "score": 0.9}, "…"]
 ]}
```

Send a turn's searches as one call: each call that finds no idle instance
of the service's front pays a cold start, so separate calls sent at once
cost more than one call with them all.

Semantic search covers constants as the service embeds them; `lean_status`
reports the coverage. A result never leaves you to guess whether semantic
matches are complete:

- While coverage is below 1, the result has `semantic_coverage`, the
  fraction covered: a missing lemma may simply not be embedded yet.
- For a few seconds after the service starts, before it has loaded its
  vectors, `matches` (or each list of `matches_by_statement`) is empty and
  the result has a `semantic_error` sentence saying so, with the name
  matches as usual.
- If OpenAI can't embed the query, the result has the name matches and a
  `semantic_error` sentence; with `query` or `statements` alone, it is a
  service error.

**Privacy.** The deployment sends `query`, and once each Mathlib statement,
to OpenAI to be embedded, with its owner's key. A deployment with no key sends
nothing to OpenAI.

The index holds every public constant of the default imports (about 267,000),
skipping Lean's internal and auxiliary names. It doesn't cover the rest of
Mathlib: a name found only with `full_mathlib` won't appear.

### lean_check

Checks Lean code. Each check starts from a fresh environment containing only
the imports: nothing declared by an earlier check is visible.

Arguments:

| Field | Type | Required | Meaning |
|---|---|---|---|
| `code` | string | yes | Lean 4 code, at most 64 KB. No `import` or `module` lines. |
| `full_mathlib` | boolean | no | Check against all of Mathlib instead of the default imports |

Result:

| Field | Type | Meaning |
|---|---|---|
| `ok` | boolean | `true` if Lean reported no errors. Warnings (including `sorry`) don't make it `false`. |
| `messages` | array | Lean's messages, in order |
| `messages[].severity` | string | `error`, `warning` or `info` |
| `messages[].line` | integer or null | 1-based line in `code` |
| `messages[].column` | integer or null | 0-based column |
| `messages[].text` | string | The message, possibly several lines |
| `sorries` | array | One entry per `sorry`: `line`, `column`, `goal` (the goal Lean couldn't close, as text) |
| `elapsed_s` | number | Time taken on the server |
| `timed_out` | boolean, optional | Present and `true` if the check was stopped at 60 seconds |
| `truncated` | boolean, optional | Present and `true` if messages were cut to 64 KB |

Example, a false claim (`example : (2 : ℕ) + 2 = 5 := by` then `norm_num` on the next line):

```json
{"ok": false,
 "messages": [{"severity": "error", "line": 1, "column": 29, "text": "unsolved goals\n⊢ False"}],
 "sorries": [], "elapsed_s": 0.01}
```

Code containing `import` or `module` lines isn't run: the result has
`ok: false` and one error saying imports are fixed. Output from `#eval` and
`#check` appears as `info` messages.

### lean_verify

Checks that `proof` proves `statement`. The service builds

```lean
theorem manicule_target :
<statement> :=
<proof>
```

checks it, then lists the axioms the theorem depends on.

Arguments:

| Field | Type | Required | Meaning |
|---|---|---|---|
| `statement` | string | yes | A Lean proposition, such as `∀ n : ℕ, n + 0 = n`. At most 64 KB. |
| `proof` | string | yes | A term, or a tactic block starting with `by`. At most 64 KB. |
| `full_mathlib` | boolean | no | As for `lean_check` |

Result:

| Field | Type | Meaning |
|---|---|---|
| `verified` | boolean | `true` only if every condition below holds |
| `reason` | string | `verified`, or why not (table below) |
| `detail` | string | A sentence for people |
| `axioms` | array of strings, optional | The axioms the theorem depends on, when Lean got that far |
| `messages`, `sorries` | as for `lean_check` | Line numbers count from the `theorem` line above: the statement starts on line 2 |
| `elapsed_s` | number | Time taken |
| `truncated` | boolean, optional | As for `lean_check` |

| `reason` | Meaning |
|---|---|
| `verified` | The proof proves the statement, using only `propext`, `Classical.choice` and `Quot.sound` (any subset) |
| `errors` | Lean reported errors: the proof is wrong, proves something else, or the statement doesn't parse. See `messages`. |
| `incomplete` | The proof uses `sorry` (directly, or through a tactic that leaves one) |
| `axioms` | The proof depends on another axiom, such as `Lean.ofReduceBool` from `native_decide`. `detail` names it. |
| `forbidden` | The statement or proof contains a command keyword (`theorem`, `def`, `axiom`, `macro`, `@[`, a `#` command and others), or an import line. Nothing was run. `detail` names the keyword, which can also come from a comment. |
| `timeout` | The check was stopped at 60 seconds |
| `lean_failed` | Lean itself failed; retrying may work |

A `verified` result means Lean's kernel accepted the proof of the statement
*as written*. It doesn't mean the statement says what the user meant: show
the statement next to the result so the user can judge that.

### maxima_evaluate

Runs Maxima on a list of cells, in order, and returns the last cell's result.
Present only where `lean_status` doesn't report `maxima` as `off`.

**The note is the notebook.** Each call starts from a fresh Maxima that runs
only the call's cells, so send every cell the result depends on, typically
the note's earlier Maxima cells. The service keeps the sessions of recent
calls: a call whose cells begin with the same ids and code as an earlier
call's runs only the cells after them (`reused_cells` says how many it
skipped). Appending a cell to a note therefore costs only that cell. Changing
an earlier cell's code, or its id, replays from there.

Arguments:

```json
{"cells": [{"id": "a", "code": "f(x) := x^2$"},
           {"id": "b", "code": "integrate(f(x), x, 0, 1);"}]}
```

| Field | Type | Meaning |
|---|---|---|
| `cells` | array of 1 to 200 | Each `{"id", "code"}`: an id of 1 to 100 characters, unique in the list and stable while the note exists (use the cell's id in the note), and Maxima input. At most 64 KB of code in all |

Labels follow the list: `%oN` means the output of the Nth cell, and a bare
`%` the output of the nearest cell above that has one. End a cell with `$`
to run it without showing its value.

Result (`structuredContent`):

```json
{"id": "b", "ok": true, "text": "1/3", "latex": "{{1}\\over{3}}", "elapsed_s": 0.002, "reused_cells": 1}
```

| Field | Type | Meaning |
|---|---|---|
| `id` | string | The cell this result belongs to: the last one, or the first that failed |
| `ok` | boolean | `false` if that cell failed; later cells didn't run |
| `text` | string | The value in Maxima's one-line form, such as `1/3` |
| `latex` | string, optional | The value as LaTeX, for display |
| `output` | string, optional | What the cell printed, when that differs from its value |
| `error` | string, with `ok: false` | Maxima's error, such as `expt: undefined: 0 to a negative exponent.` |
| `plot` | object, optional | `{"svg": "<svg …>"}` from `plot2d`, or `{"plotly": {…}}` (a Plotly figure: `data` and `layout`) from ax-plots' `ax_draw2d` and friends |
| `plot_error` | string, optional | Why a plot was left out (over 2 MB) |
| `elapsed_s` | number | Maxima's own time for the cells it ran |
| `reused_cells` | integer | Leading cells a kept session had already run |

A cell is stopped after 60 seconds, with an error saying so; the next call
works normally. Calls that start the service wait for Maxima only, not for
Lean: a first call after a stop takes about 17 seconds, later ones about
0.3 seconds plus Maxima's own time, and a fresh list of 20 cells about 1.2
seconds.

Maxima runs isolated: no network, no credentials, capped memory. Functions
that reach outside it, such as `system`, `batch` and `writefile`, are
refused with a service error saying they are blocked.

### maxima_docs

Searches Maxima's function documentation without running Maxima.

Arguments: `{"query": "integrate"}` to search, or `{"function": "integrate"}`
for one function's documentation (one of the two).

Result: `{"results": [{"name", "signature", "description", …}, …]}` for a
query, or `{"function": "integrate", "documentation": {…}}`.

### maxima_packages

Lists the packages Maxima has here.

Arguments: `{"query": "distrib"}` (optional).

Result: `{"installed": ["ax-plots", "fullsimp", "polyfit"], "share_packages":
[{…}, …]}`. `installed` are this deployment's packages, already loaded in
every session; `share_packages` are Maxima's own, which a cell loads with
`load("name")$`.

## 7. Lifecycle and recommended client behaviour

The service is stopped after a period with no requests (30 minutes by
default) and started by the next request.

1. **Warm early.** Call `lean_status` (with no arguments) when the user
   starts an assistant session or opens a notebook where the assistant is
   enabled. It returns at once and the service is usually ready by the time a
   check is needed.
2. **Before a check, if responsiveness matters,** call `lean_status` with
   `{"start": false}`: if it isn't `ready`, tell the user Lean is starting
   (and roughly how long), rather than blocking silently.
3. **Calling a check while the service is starting works:** the request waits
   up to 90 seconds for it. If it still isn't ready, the result is a service
   error with `state` `timeout`: wait 5 seconds and retry.
4. **`installing`** happens only after a deployment or a version change.
   Tell the user Lean isn't available yet and try again in a few minutes.
5. **Don't keep the service awake needlessly:** every call, including
   `lean_status`, counts as activity and postpones the idle stop. Don't poll
   more often than every 5 seconds, or at all when nothing is waiting.
6. **One check at a time.** The service runs checks one after another;
   concurrent requests queue on the server. Don't send more than one at a
   time. `lean_search` is the exception: it answers alongside a running
   check.

## 8. Errors

| Layer | What happens | Client action |
|---|---|---|
| HTTP 403 | Missing or bad signature, expired credentials, clock skew, or credentials without the invoke policy | Refresh credentials and retry once; otherwise report a configuration problem |
| HTTP 400 | The body isn't JSON (JSON-RPC error -32700) or is a batch (-32600) | Client bug |
| HTTP 405 | Not a POST | Client bug |
| HTTP 5xx, network errors, timeouts | AWS or the network failed | Retry with backoff; if it persists, report the service unavailable |
| JSON-RPC error -32601 | Unknown method | Client bug |
| JSON-RPC error -32602 | Unknown tool, or `arguments` not an object | Client bug |
| Tool result with `isError: true` | The service couldn't run the check. `structuredContent` is `{"error": "<sentence>", "state": "<state>"}` (`state` may be missing) | See below |

Service errors by `state`:

| `state` | Meaning | Client action |
|---|---|---|
| `installing` | Lean is being installed | Try again in a few minutes |
| `timeout` | Not ready within 90 seconds | Retry after 5 seconds |
| `starting` | The server is still loading | Retry after 5 seconds |
| `indexing` | `lean_search` only: the index is being built after an install or upgrade (about 10 minutes) | Fall back to searching with `lean_check`, or try again later |
| `off` | Maxima tools only: this deployment has no Maxima | Don't offer Maxima |
| `failed` | The service is broken; `error` includes the server's reason | Show an error; don't retry in a loop |
| missing | The arguments were refused (for example `code` isn't a string or is over 64 KB, a search fragment has a space, or a Maxima cell calls a blocked function), or the service couldn't be reached | Show `error`; retry only for "couldn't reach" |

A `lean_search` with `query` on a deployment without semantic search is
refused with no `state` and an `error` saying semantic search isn't
configured: search with `queries` instead.

Lean errors in the user's code are *not* errors at this layer: they are a
normal `lean_check` result with `ok: false`, or a `lean_verify` result with
`verified: false`. Likewise a Maxima error in a cell is a normal
`maxima_evaluate` result with `ok: false`.

## 9. Using the tools from Manicule's assistant

Suggestions for the integration; the details are the app's to decide.

- **Who calls what.** The fast voice model shouldn't run long proof attempts.
  Give it `lean_check` for quick confirmations (does this identity hold, does
  this inequality follow by `nlinarith`), and leave iterative proving to the
  Think Harder model, which can call `lean_verify`, read the messages and try
  again. The app runs the tool loop and calls this service; keys and
  credentials stay on the device.
- **Tool declarations.** `tools/list` returns descriptions and JSON Schemas
  that work as function declarations for Gemini and OpenAI models. Gemini
  Live needs its own declarations (its schema types are upper case:
  `OBJECT`, `STRING`, `BOOLEAN`).
- **What the user sees.** Show "Checked in Lean" only for `lean_check` with
  `ok: true` and no `sorries`, or `lean_verify` with `verified: true`. For a
  verified result, show the Lean statement it verified. Never present a
  check of the model's own restatement as a check of the user's claim
  without showing the restatement.
- **Latency.** Speak or show a short "checking in Lean" while waiting, and
  "starting Lean, about 20 seconds" when `lean_status` says `starting`.
- **Not available.** Without a configured endpoint, or while the service is
  `installing` or `failed`, the assistant should say it couldn't check rather
  than claim a result.

## 10. Trying the service without the app

The manicule-cloud repository includes a signing stdio bridge and a scenario
script:

```bash
uv run manicule-mcp-bridge --url "$ENDPOINT_URL" --profile my-profile
```

```bash
uv run python scripts/e2e.py --url "$ENDPOINT_URL" --profile my-profile
```

The bridge reads JSON-RPC messages, one per line, from standard input and
writes the responses to standard output, which makes it easy to see exact
requests and responses.
