## Why

Manicule's assistant can check proofs in Lean, but much of the mathematics in notes is computation: simplifying, integrating, solving, plotting, checking that a step's algebra holds. Asking the model to do that itself is where it goes wrong, and running a CAS on the iPad isn't an option. Maxima, through aximar-mcp, is the computer algebra system of this workspace. The instance that serves Lean can serve it too, at no extra standing cost.

The groundwork is done:
- The spike `spikes/maxima-build` built SBCL, Maxima, gnuplot and the tools on the instance in under 10 minutes. A core image with the whitelisted packages loaded starts in 30 ms and uses 39 MB per session, and the Lean user's no-network rule covers Maxima unchanged.
- aximar's `aximar-mcp-server-hosting` change (cmsd2/aximar#147) adds what a stateless server front needs. The first of its groups, removing the 252 ms wait on every evaluation, shipped in tools-v0.8.0.
- An exploration settled the state model: Maxima state lives in the note, and each call replays the cells it depends on (decided 2026-12-09).

## What Changes

- **Maxima on the instance.** At first boot, and when its version changes, the instance builds Maxima from public sources: SBCL bootstrapped from its last arm64 binary, then Maxima and gnuplot. It also downloads aximar-mcp and mxpm releases, installs a whitelist of packages with mxpm, and saves a Maxima core image with them loaded. A check that the core starts and loads them gates the installation. Lean's installation is unaffected, and checks work while Maxima installs.
- **A second server on the instance.** aximar-mcp runs as a new `maxima` user with no network (the Lean user's firewall rule), a memory cap and no credentials. It serves stateless HTTP on port 8081, reachable only from the forwarder, using the core image and no per-session preloads.
- **Three MCP tools at the front:**
  - `maxima_evaluate`: runs a list of cells (`id`, `code`) and returns the last cell's result: text, LaTeX, and an SVG or Plotly plot when it draws one. Earlier cells rebuild the state; a warm-session cache makes appending a cell cheap.
  - `maxima_docs`: searches Maxima's function documentation, or returns one function's.
  - `maxima_packages`: lists the deployment's whitelisted packages and Maxima's share packages, with what each provides.
- **`lean_status`** gains a `maxima` field: `installing`, `ready`, `failed` or `off`.
- **Settings:**
  - `maxima`: on (the default) or off;
  - `maximaPackages`: the whitelist, default `ax-plots,fullsimp,polyfit`;
  - `maximaVersion`: default `5.50.0`.
- **Runbook, docs and e2e scenarios** for the above, including isolation checks run through Maxima's `system()` and Lisp escapes.

## Capabilities

### New Capabilities

- `maxima-host`: installing Maxima and the whitelist at boot, the core image, the server's isolation and limits, readiness, and the settings.
- `maxima-tools`: the three tools, their arguments and results, replay semantics, plots and errors.

### Modified Capabilities

None. `lean_status`'s new field and the settings are specified in the new capabilities; the Lean requirements live in the unarchived lean-verification-mvp change and don't change.

## Impact

- **Instance:**
  - about 400 MB more on the data volume;
  - about 10 minutes more at first install, running after Lean's;
  - 40 MB per active Maxima session, within a memory cap of its own;
  - a new systemd unit, user and port.
- **Forwarder:** a new path to port 8081, and the security group rule for it.
- **Front:** the three tools, and translating them to aximar-mcp's MCP calls.
- **Dependencies on aximar:**
  - Required: `evaluate_cells` (group 3) and stateless HTTP (group 4).
  - Preferred: glibc 2.34 release binaries (group 5), without which the instance builds aximar-mcp from source with a Rust toolchain.
  - Optional: `--preload none` (group 2), without which each new session spends 0.5 s reloading ax-plots.
- **Costs:** no standing change. Disk stays within the existing data volume.

## Non-goals

- Notebook tools, saving or opening files, and templates: the note is the notebook.
- Installing packages at runtime, or any network access from Maxima.
- Other Lisps or backends, such as GCL or aximar's Docker backend.
- Interactive plots driven from the device (sliders, replotting): results carry the plot as data, and the app draws it.
- Combined Lean and Maxima tools; the assistant can call both.
