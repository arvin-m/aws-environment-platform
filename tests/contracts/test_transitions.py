"""Environment lifecycle transitions, approval binding, and result handling."""

import itertools
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from envplat_contracts.errors import (
    ApprovalExpiredError,
    ApprovalMismatchError,
    InvalidTransitionError,
    SelfApprovalError,
    StaleResultError,
)
from envplat_contracts.models import (
    Environment,
    EnvironmentRequest,
    PipelineResult,
    new_environment,
)
from envplat_contracts.states import TRANSITIONS, EnvironmentState, OperationStatus
from envplat_contracts.transitions import (
    Approve,
    Event,
    OperationFailed,
    Reject,
    ResultReceived,
    StartDestroy,
    StartPlan,
    apply_event,
)

S = EnvironmentState
NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
NONCE = "n" * 24
PLAN_SHA = "a" * 64
OVERVIEW = Path(__file__).parents[2] / "docs" / "architecture" / "overview.md"


def _request(**overrides: Any) -> EnvironmentRequest:
    fields: dict[str, Any] = {
        "environment_id": "demo-0001",
        "request_id": "req-0001",
        "owner": "alice",
        "template": "orders-api",
        "template_version": "1.1.0",
        "size": "small",
        "expires_at": NOW + timedelta(days=1),
    }
    return EnvironmentRequest(**(fields | overrides))


def _result(
    environment: Environment, status: str = "succeeded", **overrides: Any
) -> ResultReceived:
    assert environment.operation is not None
    outputs: dict[str, Any] = {}
    if environment.operation.kind == "plan":
        outputs = {
            "bundle_sha256": PLAN_SHA,
            "source_sha": "b" * 40,
            "template_version": "1.1.0",
            "changes": {"create": 12},
        }
    elif environment.operation.kind == "apply":
        outputs = {"endpoint": "https://example.test/", "inventory": {"api_id": "x"}}
    fields: dict[str, Any] = {
        "operation_id": environment.operation.operation_id,
        "nonce": environment.operation.nonce,
        "environment_id": environment.environment_id,
        "phase": environment.operation.kind,
        "status": status,
        "run_id": "1",
        "run_attempt": "1",
        "outputs": outputs,
    }
    return ResultReceived(result=PipelineResult(**(fields | overrides)))


def _approve(environment: Environment, **overrides: Any) -> Approve:
    assert environment.plan is not None
    fields: dict[str, Any] = {
        "operation_id": "op-apply",
        "nonce": NONCE,
        "approver": "bob",
        "request_revision": environment.plan.request_revision,
        "plan_sha256": environment.plan.bundle_sha256,
    }
    return Approve(**(fields | overrides))


def _step(environment: Environment, event: Event) -> Environment:
    return apply_event(environment, event, NOW)


def environment_in(state: EnvironmentState) -> Environment:
    """Reach a state through legal events only."""
    env = new_environment(_request(), NOW)
    path = {
        S.REQUESTED: [],
        S.PLANNING: ["plan"],
        S.AWAITING_APPROVAL: ["plan", "ok"],
        S.PROVISIONING: ["plan", "ok", "approve"],
        S.READY: ["plan", "ok", "approve", "ok"],
        S.DESTROYING: ["plan", "ok", "approve", "ok", "destroy"],
        S.DESTROYED: ["plan", "ok", "approve", "ok", "destroy", "ok"],
        S.FAILED: ["plan", "fail"],
    }[state]
    for step in path:
        match step:
            case "plan":
                env = _step(env, StartPlan(operation_id="op-plan", nonce=NONCE))
            case "ok":
                env = _step(env, _result(env))
            case "fail":
                env = _step(env, _result(env, status="failed"))
            case "approve":
                env = _step(env, _approve(env))
            case "destroy":
                env = _step(
                    env, StartDestroy(operation_id="op-destroy", nonce=NONCE, reason="requested")
                )
    assert env.state is state
    return env


def _documented_transitions() -> set[tuple[str, str]]:
    diagram = OVERVIEW.read_text().split("stateDiagram-v2", 1)[1].split("```", 1)[0]
    return {(a, b) for a, b in re.findall(r"^\s*(\w+) --> (\w+)", diagram, re.M) if a != "[*]"}


def test_transition_table_matches_the_architecture_diagram() -> None:
    table = {(a.value, b.value) for a, targets in TRANSITIONS.items() for b in targets}
    assert table == _documented_transitions()


@pytest.mark.parametrize("state", list(S))
def test_every_state_is_reachable(state: EnvironmentState) -> None:
    assert environment_in(state).state is state


EVENTS: dict[str, tuple[EnvironmentState, Any]] = {
    "start_plan": (S.PLANNING, lambda env: StartPlan(operation_id="op-new", nonce=NONCE)),
    "start_destroy": (
        S.DESTROYING,
        lambda env: StartDestroy(operation_id="op-new", nonce=NONCE, reason="expired"),
    ),
    "reject": (S.DESTROYED, lambda env: Reject(actor="bob")),
}


@pytest.mark.parametrize(
    ("event_name", "source"), list(itertools.product(EVENTS, list(S))), ids=str
)
def test_events_succeed_exactly_where_the_table_allows(
    event_name: str, source: EnvironmentState
) -> None:
    target, build = EVENTS[event_name]
    env = environment_in(source)
    allowed = target in TRANSITIONS[source] and not (
        event_name == "reject" and env.resources_may_exist
    )
    if allowed:
        moved = _step(env, build(env))
        assert (moved.state, moved.version) == (target, env.version + 1)
    else:
        with pytest.raises(InvalidTransitionError):
            _step(env, build(env))


@pytest.mark.parametrize("source", [s for s in S if s is not S.AWAITING_APPROVAL])
def test_approval_outside_awaiting_approval_is_rejected(source: EnvironmentState) -> None:
    env = environment_in(source)
    event = Approve(
        operation_id="op-apply",
        nonce=NONCE,
        approver="bob",
        request_revision=1,
        plan_sha256=PLAN_SHA,
    )
    with pytest.raises(InvalidTransitionError):
        _step(env, event)


def test_full_lifecycle_records_plan_approval_outputs_and_cleanup() -> None:
    ready = environment_in(S.READY)
    assert ready.plan is not None and ready.plan.changes == {"create": 12}
    assert ready.approval is not None and ready.approval.approver == "bob"
    assert ready.outputs["endpoint"] == "https://example.test/"
    assert ready.resources_may_exist
    destroyed = environment_in(S.DESTROYED)
    assert destroyed.outputs == {} and not destroyed.resources_may_exist


def test_requester_cannot_approve_own_request() -> None:
    env = environment_in(S.AWAITING_APPROVAL)
    with pytest.raises(SelfApprovalError):
        _step(env, _approve(env, approver="alice"))


def test_approval_binds_to_the_plan_hash() -> None:
    env = environment_in(S.AWAITING_APPROVAL)
    with pytest.raises(ApprovalMismatchError):
        _step(env, _approve(env, plan_sha256="c" * 64))


def test_approval_binds_to_the_request_revision() -> None:
    env = environment_in(S.AWAITING_APPROVAL)
    with pytest.raises(ApprovalMismatchError):
        _step(env, _approve(env, request_revision=2))


def test_approval_expires_after_the_window() -> None:
    env = environment_in(S.AWAITING_APPROVAL)
    late = NOW + timedelta(hours=1, seconds=1)
    with pytest.raises(ApprovalExpiredError):
        apply_event(env, _approve(env), late)
    assert apply_event(env, _approve(env), NOW + timedelta(hours=1)).state is S.PROVISIONING


def test_revising_the_request_invalidates_the_plan() -> None:
    env = environment_in(S.AWAITING_APPROVAL)
    old_plan_sha = PLAN_SHA
    revised = _step(
        env,
        StartPlan(operation_id="op-plan-2", nonce=NONCE, revised_request=_request(size="medium")),
    )
    assert (revised.request_revision, revised.plan, revised.approval) == (2, None, None)
    replanned = _step(revised, _result(revised))
    assert replanned.plan is not None and replanned.plan.request_revision == 2
    with pytest.raises(ApprovalMismatchError):
        _step(replanned, _approve(replanned, request_revision=1, plan_sha256=old_plan_sha))


def test_revision_cannot_change_the_environment_id() -> None:
    env = environment_in(S.AWAITING_APPROVAL)
    other = _request(environment_id="other-0001")
    with pytest.raises(InvalidTransitionError):
        _step(env, StartPlan(operation_id="op-plan-2", nonce=NONCE, revised_request=other))


def test_reject_after_a_failed_apply_requires_destroy() -> None:
    env = environment_in(S.PROVISIONING)
    failed = _step(env, _result(env, status="failed"))
    replanning = _step(failed, StartPlan(operation_id="op-plan-2", nonce=NONCE))
    replanned = _step(replanning, _result(replanning))
    assert replanned.state is S.AWAITING_APPROVAL and replanned.resources_may_exist
    with pytest.raises(InvalidTransitionError):
        _step(replanned, Reject(actor="bob"))


@pytest.mark.parametrize(
    "override",
    [
        {"operation_id": "op-old"},
        {"nonce": "x" * 24},
        {"environment_id": "other-0001"},
        {"phase": "destroy"},
    ],
    ids=["old-operation", "wrong-nonce", "other-environment", "wrong-phase"],
)
def test_results_not_matching_the_current_operation_are_stale(override: dict[str, str]) -> None:
    env = environment_in(S.PLANNING)
    with pytest.raises(StaleResultError):
        _step(env, _result(env, **override))


def test_result_from_a_superseded_operation_is_stale() -> None:
    awaiting = environment_in(S.AWAITING_APPROVAL)
    old_result = _result(environment_in(S.PLANNING))
    replanning = _step(awaiting, StartPlan(operation_id="op-plan-2", nonce="m" * 24))
    with pytest.raises(StaleResultError):
        _step(replanning, old_result)


def test_duplicate_result_is_a_no_op() -> None:
    planning = environment_in(S.PLANNING)
    event = _result(planning)
    once = _step(planning, event)
    assert _step(once, event) is once


def test_conflicting_result_for_a_finished_operation_is_stale() -> None:
    planning = environment_in(S.PLANNING)
    once = _step(planning, _result(planning))
    with pytest.raises(StaleResultError):
        _step(once, _result(planning, status="failed"))


def test_failure_keeps_the_failed_operation_and_inventory() -> None:
    provisioning = environment_in(S.PROVISIONING)
    failed = _step(provisioning, _result(provisioning, status="failed", run_id="77"))
    assert failed.operation is not None
    assert (failed.operation.kind, failed.operation.status, failed.operation.run_id) == (
        "apply",
        OperationStatus.FAILED,
        "77",
    )
    assert failed.resources_may_exist


def _destroy(environment: Environment, operation_id: str) -> Environment:
    return _step(environment, StartDestroy(operation_id=operation_id, nonce=NONCE, reason="retry"))


def test_destroy_attempts_count_consecutive_destroys() -> None:
    destroying = environment_in(S.DESTROYING)
    assert destroying.destroy_attempts == 1
    failed = _step(destroying, _result(destroying, status="failed"))
    again = _destroy(failed, "op-destroy-2")
    assert again.destroy_attempts == 2
    failed_again = _step(again, _result(again, status="failed"))
    assert _destroy(failed_again, "op-destroy-3").destroy_attempts == 3


def test_destroy_attempts_restart_after_another_operation() -> None:
    destroying = environment_in(S.DESTROYING)
    failed = _step(destroying, _result(destroying, status="failed"))
    planning = _step(failed, StartPlan(operation_id="op-plan-2", nonce=NONCE))
    planned = _step(planning, _result(planning, status="failed"))
    assert _destroy(planned, "op-destroy-2").destroy_attempts == 1


def test_plan_result_without_required_outputs_is_rejected() -> None:
    planning = environment_in(S.PLANNING)
    with pytest.raises(ValueError, match="bundle_sha256"):
        _step(planning, _result(planning, outputs={"changes": {}}))


@pytest.mark.parametrize("source", [S.PLANNING, S.PROVISIONING, S.DESTROYING])
def test_operation_failure_fails_the_pending_operation(source: EnvironmentState) -> None:
    env = environment_in(source)
    assert env.operation is not None
    failed = _step(env, OperationFailed(operation_id=env.operation.operation_id, reason="refused"))
    assert failed.state is S.FAILED
    assert failed.operation is not None
    assert (failed.operation.status, failed.operation.error) == (OperationStatus.FAILED, "refused")
    assert failed.resources_may_exist is env.resources_may_exist


def test_operation_failure_for_another_operation_is_stale() -> None:
    env = environment_in(S.PLANNING)
    with pytest.raises(StaleResultError):
        _step(env, OperationFailed(operation_id="op-old", reason="refused"))


def test_operation_failure_after_the_result_is_stale() -> None:
    planning = environment_in(S.PLANNING)
    assert planning.operation is not None
    awaiting = _step(planning, _result(planning))
    with pytest.raises(StaleResultError):
        _step(awaiting, OperationFailed(operation_id=planning.operation.operation_id, reason="x"))
