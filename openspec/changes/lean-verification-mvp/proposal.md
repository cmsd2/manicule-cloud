## Why

Manicule's assistant can't check its own mathematics: a voice model on an
iPad gets algebra and proofs wrong, and there is nowhere for it to send a
claim to be checked. Lean 4 with Mathlib can check proofs, but needs gigabytes
of files and seconds of CPU per start, far more than an iPad can offer. The
spike in `spikes/lean-cold-start` showed that one EC2 instance, stopped when
idle and started on demand, answers its first check about 12 to 16 seconds
after a cold start and later checks in milliseconds, with no standing cost
beyond its disk. This change turns that result into a service anyone can
deploy into their own AWS account.

## What Changes

- A new CDK app (Python) that deploys a Lean checking service into one AWS
  account and region, scaled to zero, with stack parameters for the instance
  type (default `m7g.xlarge`), the gp3 volume's throughput (default 125 MB/s,
  the free baseline), the volume's size and the idle time before the instance
  stops itself.
- An MCP endpoint (Streamable HTTP, stateless, JSON responses) behind a Lambda
  Function URL that requires IAM (SigV4) authentication. It starts the
  instance when a tool call arrives and it is stopped.
- Two MCP tools: `lean_check` (does this Lean code compile against Mathlib,
  and what are its errors and remaining goals) and `lean_verify` (does this
  proof prove this exact statement, with no `sorry` and no axioms beyond
  Lean's standard three).
- An EC2 instance that installs Lean, Mathlib and the Lean REPL on its own
  disk at first boot (no Docker, no image registry), builds a compressed
  archive of the files the default imports need, and at every later boot
  unpacks it into memory before Lean starts. It stops itself after the idle
  period.
- No inbound access from the internet: the instance accepts connections only
  from a forwarding Lambda in its VPC. Lean runs as an unprivileged user with
  no network access, no AWS credentials and resource limits.
- Alarms that detect a broken service, a failed stop or a long-running
  instance and notify a topic (optionally by email), and logs from the
  instance and the Lambdas in CloudWatch, with a runbook for troubleshooting.
  The endpoint doesn't try to diagnose or repair anything itself.
- A local stdio-to-HTTP bridge that signs requests with the caller's AWS
  credentials, so MCP clients such as Claude Code can use the endpoint.

Non-goals: Maxima (a later change on the same instance); Cognito with Sign
in with Apple (comes with the Manicule integration); changes to the Manicule
app; a fast path for all of Mathlib (it stays available, but a cold import
from disk takes about a minute); more than one caller at a time.

## Capabilities

### New Capabilities

- `mcp-endpoint`: the MCP server clients reach: transport, IAM
  authentication, starting a stopped instance, errors while it starts, and
  the local signing bridge.
- `lean-checking`: what `lean_check` and `lean_verify` accept and return,
  which imports a check runs against, and when a proof counts as verified.
- `lean-host`: the instance: first-boot installation, the boot-time unpack,
  cold and warm behaviour, stopping when idle, and how Lean is isolated.
- `deployment`: deploying into one's own account: the stacks, their
  parameters and defaults, what is reachable from where, and what costs money
  while idle.
- `observability`: detecting that something is wrong (alarms and where they
  go) and the logs and runbook for troubleshooting it separately.

### Modified Capabilities

(none)

## Impact

- New code in this repository: the CDK app (`app.py`, `manicule_cloud/`), the
  two Lambdas, the instance's scripts and server, the bridge, and tests. The
  spike stays as it is.
- New AWS resources per deployment: one VPC with a public subnet and no NAT,
  one EC2 instance and its gp3 volume, two Lambda functions, an S3 bucket for
  the instance's files (CDK assets), log groups and IAM roles.
- Standing cost while idle: the instance's volume (about $2.40 a month at
  30 GB) plus any throughput above 125 MB/s. Running cost: the instance's
  hourly price while it is up, for example about $0.18 an hour for an
  `m7g.xlarge` in eu-west-1.
- External dependencies at first boot: elan and the Lean toolchain from
  GitHub, Mathlib and its build cache from GitHub and Mathlib's cache server.
- The spike's stacks are torn down separately once the MVP is deployed.
