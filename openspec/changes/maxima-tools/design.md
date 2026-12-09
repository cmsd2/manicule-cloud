## Context

See proposal.md for why. What exists:

- **The instance** (lean-verification-mvp) runs the Lean server as the `lean` user on port 8080, reachable only from the forwarder Lambda's security group. Its firewall rejects every new outbound connection from `lean`, the loopback interface and the metadata service included. `boot.sh` fetches the deployment's code at each boot, installs Lean on the data volume (`/opt/lean`) when the version changes, and starts the services. The `embed` user (semantic-search) is the only other non-root user with a service.
- **The front** speaks stateless MCP and reaches the instance through the forwarder, which today only relays `/health`, `/check`, `/verify` and `/search` on port 8080.
- **`spikes/maxima-build`** built SBCL 2.6.11 (bootstrapped from 1.4.2), Maxima 5.50.0, gnuplot 6.0.3, mxpm and aximar-mcp on the instance, installed seven packages, and saved a core image. Findings:
  - Maxima 5.50's launcher ignores `MAXIMA_IMAGESDIR`, so a copy of the launcher with the core's path substituted is needed.
  - Packages must be loaded into the core, because loading them compiles Lisp, which needs a writable cache.
  - aximar-mcp's release binary needed glibc 2.39.
- **aximar** (`aximar-mcp-server-hosting`, cmsd2/aximar#147):
  - Group 1, no fixed wait, shipped in tools-v0.8.0.
  - This change needs group 3 (`evaluate_cells` and its session cache) and group 4 (`--stateless`).
  - It prefers group 5 (glibc 2.34 binaries) and group 2 (`--preload none`).

## Goals / Non-Goals

**Goals:**
- A Maxima call on a running instance costs Maxima's own time plus about 100 ms of Lambda hops.
- A cold start answers Maxima calls without waiting for Lean's import.
- Maxima gets no more reach than Lean: no network, no credentials, capped memory.

**Non-Goals:**
- Running Maxima without the instance (in Lambda, say): the spike's numbers already favour the instance.
- Sharing sessions between users or devices: there is one user per deployment.

## Decisions

### aximar-mcp as a second server, not behind the Lean server

aximar-mcp already does the hard parts:
- parsing Maxima's output into text, LaTeX, plots and structured errors;
- rewriting labels per cell;
- documentation search;
- with group 3, the warm-session cache.

It runs as its own service, `maxima-server.service`: `aximar-mcp --http --stateless --host 0.0.0.0 --port 8081 --no-auth --preload none`, as the `maxima` user. The forwarder sends it the front's JSON-RPC requests on `/mcp`. The security group admits port 8081 from the forwarder's group only, as for 8080.

`--no-auth` is safe here for the same reason the Lean server needs no token: only the forwarder can reach the port. The `lean` and `maxima` users can't open connections to it, since the firewall rejects their new connections on every interface, including loopback.

*Alternative:* the Lean server proxies Maxima calls. Rejected: the Lean server runs as `lean`, which can't open connections, and a proxy would add a hop and a failure mode for nothing.

### The front keeps its own tool names and shapes

The front offers `maxima_evaluate`, `maxima_docs` and `maxima_packages`, and translates them to aximar-mcp's tools:

| Front tool | aximar-mcp tool | Notes |
|---|---|---|
| `maxima_evaluate` | `evaluate_cells` | The result is reshaped into `id`, `text`, `latex`, `plot` (`{"svg": …}` or `{"plotly": …}`), `error`, `elapsed_s` |
| `maxima_docs` | `search_functions` / `get_function_docs` | |
| `maxima_packages` | `search_packages` / `list_packages` | Merged with the whitelist from the config, marking installed and loaded packages |

aximar-mcp's other tools (sessions, variables, logs) stay unreachable. The forwarder relays only `tools/call` for these five tool names, plus `ping`.

*Alternative:* pass aximar-mcp's tools through unchanged. Rejected: their names and shapes follow aximar's desktop needs, and some (`create_session(path)`, `kill_variable`) make no sense for a stateless client.

### Installing: a separate script, after Lean

`install-maxima.sh` runs from `boot.sh` after Lean's installation, as a oneshot unit (`maxima-install.service`), so a long Maxima build never delays Lean. Each installation lives in its own directory, `/opt/lean/maxima/<version>-<hash of the whitelist>`, because SBCL and Maxima bake their prefix into what they install. The script does nothing when `current` already links to the configured one and it is marked installed. Otherwise it builds that directory, runs the check, and only then points `current` at it, so a failed build leaves the previous installation in use. Steps whose product already exists are skipped, so a retry after a failure doesn't rebuild SBCL. The Rust toolchain for aximar-mcp is kept between installations.

| Step | From | Measured |
|---|---|---|
| SBCL | 1.4.2 arm64 binary from SourceForge, bootstraps a pinned source release | 4.7 min |
| Maxima | pinned source tarball, `--enable-sbcl --disable-build-docs` | 1.8 min |
| gnuplot | pinned source tarball, no X, Qt, Cairo or Lua | 21 s |
| mxpm and aximar-mcp | pinned GitHub releases; aximar-mcp from source until a glibc 2.34 release exists | seconds (80 s from source) |
| Packages | Quicklisp, then `mxpm install` for each whitelisted package | about 1 min |
| Core image | load the packages, `save-lisp-and-die` | 18 s |

Downloads check SHA-256 sums pinned in the script. Everything comes from the same public sources as the spike.

The launcher copy (`bin/maxima-core`) substitutes the core's path, which the spike found necessary for 5.50.

### Readiness without Lean

The Lean server's `/health` gains `maxima`, read from files: the configured state, `.installed`, `.installing`, `.failed`. Its HTTP server answers within a second or two of boot, long before the REPL is ready. The front's `ensure_maxima_ready` mirrors `ensure_ready`:
1. start the instance if needed;
2. wait for `/health` to answer;
3. if `maxima` is `installed`, send a JSON-RPC `ping` to aximar-mcp through the forwarder;
4. answer once it replies.

Maxima calls never wait for Lean's `ready`.

### Isolation

- The `maxima` user gets the Lean user's firewall rule.
- `maxima-server.service` gets the Lean server's hardening: `ProtectSystem=strict`, `PrivateTmp` and `NoNewPrivileges`, plus `MemoryMax=30%`.
- Its environment holds only `PATH` (Maxima, gnuplot), `HOME=/tmp`, `MAXIMA_USERDIR` and `AXIMAR_MAXIMA_PATH`.
- Each Maxima session is a child process in the same cgroup, so the cap covers them all. aximar's per-session temp directories keep plots apart (`maxplot.svg` collides otherwise).

### Limits

- **Per cell:** 60 s, aximar's `AXIMAR_EVAL_TIMEOUT`.
- **Per call:** the forwarder's 90 s timeout.
- **Payload:** code up to 64 KB per call, results up to 2 MB per plot, well inside Lambda's 6 MB response limit.
- **Concurrency:** none needed. The single user runs one call at a time; aximar takes concurrent calls into separate sessions anyway.

### Settings

`maxima` (on/off), `maximaPackages` and `maximaVersion` go into the config parameter, read at boot. `maxima=off` removes the security group rule and the forwarder's path, and hides the tools from `tools/list`.

## Risks / Trade-offs

- [aximar groups 3 and 4 aren't released yet] → Task groups 1 and 2 don't need them. Group 3 of this change starts once aximar releases them, and the tasks say so.
- [Building SBCL depends on a 2017 binary still being downloadable] → The script pins its SHA-256. If it disappears, an alternative is to keep a copy of the built SBCL in the deployment's asset bucket. That's not done now: it would mean the template ships binaries.
- [A package's Quicklisp dependencies change upstream] → mxpm pins packages to commits. Quicklisp dists are versioned, so the script pins the dist.
- [Maxima's Lisp escapes give arbitrary code execution as `maxima`] → By design: the isolation covers it, as for Lean's `#eval`. The e2e scenarios run the network and credential checks through `:lisp` and `system()`.
- [The install adds about 10 minutes and 400 MB] → It runs after Lean's, in the background; `maxima=off` skips it.

## Migration Plan

Deploying this change with defaults installs Maxima at the next boot, after Lean is ready, with no downtime for Lean. Deploying with `maxima=off` changes nothing on the instance.

## Open Questions

- The default whitelist: `ax-plots,fullsimp,polyfit` is small and quick to install. `numerics` (NumPy-like, with BLAS through Quicklisp) adds about a minute and is worth considering once a client needs numerics. This doesn't change the design.
