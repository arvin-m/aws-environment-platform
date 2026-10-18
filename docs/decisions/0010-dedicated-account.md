# 0010. Dedicated account

**Status:** Accepted

## Context
Provisioned environments and their control plane should be isolated from unrelated workloads.

## Decision
The platform and all environments it creates run in a dedicated AWS member account in
`us-east-1`, inside an AWS Organization whose management account holds no platform resources.

## Consequences
- An account-level budget covers everything the platform creates.
- Account identifiers are supplied as configuration and never committed.
