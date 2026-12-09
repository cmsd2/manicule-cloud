## 1. Project setup

- [x] 1.1 Create the uv project (`pyproject.toml` with hatchling, Python 3.12+, `aws-cdk-lib`, `constructs`, `boto3`, `click`; dev group with `pytest` and `ruff`), `.python-version`, `cdk.json` with the default settings, and the flat package `manicule_cloud/`; verify `uv sync --group dev` succeeds and `uv run ruff check` passes
- [x] 1.2 Add `manicule_cloud/settings.py`: read instance type, throughput, data volume size, idle minutes and version from CDK context with the defaults in the deployment spec, and reject values outside the allowed ranges; verify with `tests/test_settings.py` (defaults, each bound, an invalid instance type, an invalid throughput)

## 2. Instance software

- [x] 2.1 Write `instance/install.sh`: format and mount the data volume at `/opt/lean` only when it has no file system; install packages, elan, the pinned toolchain, Mathlib (`lake exe cache get`) and the REPL; trim compile-only files; write the module search path and toolchain directory; skip all of this when the installed version marker matches; write the activity parameter every minute while working; retry downloads with backoff; verify by running it on a fresh instance (task 6.2)
- [x] 2.2 Port `closure.py` and `shard.py` from the spike into `instance/` and make `install.sh` build one shard per vCPU and the directory list; verify the shard count equals `nproc` and the archive's files match the closure list on the deployed instance (task 6.2)
- [x] 2.3 Write `instance/unpack.sh` and `lean-unpack.service` (early boot, directories first, a failure marker); verify with a local test that unpacks sample shards into a tmpfs and checks the marker files
- [x] 2.4 Write the server package `instance/lean_server/`: REPL process management (start, `env` 0, restart on exit, 60 s timeout, 200-check limit), `GET /health` reporting installing, unpacking or ready, `POST /check` and `POST /verify`, input and output size limits, and the activity file; verify with unit tests using a fake REPL process
- [x] 2.5 Implement verification in `lean_server/verify.py`: the keyword guard, building the theorem, parsing `#print axioms`, and the result's reasons; verify with unit tests for each rejection in the lean-checking spec and for the axiom parser
- [x] 2.6 Write the systemd units and scripts for the server (user `lean`, `MemoryMax` at 70% of memory), the firewall rule (reject new outbound connections from `lean`), and the idle timer (armed after installation, powers off after the idle period); verify on the deployed instance (tasks 6.3 and 6.5)

## 3. Lambdas

- [x] 3.1 Write the forwarder (`lambdas/forwarder/manicule_forwarder/handler.py`): relay one HTTP request to the instance's private address and return status and body, with errors as a 502-style result; verify with a unit test against a local HTTP server
- [x] 3.2 Write the front's MCP layer (`lambdas/front/manicule_front/mcp.py`): JSON-RPC dispatch for `initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`, tool schemas, and the error codes in the mcp-endpoint spec; verify with unit tests for each method and for an unknown method
- [x] 3.3 Write the front's instance control (`lambdas/front/manicule_front/instance.py`): read state, start a stopped instance, wait for a stopping one, poll health through the forwarder for up to 90 s, report installing, record activity at most once a minute; verify with unit tests using stubbed EC2, SSM and forwarder clients
- [x] 3.4 Wire the tools in the front handler (`lean_check`, `lean_verify`, `lean_status`) and the Function URL event format; verify with unit tests for a cold call, a warm call, installing, and `lean_status` with and without `start`
- [x] 3.5 Write the reaper (`lambdas/reaper/manicule_reaper/handler.py`): stop a running instance once activity is older than the idle period plus 10 minutes; verify with unit tests for running and idle, running and active, and already stopped

## 4. Infrastructure

- [x] 4.1 Write `manicule_cloud/lean_stack.py` (`ManiculeCloudLeanStack`): VPC with one public subnet and no NAT, security groups (forwarder to instance on 8080 only), data volume and attachment, instance (Amazon Linux 2023 arm64, IMDSv2 with hop limit 1, shutdown behaviour stop), instance role, the instance's files as a CDK asset and its user data, the activity parameter, the three Lambdas with their roles and log groups, the Function URL with `AWS_IAM`, the invoke policy, the reaper's schedule, and the outputs; verify `uv run cdk synth` succeeds
- [x] 4.2 Add CDK assertion tests (`tests/test_lean_stack.py`): no security group allows inbound from the internet, no NAT gateway or interface endpoint, the Function URL uses `AWS_IAM`, the data volume takes the configured throughput and size, the instance takes the configured type, and the reaper runs every 5 minutes; verify `uv run pytest` passes

## 5. Bridge and documentation

- [x] 5.1 Write the bridge command (`manicule_cloud/bridge.py`, script `manicule-mcp-bridge`): stdin to SigV4-signed POST to stdout, diagnostics on stderr, forbidden requests as JSON-RPC errors; verify with a unit test against a local HTTP server that checks the signature headers are present
- [x] 5.2 Write the README: what the service does, prerequisites, deploy and destroy commands, the settings, connecting Claude Code through the bridge, costs while idle and while running; verify every command in it was run during task 6

## 6. Deploy and verify end to end

- [x] 6.1 Run `ruff format --check`, `ruff check`, `shellcheck` and `pytest`, all clean
- [x] 6.2 Deploy with the defaults to the development account; verify `lean_status` reports installing, then ready, and record how long the first installation took
- [x] 6.3 Through the bridge, run the lean-checking spec's scenarios (`lean_check` true, false and with `sorry`; `lean_verify` correct, `sorry`, `native_decide`, a smuggled declaration, a different statement; an import line; independence of checks; a timeout) and the isolation scenarios (network, metadata service, environment); verify each result matches its scenario
- [x] 6.4 Stop the instance and measure three cold `lean_check` calls through the bridge; verify each completes within 30 s of the call
- [x] 6.5 Verify stopping: with the idle period set to 5 minutes, the instance stops itself; with the idle timer disabled through Session Manager, the reaper stops it within 15 minutes of the idle period ending; restore the settings afterwards
- [x] 6.6 Verify settings changes: redeploy with 250 MB/s and with another instance type, and check the volume and instance changed in place with the installation kept; then return to the defaults (2026-12-09: m7g.2xlarge and 250 MB/s applied in place in 73 s, the installation kept; back to m7g.xlarge at once, and to 125 MB/s at 22:30 UTC, after the 6-hour limit on volume changes)
- [x] 6.7 Verify an unsigned request to the Function URL gets HTTP 403, and list the deployment's security groups to confirm no inbound rule from the internet

## 7. Observability

- [x] 7.1 Add `alertEmail` (optional, an email address) and `maxRunningHours` (default 8, 1 to 24) to the settings; verify with settings tests
- [x] 7.2 Emit metrics and structured logs: the front writes one JSON line per tool call with `ServiceFailures` in embedded metric format and no Lean code; the reaper writes one line per run with `ReaperStops` and `RunningHours`; verify with unit tests that parse the log lines and check no code appears
- [x] 7.3 Ship the instance's logs: services append to `/var/log/manicule/*.log`, `boot.sh` tees its output there, and installs and configures the CloudWatch agent; verify on the deployed instance that each file has a stream in the log group
- [x] 7.4 Add `ManiculeCloudAlertingStack` (ADR 002): the SNS topic, the optional email subscription, the instance log group's `InstanceErrors` metric filter, and the seven alarms; verify with CDK assertion tests for each alarm and the topic
- [x] 7.5 Write the runbook section in the README; verify each command in it against the deployment
- [x] 7.6 Verify end to end: publish a test alarm state to check delivery to the topic, make the service report failed and check `ServiceFailures` alarms, and check the instance's logs and the front's lines for a request contain no Lean code

## 8. Clean up

- [x] 8.1 Tear down the spike's stacks with `spikes/lean-cold-start/teardown.sh`; verify none of `manicule-lean-spike*` remains in CloudFormation and its ECR repository and buckets are gone
- [x] 8.2 Record the deployment in the inventory (`~/Development/om-inventory`) with the inventory skill

## 9. Name search (requested by the Manicule app)

- [x] 9.1 Write `search_index.lean`, printing every public constant of the default imports with its type through the REPL's own header, and time it on the instance; verify it indexes the names in under 10 minutes and includes `Int.even_pow` and `irrational_sqrt_two` (267,110 names in 430 s)
- [x] 9.2 Compare an in-memory scan with an SQLite FTS5 trigram index on the full set; verify the index answers three-character fragments in milliseconds (chosen: FTS5, 1 to 2 ms against about 130 ms)
- [x] 9.3 Add `lean_server/search.py` (parsing, the index, searching) and `build_index.py` with `lean-index.service`, started at every boot and doing nothing when the index matches the installed version; verify with `test_search.py`
- [x] 9.4 Add `/search` to the server (no REPL lock, `indexing` and `failed` states) and the forwarder, and `lean_search` and the `search` field of `lean_status` to the front; verify with server, forwarder and front tests, including a search answered while the check lock is held
- [x] 9.5 Deploy, build the index on the instance, and run the `search-int-even-pow` and `search-irrational-sqrt-two` scenarios with the rest of `scripts/e2e.py`; verify all pass and record the deploy time (all 16 passed; index ready at 19:39 UTC on 2026-12-09)
- [x] 9.6 Document `lean_search` in `docs/api.md` and the README
