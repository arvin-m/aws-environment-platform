# 0003. Identity and separation of duties

**Status:** Accepted

## Context
Approval is a control only if the approver is not the requester.

## Decision
- A Cognito user pool with groups `requester`, `approver`, and `operator`.
- The backend rejects approval by the user who created the request, regardless of group.
- `envctl login` uses the authorization code flow with PKCE and a localhost redirect, since
  Cognito does not offer the device authorization grant. Tokens are cached in the user's
  configuration directory.

## Consequences
- Exercising the full lifecycle needs two users: one requester, one approver.
- The CLI needs a browser on the same machine during login.
