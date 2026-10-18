# 0008. No private networking

**Status:** Accepted

## Context
No platform or environment component needs to reach resources inside a VPC.

## Decision
Lambda functions run outside a VPC. There is no VPC, NAT gateway, or always-on compute in the
control plane or the environment template.

## Consequences
- Every component scales to zero when idle.
- Adding a template that needs private networking requires revisiting this decision.
