"""Pure state transitions: an environment plus an event gives the next environment."""

from __future__ import annotations

import hmac
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import Field

from envplat_contracts.errors import (
    ApprovalExpiredError,
    ApprovalMismatchError,
    InvalidTransitionError,
    SelfApprovalError,
    StaleResultError,
)
from envplat_contracts.models import (
    Approval,
    Contract,
    DriftCheck,
    DriftOutputs,
    DriftReport,
    DriftResult,
    Environment,
    EnvironmentRequest,
    Nonce,
    Operation,
    OperationId,
    PipelineResult,
    Plan,
    PlanOutputs,
    Principal,
    Sha256,
)
from envplat_contracts.states import (
    EnvironmentState,
    OperationKind,
    OperationStatus,
    is_allowed,
)

APPROVAL_WINDOW = timedelta(hours=1)
# Bounds pipeline minutes: a requested check waits until the last one is this old.
DRIFT_REQUEST_INTERVAL = timedelta(hours=1)

_S = EnvironmentState


class StartPlan(Contract):
    operation_id: OperationId
    nonce: Nonce
    revised_request: EnvironmentRequest | None = None


class Approve(Contract):
    operation_id: OperationId
    nonce: Nonce
    approver: Principal
    request_revision: int
    plan_sha256: Sha256


class Reject(Contract):
    actor: Principal


class StartDestroy(Contract):
    operation_id: OperationId
    nonce: Nonce
    reason: Literal["requested", "expired", "cleanup", "retry"]


class ResultReceived(Contract):
    result: PipelineResult


class OperationFailed(Contract):
    operation_id: OperationId
    reason: Annotated[str, Field(min_length=1, max_length=500)]


class RequestDriftCheck(Contract):
    pass


class StartDriftCheck(Contract):
    check_id: OperationId
    nonce: Nonce


class DriftReceived(Contract):
    result: DriftResult


Event = (
    StartPlan
    | Approve
    | Reject
    | StartDestroy
    | ResultReceived
    | OperationFailed
    | RequestDriftCheck
    | StartDriftCheck
    | DriftReceived
)


def apply_event(
    environment: Environment,
    event: Event,
    now: datetime,
    *,
    approval_window: timedelta = APPROVAL_WINDOW,
) -> Environment:
    """Return the next environment, or the same object when the event changes nothing."""
    match event:
        case StartPlan():
            return _start_plan(environment, event, now)
        case Approve():
            return _approve(environment, event, now, approval_window)
        case Reject():
            if environment.resources_may_exist:
                raise InvalidTransitionError("resources may exist; destroy instead of rejecting")
            return _move(environment, _S.DESTROYED, now, plan=None, approval=None)
        case StartDestroy():
            operation = _new_operation(event.operation_id, event.nonce, OperationKind.DESTROY, now)
            return _move(
                environment,
                _S.DESTROYING,
                now,
                operation=operation,
                destroy_attempts=_after_destroy(environment) + 1,
                drift_check=None if drift_pending(environment) else environment.drift_check,
                drift_requested_at=None,
            )
        case ResultReceived():
            return _receive(environment, event.result, now)
        case OperationFailed():
            return _operation_failed(environment, event, now)
        case RequestDriftCheck():
            return _request_drift_check(environment, now)
        case StartDriftCheck():
            _require_ready(environment)
            check = DriftCheck(check_id=event.check_id, nonce=event.nonce, started_at=now)
            return _update(environment, now, drift_check=check, drift_requested_at=None)
        case DriftReceived():
            return _receive_drift(environment, event.result, now)


def drift_pending(environment: Environment) -> bool:
    check, report = environment.drift_check, environment.drift
    return check is not None and (report is None or report.check_id != check.check_id)


def _require_ready(environment: Environment) -> None:
    if environment.state is not _S.READY:
        raise InvalidTransitionError(f"cannot check drift in {environment.state}")


def _request_drift_check(environment: Environment, now: datetime) -> Environment:
    _require_ready(environment)
    if environment.drift_requested_at is not None:
        return environment
    check = environment.drift_check
    if check is not None and now - check.started_at < DRIFT_REQUEST_INTERVAL:
        raise InvalidTransitionError("a drift check started less than an hour ago")
    return _update(environment, now, drift_requested_at=now)


def _receive_drift(environment: Environment, result: DriftResult, now: datetime) -> Environment:
    check = environment.drift_check
    if (
        check is None
        or result.environment_id != environment.environment_id
        or result.operation_id != check.check_id
        or not hmac.compare_digest(result.nonce, check.nonce)
    ):
        raise StaleResultError("result does not belong to the current drift check")
    previous = environment.drift
    if previous is not None and previous.check_id == check.check_id:
        if previous.status == result.status:
            return environment
        raise StaleResultError(f"drift check already finished as {previous.status}")
    if environment.state is not _S.READY:
        raise StaleResultError(f"environment is {environment.state}, not READY")
    if result.status == "succeeded":
        resources = DriftOutputs.model_validate(result.outputs).resources
        report = DriftReport(
            check_id=check.check_id,
            status="succeeded",
            drifted=bool(resources),
            resources=resources,
            run_id=result.run_id,
            finished_at=now,
        )
    else:
        report = DriftReport(
            check_id=check.check_id,
            status="failed",
            drifted=False,
            run_id=result.run_id,
            finished_at=now,
            error=f"run {result.run_id} failed",
        )
    return _update(environment, now, drift=report)


def _start_plan(environment: Environment, event: StartPlan, now: datetime) -> Environment:
    changes: dict[str, Any] = {
        "operation": _new_operation(event.operation_id, event.nonce, OperationKind.PLAN, now),
        "plan": None,
        "approval": None,
    }
    if event.revised_request is not None:
        if event.revised_request.environment_id != environment.environment_id:
            raise InvalidTransitionError("a revision cannot change the environment ID")
        changes["request"] = event.revised_request
        changes["request_revision"] = environment.request_revision + 1
    return _move(environment, _S.PLANNING, now, **changes)


def _approve(
    environment: Environment, event: Approve, now: datetime, window: timedelta
) -> Environment:
    plan = environment.plan
    if environment.state is not _S.AWAITING_APPROVAL or plan is None:
        raise InvalidTransitionError(f"cannot approve in {environment.state}")
    if event.approver == environment.request.owner:
        raise SelfApprovalError("the requester cannot approve their own request")
    if event.plan_sha256 != plan.bundle_sha256 or event.request_revision != plan.request_revision:
        raise ApprovalMismatchError("approval does not match the current plan")
    if plan.request_revision != environment.request_revision:
        raise ApprovalMismatchError("the request changed after this plan was made")
    if now - plan.recorded_at > window:
        raise ApprovalExpiredError("the plan is older than the approval window; plan again")
    approval = Approval(
        approver=event.approver,
        approved_at=now,
        request_revision=event.request_revision,
        plan_sha256=event.plan_sha256,
    )
    operation = _new_operation(event.operation_id, event.nonce, OperationKind.APPLY, now)
    return _move(
        environment,
        _S.PROVISIONING,
        now,
        operation=operation,
        approval=approval,
        resources_may_exist=True,
    )


def _receive(environment: Environment, result: PipelineResult, now: datetime) -> Environment:
    operation = environment.operation
    if (
        operation is None
        or result.environment_id != environment.environment_id
        or result.operation_id != operation.operation_id
        or result.phase is not operation.kind
        or not hmac.compare_digest(result.nonce, operation.nonce)
    ):
        raise StaleResultError("result does not belong to the current operation")

    status = OperationStatus(result.status)
    if operation.status is not OperationStatus.PENDING:
        if operation.status is status:
            return environment
        raise StaleResultError(f"operation already finished as {operation.status}")

    finished = operation.model_copy(
        update={"status": status, "finished_at": now, "run_id": result.run_id}
    )
    if status is OperationStatus.FAILED:
        return _move(environment, _S.FAILED, now, operation=finished)

    match operation.kind:
        case OperationKind.PLAN:
            outputs = PlanOutputs.model_validate(result.outputs)
            plan = Plan(
                **outputs.model_dump(),
                request_revision=environment.request_revision,
                recorded_at=now,
            )
            return _move(environment, _S.AWAITING_APPROVAL, now, operation=finished, plan=plan)
        case OperationKind.APPLY:
            return _move(environment, _S.READY, now, operation=finished, outputs=result.outputs)
        case OperationKind.DESTROY:
            return _move(
                environment,
                _S.DESTROYED,
                now,
                operation=finished,
                outputs={},
                resources_may_exist=False,
            )


def _operation_failed(
    environment: Environment, event: OperationFailed, now: datetime
) -> Environment:
    operation = environment.operation
    if (
        operation is None
        or operation.operation_id != event.operation_id
        or operation.status is not OperationStatus.PENDING
    ):
        raise StaleResultError("failure does not belong to a pending operation")
    finished = operation.model_copy(
        update={"status": OperationStatus.FAILED, "finished_at": now, "error": event.reason}
    )
    return _move(environment, _S.FAILED, now, operation=finished)


def _after_destroy(environment: Environment) -> int:
    """Return how many destroys ran since the last other operation."""
    previous = environment.operation
    if previous is not None and previous.kind is OperationKind.DESTROY:
        return environment.destroy_attempts
    return 0


def _new_operation(operation_id: str, nonce: str, kind: OperationKind, now: datetime) -> Operation:
    return Operation(operation_id=operation_id, kind=kind, nonce=nonce, started_at=now)


def _move(
    environment: Environment, target: EnvironmentState, now: datetime, **changes: Any
) -> Environment:
    if not is_allowed(environment.state, target):
        raise InvalidTransitionError(f"{environment.state} cannot move to {target}")
    return _update(environment, now, state=target, **changes)


def _update(environment: Environment, now: datetime, **changes: Any) -> Environment:
    # model_copy skips validation, so rebuild to keep every invariant checked.
    return Environment.model_validate(
        {
            **environment.model_dump(),
            **{k: v.model_dump() if isinstance(v, Contract) else v for k, v in changes.items()},
            "version": environment.version + 1,
            "updated_at": now,
        }
    )
