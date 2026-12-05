"""Request, environment, operation, drift, and pipeline result models."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from envplat_contracts.states import EnvironmentState, OperationKind, OperationStatus

# Patterns shared with the pipeline workflows, which validate the same inputs.
ENVIRONMENT_ID_PATTERN = r"^[a-z][a-z0-9-]{2,30}[a-z0-9]$"
REQUEST_ID_PATTERN = r"^[A-Za-z0-9-]{1,64}$"
OPERATION_ID_PATTERN = r"^[A-Za-z0-9-]{1,64}$"
NONCE_PATTERN = r"^[A-Za-z0-9_-]{16,128}$"

EnvironmentId = Annotated[str, Field(pattern=ENVIRONMENT_ID_PATTERN)]
OperationId = Annotated[str, Field(pattern=OPERATION_ID_PATTERN)]
Nonce = Annotated[str, Field(pattern=NONCE_PATTERN)]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
CommitSha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
Principal = Annotated[str, Field(min_length=1, max_length=256)]
Size = Literal["small", "medium"]


class Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EnvironmentRequest(Contract):
    environment_id: EnvironmentId
    request_id: Annotated[str, Field(pattern=REQUEST_ID_PATTERN)]
    owner: Principal
    template: str
    template_version: str
    size: Size
    expires_at: AwareDatetime


class Operation(Contract):
    operation_id: OperationId
    kind: OperationKind
    nonce: Nonce
    status: OperationStatus = OperationStatus.PENDING
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    run_id: str | None = None
    error: str | None = None


class Plan(Contract):
    bundle_sha256: Sha256
    source_sha: CommitSha
    template_version: str
    changes: dict[str, int]
    request_revision: int
    recorded_at: AwareDatetime


class Approval(Contract):
    approver: Principal
    approved_at: AwareDatetime
    request_revision: int
    plan_sha256: Sha256


class DriftedResource(Contract):
    address: Annotated[str, Field(min_length=1, max_length=256)]
    actions: Annotated[list[str], Field(max_length=4)]


class DriftCheck(Contract):
    """A refresh-only check that is running; its nonce binds the report to it."""

    check_id: OperationId
    nonce: Nonce
    started_at: AwareDatetime


class DriftReport(Contract):
    check_id: OperationId
    status: Literal["succeeded", "failed"]
    drifted: bool
    resources: list[DriftedResource] = []
    run_id: str | None = None
    finished_at: AwareDatetime
    error: str | None = None


class Environment(Contract):
    environment_id: EnvironmentId
    request: EnvironmentRequest
    request_revision: int = 1
    state: EnvironmentState = EnvironmentState.REQUESTED
    version: int = 1
    operation: Operation | None = None
    plan: Plan | None = None
    approval: Approval | None = None
    outputs: dict[str, Any] = {}
    # Set once an apply starts and cleared only by a verified destroy.
    resources_may_exist: bool = False
    # Destroys started since the last other operation; bounds automatic retries.
    destroy_attempts: int = 0
    # Drift is reported beside the lifecycle and never changes the state.
    # The latest check started, and the latest report; the check is pending until they match.
    drift_check: DriftCheck | None = None
    drift: DriftReport | None = None
    drift_requested_at: AwareDatetime | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime


class PipelineResult(Contract):
    """Message a pipeline run sends to the results queue."""

    operation_id: OperationId
    nonce: str
    environment_id: EnvironmentId
    phase: OperationKind
    status: Literal["succeeded", "failed"]
    run_id: str
    run_attempt: str
    outputs: dict[str, Any] = {}


class DriftResult(Contract):
    """Message the drift workflow sends; operation_id carries the check ID."""

    operation_id: OperationId
    nonce: str
    environment_id: EnvironmentId
    phase: Literal["drift"]
    status: Literal["succeeded", "failed"]
    run_id: str
    run_attempt: str
    outputs: dict[str, Any] = {}


class DriftOutputs(Contract):
    resources: Annotated[list[DriftedResource], Field(max_length=100)]


class PlanOutputs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    bundle_sha256: Sha256
    source_sha: CommitSha
    template_version: str
    changes: dict[str, int]


def new_environment(request: EnvironmentRequest, now: AwareDatetime) -> Environment:
    return Environment(
        environment_id=request.environment_id, request=request, created_at=now, updated_at=now
    )
