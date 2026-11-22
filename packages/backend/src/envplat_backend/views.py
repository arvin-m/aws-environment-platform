"""Response bodies; operation nonces never leave the backend."""

from __future__ import annotations

from typing import Any

from pydantic import AwareDatetime

from envplat_contracts.models import (
    Approval,
    Contract,
    Environment,
    EnvironmentRequest,
    Plan,
)
from envplat_contracts.states import EnvironmentState, OperationKind, OperationStatus


class OperationView(Contract):
    operation_id: str
    kind: OperationKind
    status: OperationStatus
    started_at: AwareDatetime
    finished_at: AwareDatetime | None
    run_id: str | None
    error: str | None


class EnvironmentView(Contract):
    environment_id: str
    state: EnvironmentState
    version: int
    request: EnvironmentRequest
    request_revision: int
    operation: OperationView | None
    plan: Plan | None
    approval: Approval | None
    outputs: dict[str, Any]
    resources_may_exist: bool
    destroy_attempts: int
    created_at: AwareDatetime
    updated_at: AwareDatetime


def environment_view(environment: Environment) -> EnvironmentView:
    data = environment.model_dump()
    if environment.operation is not None:
        data["operation"] = environment.operation.model_dump(exclude={"nonce"})
    return EnvironmentView.model_validate(data)
