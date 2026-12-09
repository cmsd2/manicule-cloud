# mcp-endpoint Specification

## Purpose
The MCP server that Manicule's assistant and other MCP clients call to reach
the Lean checking service: how they connect and authenticate, what happens
while the service is starting, and how local clients sign their requests.

## Requirements

### Requirement: Streamable HTTP without sessions
The endpoint SHALL implement the MCP Streamable HTTP transport for POST
requests carrying one JSON-RPC message, and SHALL answer each request with a
single JSON response rather than an event stream. It SHALL NOT require or
issue session identifiers, so any request can be answered on its own. It
SHALL support `initialize`, `notifications/initialized`, `ping`, `tools/list`
and `tools/call`, and SHALL answer any other method with the JSON-RPC
"method not found" error.

#### Scenario: Listing tools
- **WHEN** a client sends `tools/list`
- **THEN** the response lists `lean_check`, `lean_verify` and `lean_status`, each with a description and a JSON Schema for its arguments

#### Scenario: Initialising
- **WHEN** a client sends `initialize`
- **THEN** the response names the server, its version and the protocol version, declares the tools capability, and carries no session identifier

#### Scenario: Notification
- **WHEN** a client sends `notifications/initialized`
- **THEN** the endpoint answers with HTTP 202 and no body

#### Scenario: Unknown method
- **WHEN** a client sends a method the endpoint doesn't support
- **THEN** the response is a JSON-RPC error with code -32601

### Requirement: IAM authentication
The endpoint SHALL accept only requests signed with AWS Signature Version 4
by a principal allowed to invoke it, and SHALL reject every other request
before any of the service's code runs. The deployment SHALL provide an IAM
policy granting exactly that permission, to attach to the principals that
may call it.

#### Scenario: Unsigned request
- **WHEN** a request arrives without a SigV4 signature
- **THEN** it is rejected with HTTP 403 and the instance is not started

#### Scenario: Signed by an allowed principal
- **WHEN** a request is signed by a principal holding the deployment's invoke policy
- **THEN** the endpoint processes it

### Requirement: Starting the service on demand
When a tool call that needs Lean arrives and the instance is stopped, the
endpoint SHALL start it and wait for it, up to a limit of 90 seconds, before
answering. If the service isn't ready within the limit, or is still installing
after its first deployment, the endpoint SHALL return a tool result marked as
an error that says so and suggests retrying, rather than a protocol error or a
timeout.

#### Scenario: Cold call
- **WHEN** `lean_check` is called while the instance is stopped
- **THEN** the endpoint starts the instance, waits for the service, and returns the check's result in the same response

#### Scenario: Still installing
- **WHEN** a tool call arrives while the instance is still installing Lean after the stack was first deployed
- **THEN** the response is a tool result with `isError` true saying the service is installing and to retry later

### Requirement: Status and warming
The `lean_status` tool SHALL report whether the service is stopped, starting,
installing or ready, without running Lean code. Unless called with
`start: false`, it SHALL also start a stopped instance and return without
waiting, so a client can warm the service before it needs a check.

#### Scenario: Warming a stopped service
- **WHEN** `lean_status` is called with no arguments while the instance is stopped
- **THEN** the instance starts and the result reports `starting` within a few seconds

#### Scenario: Only asking
- **WHEN** `lean_status` is called with `start: false` while the instance is stopped
- **THEN** the result reports `stopped` and the instance stays stopped

### Requirement: Local signing bridge
The project SHALL provide a command that runs as a stdio MCP server, forwards
each message it reads to the endpoint signed with the caller's AWS
credentials (the standard credential chain, including named profiles), and
writes each response back. It SHALL write diagnostics to standard error only.

#### Scenario: Use from an MCP client
- **WHEN** an MCP client launches the bridge with the endpoint's URL and an AWS profile that holds the invoke policy
- **THEN** the client can list and call the endpoint's tools as if it were a local server

#### Scenario: Credentials rejected
- **WHEN** the bridge's credentials don't allow invoking the endpoint
- **THEN** the bridge returns a JSON-RPC error saying the request was forbidden, and keeps running
