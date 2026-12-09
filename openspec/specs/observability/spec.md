# observability Specification

## Purpose
Lets the person running a deployment find out that something is wrong
without waiting for a user to report it, and gives them the logs and steps
to troubleshoot it. The service itself doesn't diagnose or repair faults.

## Requirements

### Requirement: Alerts
The deployment SHALL create an alert topic and SHALL publish to it when any
of these happens:

- the endpoint fails while handling a request (its code errors);
- a tool call fails because of the service rather than the Lean code: the
  service didn't become ready in time, couldn't be reached, or reported
  itself failed;
- the independent stop mechanism stops the instance, meaning the instance
  didn't stop itself;
- the independent stop mechanism errors, or hasn't run for 15 minutes;
- the instance has been running continuously for longer than a configured
  limit (default 8 hours, allowed 1 to 24);
- the instance fails its EC2 status checks;
- the instance logs an error, such as a failed installation or a REPL that
  won't start.

A deployment setting SHALL subscribe an email address to the topic. Each
alert SHALL say what was detected and where to look.

#### Scenario: The service is broken
- **WHEN** a tool call fails because the service reported itself failed
- **THEN** the topic receives an alert within 10 minutes naming the failure

#### Scenario: The instance didn't stop itself
- **WHEN** the independent mechanism has to stop the instance
- **THEN** the topic receives an alert saying the instance's own idle stop didn't work

#### Scenario: Running too long
- **WHEN** the instance has been running for longer than the limit
- **THEN** the topic receives an alert, even if requests are still arriving

#### Scenario: Email
- **WHEN** the deployer sets an alert email address and confirms the subscription
- **THEN** alerts arrive at that address

#### Scenario: Normal use
- **WHEN** the service starts on demand, answers checks, reports Lean errors in checked code, and stops itself when idle
- **THEN** no alert is sent

### Requirement: Logs for troubleshooting
The instance's boot and installation, server, unpack and idle-stop logs SHALL
be sent to CloudWatch Logs and kept for 30 days. The endpoint and the
independent stop mechanism SHALL log one structured line per request or run,
with its outcome, the instance's state and how long it took. Logs SHALL NOT
contain the Lean code, statements or proofs that callers send.

#### Scenario: Finding a failed installation
- **WHEN** an installation fails on the instance
- **THEN** the installation's output, including the failing step, is in CloudWatch Logs

#### Scenario: Tracing a request
- **WHEN** a tool call fails
- **THEN** the endpoint's log has a line for it with the tool, the outcome and the instance's state, and no Lean code

### Requirement: Runbook
The project SHALL document, for each alert, what it means and where to look,
how to reach the instance's shell through Session Manager without opening a
port, and how to restart the server or force a reinstallation.

#### Scenario: Responding to an alert
- **WHEN** an alert arrives
- **THEN** the runbook says what it means and which log or command to check first

### Requirement: Cost
Monitoring SHALL add no more than about $3 a month to an idle deployment.

#### Scenario: Idle deployment
- **WHEN** the deployment is idle for a month
- **THEN** its alarms, custom metrics and logs cost no more than about $3
