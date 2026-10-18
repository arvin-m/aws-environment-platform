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
- The reconciler queries GitHub for runs that have not reported.

## Consequences
- Authentication of results is IAM, with nothing to rotate.
- Stale and replayed results are rejected by the same check.
