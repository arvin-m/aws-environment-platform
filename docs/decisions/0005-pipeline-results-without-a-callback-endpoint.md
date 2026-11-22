# 0005. Pipeline results without a callback endpoint

**Status:** Accepted

## Context
The worker must learn the outcome of each pipeline run. An inbound HTTPS callback adds a public
endpoint, a shared secret, and a replay window.

## Decision
- Workflows send their result to an SQS results queue using the AWS role they already hold
  through OIDC. No public endpoint exists for results.
- Each dispatch carries an operation ID and a one-time token. A result is accepted only if both
  match the operation currently recorded for the environment.
- Workflows also store each result under `results/` in the state bucket before sending it. The
  reconciler queries GitHub for runs that finished without reporting, and applies the stored
  result through the same checks.

## Consequences
- Authentication of results is IAM, with nothing to rotate.
- Stale and replayed results are rejected by the same check.
- A lost message does not lose a successful run's outputs.
