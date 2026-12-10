# maxima-host Specification

## Purpose
How the instance installs Maxima and its packages, runs Maxima isolated from
the network and from credentials, and reports whether it's ready; and the
settings that control it.

## Requirements

### Requirement: Installing Maxima at boot
When Maxima is on and the installed Maxima version or package whitelist
differs from the configured one, the instance SHALL install from public
sources, at pinned versions: SBCL, Maxima, gnuplot, aximar-mcp, mxpm, and
each whitelisted package through mxpm. It SHALL then save a Maxima core image
with the packages loaded. It SHALL mark the installation done only after a
Maxima started from that image, as the unprivileged user, evaluates `1+1`,
loads each package without error, and passes a probe for each package that
has one. Lean checks SHALL keep working while Maxima installs.

#### Scenario: First deployment
- **WHEN** the stack is first deployed with default settings
- **THEN** after Lean's installation the instance installs Maxima, and `maxima_evaluate` works without further action by the deployer

#### Scenario: Changing the whitelist
- **WHEN** the deployer adds a package to `maximaPackages` and deploys
- **THEN** the next boot installs it and rebuilds the core image, and Lean isn't reinstalled

#### Scenario: A package that fails to install
- **WHEN** a whitelisted package fails to install or load
- **THEN** the installation fails with an ERROR in the instance's logs, the previous Maxima installation, if any, stays in use, and `lean_status` reports `maxima` as `failed` only if there is none

### Requirement: Maxima runs isolated
Maxima and aximar-mcp SHALL run as an unprivileged user that can open no new
network connections (including to the metadata service and to the instance's
other servers), holds no credentials, has a clean environment, and runs
under a memory cap. Packages SHALL come only from the whitelist installed at
boot.

#### Scenario: Network from Maxima
- **WHEN** a cell runs `system("curl -sS https://example.com")`, or opens a socket through a `:lisp` escape
- **THEN** the connection fails

#### Scenario: No credentials
- **WHEN** a cell prints the environment or tries the metadata service
- **THEN** no AWS credential appears and the metadata service can't be reached

#### Scenario: Runaway memory
- **WHEN** a cell allocates without bound
- **THEN** the memory cap stops its session, other sessions and Lean keep working, and the next call starts a fresh session

### Requirement: Readiness
`lean_status` SHALL include `maxima`, one of `off` (the deployment turned
Maxima off), `installing`, `ready` or `failed`. Maxima SHALL be ready within
seconds of the instance starting, without waiting for Lean's imports.

#### Scenario: Cold start
- **WHEN** the instance is stopped and a client calls `maxima_evaluate`
- **THEN** the instance starts and the call answers once Maxima is ready, without waiting for Lean

### Requirement: Settings
The deployment SHALL take `maxima` (`on` or `off`, default `on`),
`maximaPackages` (a comma-separated list of package names from the mxpm
index, default `ax-plots,fullsimp,polyfit`) and `maximaVersion` (a Maxima
release the installer pins a checksum for; `5.50.0`, the default). It SHALL validate them before
changing any resource.

#### Scenario: Maxima off
- **WHEN** the deployer deploys with `maxima=off`
- **THEN** nothing about Maxima is installed or started, the Maxima tools are absent from `tools/list`, and `lean_status` reports `maxima` as `off`

#### Scenario: A bad package name
- **WHEN** `maximaPackages` names something that isn't a valid package name
- **THEN** synthesis fails with a message naming the setting
