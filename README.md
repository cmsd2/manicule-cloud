# manicule-cloud

A Lean 4 and Mathlib checking service for
[Manicule](https://github.com/Kombuchameister/Manicule)'s assistant, or any
MCP client, that you deploy into your own AWS account. It scales to zero:
while nobody uses it, only its disk costs money.

The service offers three MCP tools:

- `lean_check`: does this Lean code compile against Mathlib? Returns Lean's
  messages and the goals left at each `sorry`.
- `lean_verify`: does this proof prove this exact statement, with no `sorry`
  and no axioms beyond Lean's standard three?
- `lean_status`: is the service stopped, starting, installing or ready? Also
  starts it, so a client can warm it up when a session begins.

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
AWS_PROFILE=my-profile AWS_REGION=eu-west-1 cdk deploy
```

The outputs give the endpoint's URL (`EndpointUrl`) and the ARN of a policy
that may call it (`InvokePolicyArn`). Attach the policy to the users or roles
that will call the service.

On first deployment the instance installs Lean, Mathlib and the Lean REPL
from their public sources, which takes 20 to 40 minutes. `lean_status`
reports `installing` until it has finished.

### Settings

Pass settings with `-c name=value` (defaults are in `cdk.json`):

| Setting | Default | Allowed |
|---|---|---|
| `instanceType` | `m7g.xlarge` | Graviton types with at least 8 GiB, such as `m7g.large` or `c7g.2xlarge` |
| `volumeThroughput` | 125 (MB/s) | 125 to 1000 |
| `dataVolumeGb` | 30 | 30 to 200 |
| `idleMinutes` | 30 | 5 to 240 |
| `leanVersion` | `v4.36.0` | a Mathlib release tag |

For example, a faster disk:

```bash
AWS_PROFILE=my-profile AWS_REGION=eu-west-1 cdk deploy -c volumeThroughput=250
```

The instance type and the disk's throughput and size change in place. A new
`leanVersion` takes effect when the instance next starts, and reinstalls.

### Removing it

```bash
AWS_PROFILE=my-profile AWS_REGION=eu-west-1 cdk destroy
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
  MB/s a month for throughput above 125 MB/s. The Lambdas, logs, the
  installation files in S3 and the SSM parameters cost cents.
- **Running:** the instance's hourly price while it runs, such as about
  $0.18 an hour for an `m7g.xlarge` in eu-west-1, plus its public IPv4
  address at $0.005 an hour. It stops after `idleMinutes` with no requests.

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
