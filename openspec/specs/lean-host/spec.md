# lean-host Specification

## Purpose
The machine that runs Lean: how it installs Lean and Mathlib, how it starts
quickly from cold, when it stops itself to cost nothing, and how it keeps
the code it checks from reaching anything else.

## Requirements

### Requirement: Installing at first boot
On its first boot the instance SHALL install the pinned Lean toolchain,
Mathlib with its pre-built files and the Lean REPL from their public sources,
and SHALL build from them the compressed archive of the files the default
imports need. Before marking the installation done it SHALL import the
default imports from an unpacked copy of the archive alone, and SHALL treat a
failed import as a failed installation. It SHALL report that it is installing
until this has finished, and SHALL need no container image or registry.

#### Scenario: First deployment
- **WHEN** the stack is first deployed
- **THEN** the instance installs Lean, Mathlib and the REPL, builds the archive, and then serves checks, without further action by the deployer

#### Scenario: Incomplete archive
- **WHEN** the archive lacks a file the default imports need
- **THEN** the installation fails with an error in the instance's logs, and the version is not marked installed

### Requirement: Fast cold start
At every boot after the first, the instance SHALL unpack the default imports'
archive into memory before Lean starts, and Lean SHALL load the default
imports from that copy. With the default parameters (an `m7g.xlarge` and
125 MB/s), the first check after a stopped instance is started SHALL complete
within 30 seconds of the start request.

#### Scenario: Cold check
- **WHEN** the instance is stopped and a `lean_check` call arrives
- **THEN** the check's result is returned within 30 seconds of the endpoint starting the instance

#### Scenario: Warm check
- **WHEN** a check arrives while the service is ready
- **THEN** a check of a short proof completes in under a second

### Requirement: Stopping when idle
The instance SHALL keep running while requests arrive, and SHALL stop once no
check or status request has arrived for the configured idle period, so that
a working session doesn't pay repeated cold starts and an idle deployment
costs only storage. Each request SHALL restart the idle period. Stopping
SHALL NOT depend only on software running on the instance: an independent
mechanism SHALL stop an instance that is still running more than 10 minutes
after its idle period ended. Neither mechanism SHALL stop the instance while
it is installing, unless the installation has made no progress for the idle
period plus 10 minutes.

#### Scenario: Idle
- **WHEN** no request arrives for the idle period
- **THEN** the instance stops, and a later request starts it again

#### Scenario: In use
- **WHEN** requests keep arriving more often than the idle period
- **THEN** the instance keeps running

#### Scenario: The instance fails to stop itself
- **WHEN** the instance's own idle stop doesn't happen (for example its software has hung)
- **THEN** the instance is stopped within 10 minutes of the end of its idle period, plus up to 5 minutes for the independent check to run

#### Scenario: A long first installation
- **WHEN** the first installation takes longer than the idle period and is still making progress
- **THEN** the instance keeps running until the installation finishes

### Requirement: Isolating Lean
Lean SHALL run as an unprivileged user with an environment that contains no
credentials. It SHALL NOT be able to open network connections, including to
the instance metadata service. Its memory SHALL be capped below the
instance's, and the service SHALL restart Lean if it exits, exceeds its
memory or times out, so one check can't break later ones.

#### Scenario: Code that reaches for the network
- **WHEN** checked code uses `#eval` to open a connection to another host or to the instance metadata service
- **THEN** the connection fails and the check reports the error

#### Scenario: Code that reads the environment
- **WHEN** checked code uses `#eval` to print its environment variables
- **THEN** the output contains no AWS credentials

#### Scenario: Lean crashes
- **WHEN** Lean exits during a check
- **THEN** that check reports an error and the next check succeeds

### Requirement: No inbound access
The instance SHALL accept connections only from the endpoint's forwarder,
only on the service's port, and SHALL accept no connections from the
internet.

#### Scenario: Connecting from outside
- **WHEN** anything other than the forwarder connects to the instance on any port
- **THEN** the connection is refused or dropped
