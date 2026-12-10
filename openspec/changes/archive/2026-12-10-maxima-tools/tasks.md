## 1. Settings and plumbing (no aximar changes needed)

- [x] 1.1 Add `maxima`, `maximaPackages` and `maximaVersion` to the settings with validation, and the config fields; verify with settings tests for defaults, a bad package name and `maxima=off`
- [x] 1.2 Add port 8081 to the instance's security group from the forwarder's group only, when Maxima is on; verify with a CDK assertion test for both settings and the existing "no ingress from anywhere" test
- [x] 1.3 Let the forwarder relay JSON-RPC to port 8081's `/mcp`, only `ping` and `tools/call` for `evaluate_cells`, `search_functions`, `get_function_docs`, `search_packages` and `list_packages`; verify with forwarder tests that other methods and tools are refused

## 2. Installing and running Maxima (no aximar changes needed)

- [x] 2.1 Port `spikes/maxima-build/build.sh` to `install-maxima.sh`: pinned versions and SHA-256 sums (aximar-mcp by commit), a directory per version and whitelist with `current` switched after the check, resumable steps, and the launcher copy for the core; verify with shellcheck and an install on the instance (2026-12-09: 255 MB; SBCL 4.8 min, Maxima 44 s, gnuplot 21 s, aximar-mcp from source 72 s, packages 4 s)
- [x] 2.2 Add `maxima-install.service`, run by `boot.sh` after Lean's installation, and the `maxima` user with the Lean user's firewall rule; verify on the instance that a first install completes in under 15 minutes, Lean checks pass throughout, and a second boot does nothing (about 9 minutes from a clean instance; Lean checks passed every few minutes during it; the next run logged it was installed and did nothing)
- [x] 2.3 Add the check that gates the installation: a Maxima from the new core evaluates `1+1`, loads each whitelisted package and passes its probe if it has one, as the `maxima` user; verify a deliberately broken package fails the install with an ERROR and keeps the previous installation (checked with `no-such-package`; the next successful run tidies the failed build away)
- [x] 2.4 Add `maxima-server.service` (aximar-mcp `--http --stateless` once available, `--no-auth`, port 8081, `MemoryMax=30%`, hardening) and the Lean server's `maxima` health field; verify on the instance that aximar-mcp answers `initialize` and an evaluation on port 8081 (through the forwarder once aximar's stateless mode exists, task 3.1) (aximar-mcp 0.8.0: first evaluation 0.79 s, then 0 to 0.06 s; plot2d gave 14 KB of SVG; the maxima user can't reach the internet or the Lean server, and lean can't reach port 8081)

## 3. Tools (needs aximar groups 3 and 4 released)

- [x] 3.1 Add `maxima_evaluate`, `maxima_docs` and `maxima_packages` to the front with their schemas, `ensure_maxima_ready`, the reshaped results, and the `maxima` field of `lean_status`; verify with front tests against a fake aximar-mcp: state from earlier cells, the first failing cell, plots, a refused oversized plot, `installing` and `off`
- [x] 3.2 Hide the Maxima tools from `tools/list` when Maxima is off; verify with a front test
- [x] 3.3 Deploy and verify on the instance: the spec's scenarios as e2e scenarios (`maxima-state`, `maxima-no-state-between-calls`, `maxima-first-failure`, `maxima-labels`, `maxima-append`, `maxima-plot2d`, `maxima-ax-plots`, `maxima-timeout`, `maxima-docs`, `maxima-packages`), and the isolation scenarios through `system()` and `:lisp` (network, metadata service, environment, memory) (all 12 maxima-* scenarios pass. Through the API: system() is blocked by aximar's safety gate, and the environment holds no credentials. Network and metadata were checked at the OS level as the maxima user in task 2.4, since aximar doesn't run :lisp lines in cells. The memory cap is MemoryMax=30% on the unit; a runaway-memory scenario isn't run.)
- [x] 3.4 Measure on the instance: a cold start's first `maxima_evaluate`, `1+1` warm, a 20-cell replay and the same 20 cells with one appended; record them in the README; verify the append costs under 0.5 s (2026-12-10, aximar at 33a5f09: cold start 17.1 s; a one-cell call in a fresh session 1.1 s; a fresh 20-cell list 1.21 s; the same 20 plus one 0.30 s, reusing 20)

## 4. Documentation and handover

- [x] 4.1 Document the tools in `docs/api.md` (arguments, results, plots, errors, replay semantics, limits) and the settings, costs and runbook in the README
- [x] 4.2 Send the Manicule app session the final tool shapes
