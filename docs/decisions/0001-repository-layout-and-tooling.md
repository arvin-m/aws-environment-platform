# 0001. Repository layout and tooling

**Status:** Accepted

## Context
The CLI, the backend, and the deployment pipeline share request and state definitions, but the
CLI must install without the backend's dependencies.

## Decision
- A `uv` workspace with three Python packages: `contracts` (Pydantic models and the state
  machine), `backend` (API and workers), and `cli` (`envctl`).
- Terraform under `infra/`: `platform/` for the control plane, `templates/` for environments.
- Python 3.14 everywhere, matching the Lambda runtime.
- Ruff for lint and format, mypy in strict mode, pytest.

## Consequences
- The contract between client and server is an explicit package with its own tests.
- One lockfile covers all three packages.
