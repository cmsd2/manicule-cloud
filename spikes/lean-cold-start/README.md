# Spike: Lean and Mathlib cold starts on AWS Lambda

## Question

Can Lean 4 with Mathlib run on Lambda, scaled to zero, and answer quickly
enough for Manicule's assistant? In particular:

1. Does the image (Lean toolchain, Mathlib's built files, the REPL) fit
   Lambda's 10 GB image limit, and how much memory does a REPL use once it
   has imported Mathlib?
2. How long does the first check take in a fresh execution environment
   (a cold start), at 4, 8 and 10 GB of memory, and how long do checks take
   after that?
3. With SnapStart, does a REPL started during init survive the snapshot and
   restore, and how fast is a restore?

## Method

- `lean/`: a Lake project pinning Mathlib and the
  [Lean REPL](https://github.com/leanprover-community/repl) to v4.36.0.
- `Dockerfile`: Lambda's Python 3.13 base image for arm64, with the toolchain
  from elan, Mathlib's pre-built files from `lake exe cache get`, and the REPL
  built.
- `app.py`: the handler. It runs the REPL as a child process with a clean
  environment (none of Lambda's credentials), imports Mathlib once, and
  checks the code in each event. Each response reports the time to import
  Mathlib, the time to check, and the REPL's resident and peak memory.
  `EAGER=1` imports Mathlib during init, for SnapStart.
- `repo.yaml`, `template.yaml`: CloudFormation for the ECR repository, three
  functions without SnapStart (4096, 8192 and 10240 MB) and one with SnapStart
  (8192 MB). The role allows logging and nothing else.
- `deploy.sh`: pushes the image and deploys. `teardown.sh` deletes both
  stacks, images included.
- `measure.py`: for each function without SnapStart, three rounds of one cold
  invocation, forced by changing an environment variable, followed by three
  warm checks. For the SnapStart function, it publishes a version, timing
  the snapshot, then invokes it once and then three times in parallel, so
  Lambda restores more than one environment.

Run it with:

```bash
docker build --platform linux/arm64 --provenance=false -t manicule-lean-spike:local .
./deploy.sh
AWS_PROFILE=my-profile uv run measure.py
./teardown.sh
```

## Results (9 December 2026, eu-west-1, arm64)

### Locally (Docker on an M-series Mac, Lambda-like limits)

| | Import Mathlib | REPL memory | Checks after |
|---|---|---|---|
| `import Mathlib` | 30 s | 6.0 GB | 8 to 145 ms |
| `module` + `public import Mathlib` | 5.8 s (warm file cache) to 16 s (cold) | 3.3 GB | 5 to 67 ms |
| `public import Mathlib.Tactic` (+ integrals) | 0.8 s (warm file cache) | 1.7 to 1.8 GB | |

A module with a public import loads only Mathlib's public data, so the
handler uses one. The `.olean.private` files must still be present: without
them the import returns an empty environment and no error, so the handler
checks that `Real.sin` exists after importing.

The image is 9.0 GB uncompressed plus the 0.5 GB base, close to Lambda's
10 GB limit. Mathlib's built files are 8 GB: `.olean.private` 5.0 GB,
`.olean` 2.2 GB, `.ir` 0.7 GB. Importing as a module maps all of them but
reads only about 14% of the private files (761 of 5,631 MB) and nearly all
of the public `.olean` files.

### Lambda

| Function | Cold start | Warm check |
|---|---|---|
| 8 GB, import on first invocation | 650 and 771 s | 45 to 112 ms |
| 10 GB, 16-thread prefetch of 8 GB then import | 325 to 332 s (prefetch 314 to 324 s, import 8 s) | 30 ms |

Lambda serves an image's files lazily. Lean reads Mathlib through mmap, one
page fault at a time, at about 1.5 MB/s (75 ms a fault). Parallel reads
help, but their speed depended on the data: 180 MB/s for files earlier
imports had read, 25 to 40 MB/s for a full prefetch, 7.8 MB/s for large
files never read before. A second environment got no faster. With the data
in memory, the import itself takes 8 s.

Conclusion: a cold start on Lambda takes minutes, and only a snapshot
(SnapStart, about $4 per GB of memory per month) or a kept-warm
environment avoids it.

### EC2 (`m7g.large`, gp3 30 GB at the free 125 MB/s, stopped and started)

Seconds from StartInstances; two cycles each:

| Variant | Running | Kernel booted | Server up | First check done | Import |
|---|---|---|---|---|---|
| Full Mathlib | 3.7 to 3.9 | 4.5 to 4.7 | 8.6 to 9.0 | 69.6 to 69.8 | 60.7 to 60.9 |
| Full, after a 16-thread prefetch | 4.1 to 4.4 | 4.6 to 5.5 | 8.5 to 10.0 | 86.9 to 88.5 | 78.3 to 78.4 |
| `Mathlib.Tactic` + integrals | 4.7 to 5.3 | 5.4 to 6.0 | 10.0 to 10.4 | 43.6 to 43.7 | 33.1 to 33.6 |
| Read all 8 GB of files | 4.1 to 5.0 | 4.9 to 6.2 | 9.5 to 10.9 | 81.4 to 82.4 | (116 to 117 MB/s) |

Warm checks took 13 to 230 ms. Booting is fast (running in about 4 s); the
disk's 125 MB/s bounds the rest, and the results repeat. The instance takes
no inbound connections: it measures itself at boot (`ec2/boot_measure.py`)
and writes to a private bucket.

### EC2 with a compressed archive of the subset's files

The `Mathlib.Tactic` + integrals subset needs 24,796 files, 4.3 GB. With
zstd -19 --long=27 they compress to 945 MB (4.6:1). At boot, before the
network, `ec2/unpack.sh` (`lean-unpack.service`) unpacks the shards in
parallel into a tmpfs, and the handler imports from there
(`root_prefix`). It creates every directory first: two tars extracting at
once raced over them.

Seconds from StartInstances, three cycles each:

| Setup | Kernel booted | Unpack starts | Unpack | Import from memory | First check done |
|---|---|---|---|---|---|
| `m7g.large`, gp3 125 MB/s, 2 shards | 4.3 to 5.4 | 6.0 to 7.3 | 7.4 to 7.6 | 1.4 to 1.6 | 15.1 to 16.4 |
| `m7g.xlarge`, gp3 250 MB/s, 4 shards | 4.4 to 4.8 | 6.3 to 6.6 | 3.7 to 3.8 | 1.5 to 1.6 | 11.6 to 12.0 |

At 125 MB/s the unpack is bound by the disk (950 MB at about 127 MB/s); at
250 MB/s by decompression, which four vCPUs halve. Warm checks after
either: 12 to 160 ms. The server answers about 9.5 s after the start
request, before the unpack finishes, so it isn't on the critical path.

Of the 12 seconds, about 4.5 are EC2 starting the instance and booting the
kernel, about 2 are systemd reaching the unpack, about 4 are the unpack and
1.5 the import. Reaching 5 seconds would mean starting the instance before
the first check is needed, such as when the user opens the assistant.

Not yet measured: the split variant (private files on S3 Files), starting
the unpack earlier in boot, and hibernation.
