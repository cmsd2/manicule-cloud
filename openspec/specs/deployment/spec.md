# deployment Specification

## Purpose
How someone deploys the Lean checking service into their own AWS account:
the settings they can change, their defaults, what the deployment costs while
idle, and how to remove it.

## Requirements

### Requirement: One command to deploy
A person with an AWS account and the documented tools SHALL be able to deploy
the service into one account and region with one command, and SHALL receive
the endpoint's URL and the ARN of the policy that may invoke it as outputs.

#### Scenario: First deployment
- **WHEN** the deployer runs the documented deploy command with default settings
- **THEN** the stacks deploy, the outputs show the endpoint URL and the invoke policy ARN, and the service is ready once the instance finishes installing

### Requirement: Settings
The deployment SHALL take these settings, each with a default, and SHALL
validate them before changing any resource:

| Setting | Default | Allowed |
|---|---|---|
| Instance type | `m7g.xlarge` | Graviton (arm64) types with at least 8 GB of memory |
| Volume throughput | 125 MB/s | 125 to 1000 MB/s |
| Data volume size | 30 GB | 30 to 200 GB |
| Idle minutes | 30 | 5 to 240 |
| Lean and Mathlib version | the pinned release | a Mathlib release tag |

Changing the instance type or the throughput and deploying again SHALL apply
the change to the existing instance and volume.

#### Scenario: Faster disk
- **WHEN** the deployer sets the volume throughput to 250 MB/s and deploys again
- **THEN** the existing data volume's throughput becomes 250 MB/s and its data is kept

#### Scenario: Different instance type
- **WHEN** the deployer changes the instance type and deploys again
- **THEN** the instance runs as the new type, keeping its disk and installation

#### Scenario: Invalid setting
- **WHEN** the deployer sets the throughput to 2000 MB/s
- **THEN** the deployment fails before changing any resource, saying the allowed range

### Requirement: Nothing exposed, nothing idling
The deployment SHALL create no resource that accepts unauthenticated
connections from the internet, and no NAT gateway, interface endpoint, load
balancer or provisioned capacity. While no requests arrive, its only charges
SHALL be storage: the instance's volume, any throughput above 125 MB/s, the
stored installation files and logs.

#### Scenario: Reviewing the deployment
- **WHEN** someone lists the deployment's resources
- **THEN** none accepts unauthenticated inbound connections, and none charges by the hour except the instance while it runs

### Requirement: Removing it
Destroying the deployment with the documented command SHALL delete every
resource it created, including the instance's volume and its logs.

#### Scenario: Teardown
- **WHEN** the deployer runs the documented destroy command
- **THEN** the stacks and all their resources are deleted
