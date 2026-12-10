# manicule-cloud

A Lean 4 and Mathlib checking service, with the Maxima computer algebra
system, for [Manicule](https://github.com/Kombuchameister/Manicule)'s
assistant, or any MCP client, that you deploy into your own AWS account. It
scales to zero: while nobody uses it, only its disk costs money.

The service offers these MCP tools:

- `lean_check`: does this Lean code compile against Mathlib? Returns Lean's
  messages and the goals left at each `sorry`.
- `lean_verify`: does this proof prove this exact statement, with no `sorry`
  and no axioms beyond Lean's standard three?
- `lean_search`: which names in the default imports contain these
  fragments? Answers from an index in milliseconds, such as `Int.even_pow`
  for `int even pow`. With an OpenAI key (see below), it also finds lemmas
  by what they say.
- `lean_status`: is the service stopped, starting, installing or ready? Also
  starts it, so a client can warm it up when a session begins.
- `maxima_evaluate`: run Maxima on a note's cells and return the last cell's
  value, as text and LaTeX, with any plot. Appending a cell to a note costs
  only that cell.
- `maxima_docs` and `maxima_packages`: Maxima's function documentation and
  the packages it has.

Checks run against `Mathlib.Tactic` and
`Mathlib.Analysis.SpecialFunctions.Integrals.Basic`, or all of Mathlib on
request.

## How it works

One EC2 Graviton instance runs Lean. It stops itself after a period with no
requests, and a separate Lambda stops it if it doesn't. When a request
arrives for a stopped instance, the endpoint starts it. The instance unpacks
the default imports' files into memory early in boot, so the first check
completes about 15 to 30 seconds after the start; later checks take
milliseconds.

The endpoint is a Lambda Function URL that requires IAM (SigV4)
authentication. Nothing accepts connections from the internet: the instance
admits only a forwarding Lambda in its VPC. Lean runs as an unprivileged user
with no network access and no AWS credentials.

`spikes/lean-cold-start/` has the measurements behind this design, and
`openspec/` its specification.

## Deploying

You need an AWS account, credentials for it, [uv](https://docs.astral.sh/uv/),
Node.js and the [AWS CDK CLI](https://docs.aws.amazon.com/cdk/v2/guide/cli.html).
Bootstrap the account and region for CDK once (`cdk bootstrap`), then:

```bash
uv sync
```

```bash
AWS_PROFILE=my-profile AWS_REGION=eu-west-1 cdk deploy --all
```

This deploys two stacks: `ManiculeCloudLeanStack`, the service, and
`ManiculeCloudAlertingStack`, its alarms. The outputs give the endpoint's URL (`EndpointUrl`) and the ARN of a policy
that may call it (`InvokePolicyArn`). Attach the policy to the users or roles
that will call the service.

On first deployment the instance installs Lean, Mathlib and the Lean REPL
from their public sources, which takes about 15 minutes. `lean_status`
reports `installing` until it has finished. It then builds `lean_search`'s
index of names (about 8 minutes), during which `lean_search` answers with the
`indexing` state and checks work as usual.

### Settings

Pass settings with `-c name=value` (defaults are in `cdk.json`):

| Setting | Default | Allowed |
|---|---|---|
| `instanceType` | `m7g.xlarge` | Graviton types with at least 8 GiB, such as `m7g.large` or `c7g.2xlarge` |
| `volumeThroughput` | 125 (MB/s) | 125 to 1000 |
| `dataVolumeGb` | 30 | 30 to 200 |
| `idleMinutes` | 30 | 5 to 240 |
| `leanVersion` | `v4.36.0` | a Mathlib release tag |
| `maxRunningHours` | 8 | 1 to 24: alert when the instance has run this long |
| `alertEmail` | none | an address to subscribe to the alert topic |
| `maxima` | `on` | `off` leaves Maxima out entirely |
| `maximaPackages` | `ax-plots,fullsimp,polyfit` | packages from the [mxpm index](https://github.com/cmsd2/maxima-package-index), installed once and loaded in every session |
| `maximaVersion` | `5.50.0` | a Maxima release the installer has a checksum for |
| `openaiKeyParameter` | none | the name of a SecureString SSM parameter holding an OpenAI API key; turns on semantic search |

For example, a faster disk:

```bash
AWS_PROFILE=my-profile AWS_REGION=eu-west-1 cdk deploy --all -c volumeThroughput=250
```

The instance type and the disk's throughput and size change in place. A new
`leanVersion` takes effect when the instance next starts, and reinstalls.

### Maxima

After Lean's installation, the instance builds SBCL, Maxima and gnuplot from
source and downloads the mxpm and aximar-mcp release binaries, all at pinned
versions and checksums. It installs the whitelisted packages with mxpm, saves
a Maxima image with them loaded, and compiles the share packages' Lisp: about
8 minutes and 260 MB, once. `lean_status` reports `maxima: installing`
meanwhile, and Lean works as usual. A changed `maximaPackages` or
`maximaVersion` builds a new installation next to the old one, which keeps
serving until the new one passes its check.

Maxima runs as its own user, with no network, no credentials and a memory
cap, behind aximar-mcp on port 8081, which only the forwarder can reach.

### Semantic search

`lean_search` can also find lemmas by what they say, using OpenAI's
text-embedding-3-small. It's off unless you give the deployment an OpenAI
key. To turn it on, store the key as a SecureString parameter (this reads it
without echoing it or saving it in your shell history), then deploy with the
parameter's name:

```bash
read -rs OPENAI_KEY && aws ssm put-parameter --name /manicule/openai-api-key --type SecureString --value "$OPENAI_KEY" && unset OPENAI_KEY
```

```bash
cdk deploy --all -c openaiKeyParameter=/manicule/openai-api-key
```

**What it sends to OpenAI:** each semantic query a client makes, and, once
per Mathlib version, every constant's name and statement (about 19M tokens).
Nothing goes to OpenAI without the setting. Only the front Lambda and the
instance's embedding job can read the key; Lean can't.

**How it fills in:** while the instance runs, a background job embeds
constants through OpenAI's Batch API, collects the results the next time the
instance runs, and continues until every constant is covered; `lean_status`
reports the coverage. Constants clients search for, and those used by proofs
the service verifies, go first. The job never keeps the instance running.

**Cost:** about $0.40 at OpenAI's synchronous price ($0.02 per 1M tokens),
or about half through the Batch API, once per Mathlib version, plus fractions
of a cent per thousand queries. The vectors take about 300 MB of the data
volume. A Mathlib upgrade re-embeds only what changed.

To turn it off, deploy without the setting. The stored vectors stay on the
data volume for next time.

### Removing it

```bash
AWS_PROFILE=my-profile AWS_REGION=eu-west-1 cdk destroy --all
```

This deletes everything the stack created, including the instance's disk.

## Connecting a client

`manicule-mcp-bridge` is a stdio MCP server that signs each request with your
AWS credentials. For Claude Code:

```bash
claude mcp add lean -- uv run --directory /path/to/manicule-cloud manicule-mcp-bridge --url https://<id>.lambda-url.eu-west-1.on.aws/ --profile my-profile
```

The profile's credentials need the stack's invoke policy.

## Costs

- **Idle:** the instance's disks: about $2.40 a month for the 30 GB data
  volume and $1.30 for the 16 GB root volume in eu-west-1, plus $0.044 per
  MB/s a month for throughput above 125 MB/s. Monitoring (8 alarms and 4
  custom metrics) is about $2 a month. The Lambdas, logs, the installation
  files in S3 and the SSM parameters cost cents.
- **Running:** the instance's hourly price while it runs, such as about
  $0.18 an hour for an `m7g.xlarge` in eu-west-1, plus its public IPv4
  address at $0.005 an hour. It stops after `idleMinutes` with no requests.
- **Semantic search, if turned on:** about $0.40 once per Mathlib version,
  paid to OpenAI (see above). No standing charge.
- **Maxima:** no standing charge beyond its 255 MB on the data volume.

## Runbook

The service doesn't diagnose or repair itself. Alarms tell you something is
wrong; the logs and the instance's shell tell you what.

### Where to look

The Lean stack's outputs name everything below:

```bash
aws cloudformation describe-stacks --stack-name ManiculeCloudLeanStack --query 'Stacks[0].Outputs' --output table
```

- **The front** (`FrontLogGroup`): one JSON line per tool call, with `tool`,
  `outcome`, `state`, `duration_ms`, `wait_ms` (time spent starting the
  service) and `detail` for failures. No Lean code is logged.

  ```bash
  aws logs tail <FrontLogGroup> --since 1h --filter-pattern '"tool_call"'
  ```

- **The instance** (`InstanceLogGroup`): a stream per file and instance:
  `<instance>/boot` (each boot, including installation), `<instance>/server`
  (the Lean server), `<instance>/unpack`, `<instance>/idle`,
  `<instance>/index` (building `lean_search`'s index), `<instance>/embed`
  (semantic search's embedding job, one line per run with the coverage),
  `<instance>/maxima` (installing Maxima) and `<instance>/maxima-server`
  (aximar-mcp).
  Errors start with `ERROR`.

  ```bash
  aws logs tail <InstanceLogGroup> --since 1h --filter-pattern ERROR
  ```

- **The reaper** (`ReaperLogGroup`): one line per run, with the instance's
  state, `action` and how long it has been idle.

### The instance's shell

Session Manager reaches the instance without opening a port (install the
[Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html)
for the AWS CLI first):

```bash
aws ssm start-session --target <InstanceId>
```

Then, on the instance:

- `curl -s localhost:8080/health` reports the server's state;
- `sudo systemctl restart lean-server` restarts the server and its REPLs;
- `sudo journalctl -u manicule-boot -b` shows this boot's setup;
- `sudo rm /opt/lean/.installed-version && sudo reboot` forces a fresh
  installation (about 15 minutes);
- `sudo rm -r /opt/lean/search && sudo systemctl start lean-index` rebuilds
  `lean_search`'s index (about 8 minutes);
- `sudo systemctl start lean-embed` runs the embedding job now, and
  `sudo tail /var/log/manicule/embed.log` shows its progress;
- `sudo systemctl restart maxima-server` restarts aximar-mcp and its Maxima
  sessions;
- `sudo rm /opt/lean/maxima/current && sudo systemctl start maxima-install`
  reinstalls Maxima (about 10 minutes; Maxima is unavailable meanwhile).

To stop the instance at once:

```bash
aws ec2 stop-instances --instance-ids <InstanceId>
```

### Alarms

| Alarm | Means | Look first at |
|---|---|---|
| `ServiceFailures` | Tool calls failed because of the service: not ready within 90 s, unreachable, or failed | The front's lines (`outcome`, `state`, `detail`), then the instance's `server` and `boot` streams |
| `FrontErrors` | The endpoint's Lambda crashed | The front's log group |
| `InstanceErrors` | The instance logged an error: a failed installation, unpack or REPL start | `ERROR` lines in the instance's log group |
| `ReaperStops` | The reaper stopped an idle instance, so the instance's own idle stop didn't work | The instance's `idle` stream; `systemctl status lean-idle.timer` |
| `ReaperErrors`, `ReaperNotRunning` | The reaper failed or hasn't run for 15 minutes, so a forgotten instance may keep running | The reaper's log group and its EventBridge rule |
| `RunningTooLong` | The instance has run longer than `maxRunningHours` | The front's lines: is it in use? If not, stop it |
| `InstanceStatusCheck` | EC2 status checks failed | The instance's console output and `boot` stream |

## Development

```bash
uv sync --group dev
```

```bash
uv run pytest
```

```bash
uv run ruff check . && uv run ruff format --check . && shellcheck instance/*.sh
```

The instance's code (`instance/`) runs on Amazon Linux 2023's Python 3.9 and
uses only the standard library. The Lambdas (`lambdas/`) use Python 3.12
and boto3.

## Licence

MIT, like Manicule. See `LICENSE`.
