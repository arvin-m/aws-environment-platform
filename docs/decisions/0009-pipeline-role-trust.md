# 0009. Pipeline role trust

**Status:** Accepted

## Context
GitHub Actions needs AWS credentials, and only specific workflows on `main` should get them.

## Decision
- Three roles: `envplat-plan`, `envplat-apply-environment`, and `envplat-apply-platform`, each
  trusted through GitHub's OIDC provider.
- Trust is anchored on repository, the `main` branch, and the specific workflow file. GitHub
  environments are not used, so the trust model does not depend on repository plan or
  visibility.
- Trust conditions are written against claims captured from a token issued to this repository,
  since newer repositories emit a `sub` that contains owner and repository IDs.
- Control-plane changes run only by manual dispatch on `main`.
- All platform IAM resources use the path `/envplat/` and the name prefix `envplat-`.

## Consequences
- Pull requests receive no AWS role.
- Approval of environment changes is the platform's own approval step, not a GitHub reviewer.
- Write access to `main` is equivalent to the ability to change deployment workflows.
