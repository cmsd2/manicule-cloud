# Spike: building Maxima on the Lean instance

Can the Lean instance (Amazon Linux 2023, m7g.xlarge, arm64) build Maxima
and its tools from public sources at first boot, the way it installs Lean,
with a whitelist of packages installed once at build time? And how fast is a
Maxima session afterwards?

Run on the deployed instance on 2026-12-09, under `/opt/maxima-spike` on the
data volume. `build.sh` runs as root, `measure.sh` runs the measurements as
an unprivileged user with the Lean user's no-network firewall rule.

## Answer

Yes. The build takes under 10 minutes of compute. A core image with the
packages loaded starts in 30 ms and uses 39 MB. The slow parts are in
aximar-mcp, not the infrastructure: a new session takes about 2 s to set up,
and every evaluation waits at least 252 ms. Both need fixing in aximar before
replaying a note's cells is practical.

## Build

| Step | Time | Notes |
|---|---|---|
| dnf packages | 12 s | gcc, make, zlib, zstd, blas, lapack, libffi, git |
| SBCL 2.6.11 | 4.7 min | No arm64 Linux binary since 1.4.2, so 1.4.2 bootstraps a build from source |
| Maxima 5.50.0 | 1.8 min | `--enable-sbcl --disable-build-docs` (no `makeinfo` on AL2023) |
| gnuplot 6.0.3 | 21 s | No X, Qt, Cairo or Lua; the SVG terminal is built in |
| mxpm 0.9.2 | seconds | The release binary runs |
| aximar-mcp | 80 s | Built from source: the release binary needs glibc 2.39, AL2023 has 2.34 (tools-v0.9.0's runs, and downloads in 1 s) |
| Quicklisp | 3 s | `mxpm setup quicklisp` |
| Packages | 68 s | numerics 56 s (Quicklisp: magicl and friends), the rest 0.4 to 5 s |
| Core image | 18 s | Loads every package, then `save-lisp-and-die` |
| **Total** | **9.6 min** | Plus downloads |

Installed sizes, without the 1.2 GB build tree:

| | Size |
|---|---|
| SBCL | 47 MB |
| Maxima | 109 MB |
| gnuplot | 5 MB |
| mxpm, aximar-mcp and friends | 44 MB |
| Quicklisp and its compiled systems | 48 MB |
| Packages (`MAXIMA_USERDIR`) | 34 MB |
| Core image | 104 MB |
| **Total** | **about 390 MB** |

Whitelist: maxima-core-docs, ax-plots, fullsimp, polyfit, numerics,
permutations, dataframes.

## Sessions

| | Time |
|---|---|
| Maxima start and `1+1`, stock core | 0.03 s |
| Same, custom core | 0.03 s |
| Load all the packages, stock core | 1.26 s |
| Same calls, custom core with them preloaded | 0.16 s |
| `plot2d` to SVG through gnuplot | 0.05 s (13 KB) |
| Memory, one idle session | 39 MB RSS |
| aximar-mcp `initialize` | 0.7 s |
| aximar-mcp first evaluation (new session) | 2.07 s |
| aximar-mcp later evaluations | 0.25 to 0.30 s each, whatever the expression |
| aximar-mcp `plot2d` result | 15 KB (SVG) |
| aximar-mcp `ax_draw2d` result | 20 KB (Plotly JSON) |
| aximar-mcp `search_functions` | under 10 ms |

### With aximar-mcp 0.9.0

Measured on 2026-12-10, on the instance, with the tools-v0.9.0 release binary
(aximar's task 6.1). The binary runs on AL2023's glibc 2.34 (task 5.3). The
service runs `--http --stateless --cell-cache-size 4` with
`AXIMAR_PRELOAD=none`, and the core holds ax-plots, fullsimp and polyfit.
Times are one POST to `127.0.0.1:8081/mcp`, three runs each.

| | Time |
|---|---|
| `evaluate_cells`, one cell `1+1;`, new session | 0.065 to 0.067 s |
| `evaluate_expression` `1+1`, first call | 0.065 s |
| Same, later calls | 0.001 s |
| `evaluate_cells`, 20 new cells, new session | 0.069 to 0.072 s |
| Same 20 plus one (`reused_cells` 20) | 0.001 to 0.002 s |

A new session's first result takes 0.07 s, against 2.07 s for 0.8.0. Twenty
cells cost 5 ms more than one, so replay has no fixed wait per cell (0.8.0
waited 0.25 s per evaluation). Through the front Lambda, a new session's
first result takes 0.37 s, most of it the two Lambda hops.

Isolation, as the unprivileged user: `system("curl …")` fails to resolve,
and a raw SBCL socket gets connection refused. The Lean user's firewall rule
covers Maxima unchanged.

## Findings

1. **SBCL has to be built.** The newest arm64 Linux binary SBCL publishes is
   1.4.2 (2017). It bootstraps 2.6.11 in 4.7 minutes. Pass
   `--disable-debugger` to the bootstrap, not `--non-interactive`: the
   latter makes SBCL quit before reading the build script from stdin.
2. **Maxima 5.50's launcher ignores `MAXIMA_IMAGESDIR`.** It overwrites
   it. A copy of the launcher with the core's path substituted works. The
   custom core prints "Maxima restarted." at startup, which aximar tolerates.
3. **Preloading in the core is worth it.** Loading the seven packages costs
   1.2 s per session otherwise, and some of it compiles Lisp at load time
   (fftpack5 under numerics), which would need a writable cache.
4. **aximar-mcp's release binary can't run on AL2023.** Building it takes 80 s
   and a Rust toolchain. Better: build aximar's Linux releases against an
   older glibc (for example on an older runner, or with cargo-zigbuild) or as
   musl binaries.
5. **aximar's per-evaluation floor is 252 ms.** After the sentinel,
   `process.rs:891` waits up to 200 ms for one more stdout line, which often
   never comes, and draining stderr adds the rest. Replaying a 20-cell note
   would cost 5 s on waiting alone. Fix in aximar first: avoid the wait, or
   evaluate a batch of cells in one round trip.
6. **aximar's session setup takes about 1.8 s** even with ax-plots in the
   core: it evaluates its bundled `ax_plotting.mac` (3,137 lines, about 175
   top-level evaluations, judging by the first output label, `%o178`) for
   each session, over the ax-plots the core already holds. Loading it costs
   0.53 s on the instance (1.2 s on an M-series Mac with Homebrew's Maxima);
   the Lisp helpers alongside cost nothing measurable. The rest is the
   252 ms floor, paid by each of the setup's three evaluations and by the
   first cell. Fixes: aximar skips its bundled copy when the session already
   has a compatible ax-plots (ax-plots would need to define a version
   variable for aximar to check), and the floor goes.
7. **Packages need the network only at build time.** mxpm installs as root
   with the network open; at runtime the core holds everything, so the
   no-network user needs no Quicklisp cache. `MAXIMA_USERDIR` must keep the
   same path at runtime, since packages find their files through it.

## Implications for the design

- Install Maxima at first boot alongside Lean: about 10 minutes more, which
  could overlap Lean's download and archive steps.
- Whitelist in `cdk.json`, installed at build time, saved into the core.
- Before the replay model works well, aximar needs: a release binary that
  runs on AL2023, no fixed wait per evaluation, a way to evaluate a list of
  cells in one call, and a `--preload` switch naming the packages each new
  session loads (default `ax-plots`, which keeps today's behaviour). The
  instance runs `--preload none`, since its core already holds the
  whitelist.
- Resource cost is small: about 390 MB of disk and 40 MB per session.
