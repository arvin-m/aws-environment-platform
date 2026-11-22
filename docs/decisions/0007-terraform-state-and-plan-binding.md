# 0007. Terraform state and plan binding

**Status:** Accepted

## Context
An approval must authorize exactly what is applied, and destroying an environment must not be
able to reach the control plane.

## Decision
- One private, versioned S3 bucket with S3 native state locking (`use_lockfile`), and no
  DynamoDB lock table.
- State keys `platform/` and `environments/<environment-id>/` never overlap.
- The plan job stores the binary plan in S3 under its SHA-256. Approval binds to the request
  revision, template version, and plan hash. Apply fetches the file named by the approved hash,
  verifies it, and applies it, and Terraform rejects a plan whose state has changed since.
- Approval expires after one hour. Plan files expire after seven days, since they can contain
  sensitive values.
- Terraform `~> 1.16` and the AWS provider `~> 6.69`; plan and apply run the same versions.

## Consequences
- Any change to the request, template, or state after approval forces a new plan and approval.
