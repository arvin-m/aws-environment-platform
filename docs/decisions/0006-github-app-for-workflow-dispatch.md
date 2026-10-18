# 0006. GitHub App for workflow dispatch

**Status:** Accepted

## Context
The worker starts and inspects workflow runs in this repository.

## Decision
- A GitHub App installed on this repository only, with Actions read and write and Metadata read.
- The worker exchanges the App's private key for one-hour installation tokens. The private key
  is stored in AWS Secrets Manager.
- Dispatch requests the run details in the response, and each run name includes the operation
  ID so a run can be found even if the response is lost.

## Consequences
- Access is scoped to one repository and is not tied to a personal account.
- Losing the private key exposes one repository's Actions, and the key is revocable from the
  App settings.
