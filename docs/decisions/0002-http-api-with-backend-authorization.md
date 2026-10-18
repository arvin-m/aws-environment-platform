# 0002. HTTP API with backend authorization

**Status:** Accepted

## Context
The API needs authenticated access and per-request ownership and role checks.

## Decision
- API Gateway HTTP API with a JWT authorizer backed by Cognito.
- FastAPI on a single Lambda, adapted with Mangum.
- The authorizer establishes identity only. Role and ownership checks run in the backend, next
  to the data they protect.

## Consequences
- Authorization rules are unit-testable without API Gateway.
- REST API features such as usage plans and request mapping are not available, and none are
  required.
