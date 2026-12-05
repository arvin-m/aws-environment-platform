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
    DriftResult,
    Environment,
    EnvironmentRequest,
    PipelineResult,
    new_environment,
)
from envplat_contracts.states import TRANSITIONS, EnvironmentState, OperationStatus
from envplat_contracts.transitions import (
    DRIFT_REQUEST_INTERVAL,
    Approve,
    DriftReceived,
    Event,
    OperationFailed,
    Reject,
    RequestDriftCheck,
    ResultReceived,
    StartDestroy,
    StartDriftCheck,
    StartPlan,
    apply_event,
    drift_pending,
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


# Drift


DRIFTED = [{"address": "aws_dynamodb_table.orders", "actions": ["update"]}]


def _checking(check_id: str = "drift-1") -> Environment:
    return _step(environment_in(S.READY), StartDriftCheck(check_id=check_id, nonce=NONCE))


def _drift(environment: Environment, status: str = "succeeded", **overrides: Any) -> DriftReceived:
    assert environment.drift_check is not None
    fields: dict[str, Any] = {
        "operation_id": environment.drift_check.check_id,
        "nonce": environment.drift_check.nonce,
        "environment_id": environment.environment_id,
        "phase": "drift",
        "status": status,
        "run_id": "5",
        "run_attempt": "1",
        "outputs": {"resources": DRIFTED} if status == "succeeded" else {},
    }
    return DriftReceived(result=DriftResult(**(fields | overrides)))


def test_drift_report_is_recorded_without_changing_the_lifecycle() -> None:
    checking = _checking()
    assert drift_pending(checking)
    reported = _step(checking, _drift(checking))
    assert not drift_pending(reported)
    assert reported.drift is not None and reported.drift.drifted
    assert [r.address for r in reported.drift.resources] == ["aws_dynamodb_table.orders"]
    assert reported.state is S.READY
    assert (reported.operation, reported.plan, reported.outputs) == (
        checking.operation,
        checking.plan,
        checking.outputs,
    )
    assert reported.version == checking.version + 1


def test_untouched_environment_reports_no_drift() -> None:
    checking = _checking()
    reported = _step(checking, _drift(checking, outputs={"resources": []}))
    assert reported.drift is not None and reported.drift.status == "succeeded"
    assert not reported.drift.drifted


def test_failed_check_is_reported_as_failed_not_as_clean() -> None:
    checking = _checking()
    reported = _step(checking, _drift(checking, status="failed"))
    assert reported.drift is not None
    assert (reported.drift.status, reported.drift.drifted) == ("failed", False)
    assert reported.drift.error == "run 5 failed"


@pytest.mark.parametrize(
    "override",
    [{"nonce": "x" * 24}, {"operation_id": "drift-other"}, {"environment_id": "other-env"}],
    ids=["nonce", "check", "environment"],
)
def test_forged_drift_report_is_stale(override: dict[str, str]) -> None:
    checking = _checking()
    with pytest.raises(StaleResultError):
        _step(checking, _drift(checking, **override))


def test_report_from_a_replaced_check_is_stale() -> None:
    first = _checking("drift-1")
    old = _drift(first)
    second = _step(first, StartDriftCheck(check_id="drift-2", nonce=NONCE))
    with pytest.raises(StaleResultError):
        _step(second, old)


def test_replayed_drift_report_changes_nothing() -> None:
    checking = _checking()
    report = _drift(checking)
    reported = _step(checking, report)
    assert _step(reported, report) is reported
    with pytest.raises(StaleResultError, match="already finished"):
        _step(reported, _drift(checking, status="failed"))


def test_drift_report_after_a_destroy_started_is_stale() -> None:
    checking = _checking()
    report = _drift(checking)
    destroying = _step(
        checking, StartDestroy(operation_id="op-destroy", nonce=NONCE, reason="requested")
    )
    assert destroying.drift_check is None
    with pytest.raises(StaleResultError):
        _step(destroying, report)


def test_destroy_keeps_the_last_finished_report() -> None:
    checking = _checking()
    reported = _step(checking, _drift(checking))
    destroying = _step(
        reported, StartDestroy(operation_id="op-destroy", nonce=NONCE, reason="requested")
    )
    assert destroying.drift == reported.drift


@pytest.mark.parametrize("source", [s for s in S if s is not S.READY])
def test_drift_checks_run_only_on_ready_environments(source: EnvironmentState) -> None:
    env = environment_in(source)
    with pytest.raises(InvalidTransitionError):
        _step(env, StartDriftCheck(check_id="drift-1", nonce=NONCE))
    with pytest.raises(InvalidTransitionError):
        _step(env, RequestDriftCheck())


def test_drift_request_is_refused_soon_after_a_check() -> None:
    checking = _checking()
    with pytest.raises(InvalidTransitionError, match="less than an hour"):
        _step(checking, RequestDriftCheck())
    later = apply_event(checking, RequestDriftCheck(), NOW + DRIFT_REQUEST_INTERVAL)
    assert later.drift_requested_at == NOW + DRIFT_REQUEST_INTERVAL


def test_repeated_drift_request_changes_nothing_and_a_start_clears_it() -> None:
    requested = _step(environment_in(S.READY), RequestDriftCheck())
    assert requested.drift_requested_at == NOW
    assert _step(requested, RequestDriftCheck()) is requested
    started = _step(requested, StartDriftCheck(check_id="drift-1", nonce=NONCE))
    assert started.drift_requested_at is None


def test_drift_outputs_are_bounded() -> None:
    checking = _checking()
    many = [{"address": f"aws_s3_bucket.b{i}", "actions": ["update"]} for i in range(101)]
    with pytest.raises(ValueError, match="resources"):
        _step(checking, _drift(checking, outputs={"resources": many}))
