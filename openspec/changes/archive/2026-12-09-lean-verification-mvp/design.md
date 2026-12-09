## Context

See proposal.md for why. The spike (`spikes/lean-cold-start/README.md`)
settled the runtime: Lambda serves a multi-GB image's files lazily at about
1.5 MB/s to Lean's page faults, so a cold start takes 11 to 13 minutes; an EC2
instance boots in about 5 s and reads its gp3 disk at a steady 125 MB/s.
Importing Mathlib as a `module` with `public import` halves the memory and
time of a plain import. The `Mathlib.Tactic` + integrals subset needs 4.3 GB
of files, which zstd -19 compresses to 945 MB; unpacked into tmpfs at boot,
the first check completes 15 to 16 s after the start request on an
`m7g.large` at 125 MB/s, and 12 s on an `m7g.xlarge` at 250 MB/s.

Constraints: CDK v2 in Python with L2 constructs and project-prefixed stack
names (ADR 002); Python 3.12+, uv, flat layout, pytest, Click (ADR 001,
004); Lambda code in flat-layout directories (ADR 008). Nothing may accept
unauthenticated connections from the internet, and nothing may charge by the
hour while idle.

## Goals / Non-Goals

**Goals:**
- Turn the spike's fastest affordable configuration into a deployable,
  self-contained stack.
- Keep every component replaceable: the instance serves plain HTTP inside
  the VPC, so a different front door (Cognito, API Gateway) or a second
  service (Maxima) can be added without changing it.
- Make stopping reliable: two independent mechanisms, so a fault in one
  doesn't leave an instance running.

**Non-Goals:**
- Multi-tenant isolation between callers: one deployment serves one person.
- High availability: one instance in one Availability Zone.
- A trusted checker that replays proofs in a separate kernel (lean4checker):
  the textual guard plus `#print axioms` is the MVP's bar.

## Decisions

### Runtime: one EC2 instance, stopped when idle
The spike measured the alternatives. Lambda: minutes per cold start, or
SnapStart at about $4 per GB of memory per month. Fargate: pulls the whole
image and doesn't scale to zero by itself. EC2 stop/start: a predictable
12 to 16 s and only the disk while stopped. Graviton (arm64) because it is
cheaper per vCPU and Lean ships arm64 toolchains.

### Install on the instance at first boot, not from an image
The instance installs elan, the toolchain, Mathlib (`lake exe cache get`)
and the REPL itself, from public sources pinned to the configured version,
then trims compile-only files (as the spike's Dockerfile did) and builds the
archive. Alternatives: a container image in ECR (the deployer needs Docker
and must upload about 3 GB), or a pre-built AMI (needs a pipeline and
copying per region). Installing on the instance needs neither, costs about
20 to 30 minutes once, and is repeated only when the version changes. The
scripts and server reach the instance as a CDK asset in the bootstrap
bucket, read by the instance role.

### A separate data volume
Lean, Mathlib and the archive live on their own gp3 volume mounted at
`/opt/lean`, not the root volume. The volume's throughput and size can then
be changed in place: CloudFormation modifies an `AWS::EC2::Volume`, but
replaces an instance whose root block-device mapping changes. The installer
formats the volume only when it has no file system, so a replaced instance
reuses an existing installation.

### Boot-time unpack into tmpfs
As in the spike: the archive is split into one shard per vCPU, and an early
systemd unit (`DefaultDependencies=no`, after `local-fs.target`) creates
every directory and then unpacks the shards in parallel into a tmpfs. The
server waits for its completion marker and starts the REPL with `LEAN_PATH`
and `LEAN_SYSROOT` pointing into the tmpfs. All of Mathlib stays on the data
volume, for `full_mathlib` checks, which import from disk (about a minute
cold).

The archive holds the files of every module Lean reports importing
(`env.header.moduleNames`), plus every file it has mapped. The spike listed
only mapped files, from `/proc/<pid>/maps`, and that misses modules at random:
Lean maps each `.olean` at a fixed address and reads it into memory instead
when that address is taken. A reinstall during testing hit this, and the
import from memory came back empty. The installer now also unpacks the
archive into a scratch tmpfs and imports from it, with the `Real.sin` probe,
before marking the version installed.

### Front door: two Lambdas, no NAT, no endpoints
- **Front** (not in a VPC): a Function URL with `AWS_IAM` auth. It speaks
  MCP, calls the EC2 API to start the instance and read its state, and
  answers `lean_status` itself. Outside a VPC it reaches the EC2 API without
  a NAT gateway or interface endpoint, both of which charge by the hour.
- **Forwarder** (in the VPC): relays one HTTP request to the instance's
  private address on port 8080 and returns the reply. The front invokes it
  with the Lambda API.

The instance's security group admits port 8080 only from the forwarder's
security group. The instance has a public IPv4 address, only for its own
outbound traffic at first boot, with no inbound rule allowing the internet.
Alternatives: API Gateway (its HTTP APIs time out at 30 s, short of a cold
start plus a check); one Lambda in the VPC with an EC2 interface endpoint
(about $7 a month per Availability Zone); a NAT gateway (about $32 a month).

### MCP in the front, Lean on the instance
The front implements the protocol (stateless, JSON responses) and turns
`lean_check` and `lean_verify` into `POST /check` and `POST /verify` on the
instance. It waits for readiness by polling `GET /health` through the
forwarder, every second for up to 90 s, starting the instance first if it is
stopped, and waiting for a stopping instance to stop before starting it. The
front's timeout is 120 s, within a Function URL's 15-minute limit.

### Server on the instance
A Python standard-library HTTP server bound to the instance's private
address. One REPL for the default imports, started at boot once the unpack
finishes; one for all of Mathlib, started on first use. A lock serialises
checks. The server restarts a REPL after a timeout (60 s, by killing it),
after it exits, or after 200 checks, since the REPL keeps every command's
environment. Checks always use the import environment (`env` 0), so nothing
carries over.

### Verification
`lean_verify` builds `theorem manicule_target : <statement> := <proof>`,
checks it, then runs `#print axioms manicule_target` in the resulting
environment. Before running anything it rejects a statement or proof
containing a command keyword as a whole token: declaration keywords
(`theorem`, `lemma`, `def`, `abbrev`, `instance`, `example`, `axiom`,
`opaque`, `structure`, `class`, `inductive`, `mutual`), syntax extension
(`macro`, `macro_rules`, `syntax`, `elab`, `elab_rules`, `notation`, `infix`,
`infixl`, `infixr`, `prefix`, `postfix`, `declare_syntax_cat`), `attribute`,
`@[`, `initialize`, `builtin_initialize`, `unsafe`, `implemented_by`,
`extern`, `run_cmd`, `run_elab`, `run_meta`, `namespace`, `section`, `end`,
`universe`, `variable` and any `#` command. Every Lean command starts with
one of these or with a harmless keyword such as `open`, so the text can't
add a declaration or change the syntax `#print axioms` is parsed with; and
the theorem's type is the statement as written. The axioms reported must be
a subset of `propext`, `Classical.choice` and `Quot.sound`; `sorryAx` means
incomplete, and anything else (such as `Lean.ofReduceBool` from
`native_decide`) is reported by name. Alternative: compiling to an `.olean`
and checking it with a separate trusted program; stronger, and a later
change.

### Isolation
The REPL runs as the `lean` user, from a server running as the same user,
with an environment of only `PATH`, `HOME`, `LEAN_PATH` and `LEAN_SYSROOT`.
An iptables rule rejects new outbound connections from that user (replies
to the forwarder's inbound connections pass as established), which also
covers the instance metadata service; IMDSv2 with a hop limit of 1 is a
second barrier. The server's systemd unit caps memory with `MemoryMax`
(70% of the instance's memory), which covers the REPLs. The instance role
can read its asset, write its activity parameter and register with Session
Manager, and nothing else.

### Stopping reliably
Two independent mechanisms:
1. **The instance stops itself.** The server touches an activity file on
   every request; a systemd timer checks it every minute and powers off
   once it is older than the idle period. The instance's shutdown behaviour
   is "stop". The timer is armed only once installation has finished.
2. **A reaper.** A Lambda on an EventBridge schedule every 5 minutes reads
   the last-activity time from an SSM parameter and stops the instance if it
   is running and nothing has been active for the idle period plus 10
   minutes. The front writes the parameter on each request (at most once a
   minute), and the installer writes it every minute while it works, so a
   long first install isn't stopped. A stuck installer stops writing and is
   stopped within the same bound. The reaper doesn't depend on anything
   running on the instance.

The default idle period is 30 minutes, long enough that a working session
doesn't pay repeated cold starts. Both the schedule and the parameter are
free.

### Observability: detect, then troubleshoot separately
The front doesn't diagnose or repair anything. It reports what it saw, and
alarms turn that into notifications.

- **Metrics.** The front and the reaper write CloudWatch metrics as
  embedded metric format log lines (no extra API calls): `ServiceFailures`
  (tool calls that failed for a reason other than the Lean code),
  `ReaperStops`, and `RunningHours` (how long the instance has been running,
  from the reaper every 5 minutes). A metric filter on the instance's log
  group counts `ERROR` lines as `InstanceErrors`.
- **Alarms** on those, plus the front's and reaper's Lambda `Errors`, the
  reaper's `Invocations` (missing data counts as breaching, so a stopped
  schedule alerts), and the instance's `StatusCheckFailed` (missing data
  while stopped doesn't). All notify one SNS topic; the `alertEmail`
  setting subscribes an address. Seven alarms and four custom metrics cost
  about $2 a month.
- **Instance logs.** `boot.sh` installs and starts the CloudWatch agent,
  which ships `/var/log/manicule/*.log` to one log group, a stream per file
  and instance. The services append to those files, and `boot.sh` tees its
  own output, including the installer's, to `boot.log`. The agent runs as
  root, so the firewall rule for the `lean` user doesn't affect it.
- **Structured logs.** One JSON line per tool call (tool, outcome, state,
  durations, sizes) and per reaper run. Code, statements and proofs are
  never logged: they are the user's work.
- **Runbook** in the README.

Alternatives: a CloudWatch dashboard ($3 a month beyond the free three; the
alarms and logs cover the MVP); X-Ray tracing (two hops don't need it).

### Settings as CDK context, validated in Python
Instance type, throughput, data volume size, idle minutes, version, the
running-time alarm's limit (`maxRunningHours`, default 8) and an optional
`alertEmail` come
from CDK context with defaults in `cdk.json` (`-c instanceType=...`). The app
validates them before synthesising, so an invalid value changes nothing.
CloudFormation parameters would suit a one-click template, but L2 constructs
validate many values at synthesis, which tokens skip; a one-click template
can come later from `cdk synth`.

### Local signing bridge
A Click command in the project, `manicule-mcp-bridge --url URL [--profile
P]`, reads JSON-RPC messages from stdin, signs each POST with botocore's
SigV4 for the `lambda` service, and writes the reply to stdout.

## Risks / Trade-offs

- [The textual guard rejects a valid proof that mentions a keyword, for
  example in a comment] → The result names the keyword. Comments and
  strings rarely need these words.
- [The guard misses a command keyword Lean adds later] → The list lives in
  one place with tests, and the version is pinned; review it when the pin
  moves.
- [First boot depends on GitHub and Mathlib's cache being up] → The
  installer retries with backoff, writes its progress to the console log,
  and `lean_status` reports the failure.
- [Both stop mechanisms fail and the instance keeps running] → The reaper
  runs outside the instance and only needs the EC2 API; a CloudWatch alarm
  on its errors is a cheap follow-up.
- [The REPL and server share a user, so checked code could interfere with
  the server] → Single-tenant service; the network rule and clean
  environment protect the account. Separate users are a later change.
- [A version change reinstalls for 20 to 30 minutes] → `lean_status`
  reports installing; versions change rarely.

## Migration Plan

New stacks; nothing to migrate. Deploy with `cdk deploy`, wait for
`lean_status` to report ready, then run the end-to-end checks. Roll back
with `cdk destroy`. The spike's stacks are torn down separately once the
MVP passes its checks.
