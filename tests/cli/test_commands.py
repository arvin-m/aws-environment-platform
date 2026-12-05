"""envctl commands against the real API routes, state machine, and audit trail."""

import json
import re
from collections.abc import Callable
from typing import Any

import pytest

from envctl import main
from envplat_backend.store import Store
from envplat_backend.worker import ResultHandler
from envplat_contracts.states import EnvironmentState

PLAN_SHA = "a" * 64
Run = Callable[..., Any]


def _plain(output: str) -> str:
    """Usage errors are boxed and coloured when the runner forces a terminal, as in CI."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", output)
    return " ".join(re.sub(r"[│╭╮╰╯─]", " ", text).split())


def _json(output: str) -> Any:
    return json.loads(output)


def _request(run: Run, user: str = "alice", environment_id: str = "demo-0001", *extra: str) -> Any:
    result = run(user, "request", environment_id, "--json", *extra)
    assert result.exit_code == 0, result.output
    return _json(result.stdout)


def _finish_plan(
    store: Store, clock: Any, environment_id: str = "demo-0001", status: str = "succeeded"
) -> None:
    environment = store.get(environment_id)
    assert environment is not None and environment.operation is not None
    body = {
        "operation_id": environment.operation.operation_id,
        "nonce": environment.operation.nonce,
        "environment_id": environment_id,
        "phase": environment.operation.kind.value,
        "status": status,
        "run_id": "7",
        "run_attempt": "1",
        "outputs": {
            "bundle_sha256": PLAN_SHA,
            "source_sha": "b" * 40,
            "template_version": "1.1.0",
            "changes": {"create": 12},
        }
        if status == "succeeded"
        else {},
    }
    ResultHandler(store, clock).receive(json.dumps(body))


def test_request_starts_a_plan_and_prints_the_request_id(run: Run) -> None:
    result = run("alice", "request", "demo-0001", "--size", "medium", "--hours", "6")
    assert result.exit_code == 0, result.output
    assert "Request ID: req-" in result.stdout
    assert "PLANNING" in result.stdout
    assert "medium" in result.stdout


def test_retried_request_with_the_same_id_returns_the_original(run: Run) -> None:
    first = _request(run, "alice", "demo-0001", "--request-id", "req-retry-1")
    again = _request(run, "alice", "demo-0001", "--request-id", "req-retry-1")
    assert again["operation"]["operation_id"] == first["operation"]["operation_id"]


def test_policy_violations_are_listed(run: Run) -> None:
    result = run("alice", "request", "demo-0001", "--hours", "500")
    assert result.exit_code == 1
    assert "Error (422): the request breaks platform policy:" in result.stderr
    assert "\n  - expiry must be at most" in result.stderr
    assert result.stderr.count("expiry must be at most") == 1


def test_json_output_never_contains_the_nonce(run: Run) -> None:
    created = _request(run)
    assert created["operation"]["kind"] == "plan"
    assert "nonce" not in json.dumps(created)


def test_approver_approves_the_plan_that_was_shown(run: Run, store: Store, clock: Any) -> None:
    _request(run)
    _finish_plan(store, clock)
    result = run("bob", "approve", "demo-0001", input="y\n")
    assert result.exit_code == 0, result.output
    assert PLAN_SHA in result.stdout
    assert "Approve this plan?" in result.stdout
    approved = store.get("demo-0001")
    assert approved is not None and approved.approval is not None
    assert approved.state is EnvironmentState.PROVISIONING
    assert approved.approval.plan_sha256 == PLAN_SHA


def test_declined_confirmation_changes_nothing(run: Run, store: Store, clock: Any) -> None:
    _request(run)
    _finish_plan(store, clock)
    before = store.get("demo-0001")
    result = run("bob", "approve", "demo-0001", input="n\n")
    assert result.exit_code == 1
    assert store.get("demo-0001") == before


def test_request_revised_after_review_is_not_approved(
    run: Run, store: Store, clock: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _request(run)
    _finish_plan(store, clock)

    def owner_revises_then_confirm(prompt: str) -> bool:
        assert run("alice", "plan", "demo-0001", "--size", "medium").exit_code == 0
        _finish_plan(store, clock)
        return True

    monkeypatch.setattr("typer.confirm", owner_revises_then_confirm)
    result = run("bob", "approve", "demo-0001")
    assert result.exit_code == 1
    assert "Error (409)" in result.stderr
    current = store.get("demo-0001")
    assert current is not None and current.state is EnvironmentState.AWAITING_APPROVAL
    assert current.request_revision == 2 and current.approval is None


def test_requester_cannot_approve_their_own_request(run: Run, store: Store, clock: Any) -> None:
    _request(run, "dana")
    _finish_plan(store, clock)
    result = run("dana", "approve", "demo-0001", "--yes")
    assert result.exit_code == 1
    assert "Error (403)" in result.stderr
    assert "cannot approve their own request" in result.stderr


def test_approve_outside_awaiting_approval_explains_the_state(run: Run) -> None:
    _request(run)
    result = run("bob", "approve", "demo-0001", "--yes")
    assert result.exit_code == 1
    assert "nothing to approve: demo-0001 is PLANNING" in result.stderr


@pytest.mark.parametrize("command", ["approve", "destroy"])
def test_json_without_yes_is_a_usage_error(run: Run, command: str) -> None:
    result = run("bob", command, "demo-0001", "--json")
    assert result.exit_code == 2
    assert "--json needs --yes, since there is no prompt to answer" in _plain(result.output)


def test_owner_withdraws_a_request(run: Run, store: Store, clock: Any) -> None:
    _request(run)
    _finish_plan(store, clock)
    result = run("alice", "reject", "demo-0001", "--json")
    assert result.exit_code == 0, result.output
    assert _json(result.stdout)["state"] == "DESTROYED"


def test_destroy_asks_first(run: Run, store: Store, clock: Any) -> None:
    _request(run)
    _finish_plan(store, clock, status="failed")
    declined = run("alice", "destroy", "demo-0001", input="n\n")
    assert declined.exit_code == 1
    current = store.get("demo-0001")
    assert current is not None and current.state is EnvironmentState.FAILED
    accepted = run("alice", "destroy", "demo-0001", "--yes", "--json")
    assert accepted.exit_code == 0, accepted.output
    assert _json(accepted.stdout)["state"] == "DESTROYING"


def test_non_owner_cannot_destroy(run: Run) -> None:
    _request(run)
    result = run("bob", "destroy", "demo-0001", "--yes")
    assert result.exit_code == 1
    assert "Error (403)" in result.stderr


def test_status_and_inspect_show_state_plan_and_audit(run: Run, store: Store, clock: Any) -> None:
    _request(run)
    _finish_plan(store, clock)
    status = run("alice", "status", "demo-0001")
    assert status.exit_code == 0, status.output
    assert "AWAITING_APPROVAL" in status.stdout
    assert "12 create" in status.stdout
    inspected = run("alice", "inspect", "demo-0001", "--json")
    data = _json(inspected.stdout)
    assert data["environment"]["plan"]["bundle_sha256"] == PLAN_SHA
    # The test clock is frozen, so events share a timestamp and their order is not defined.
    assert sorted(e["action"] for e in data["audit"]) == ["plan-result", "request"]
    table = run("alice", "inspect", "demo-0001")
    assert "plan-result" in table.stdout and "pipeline" in table.stdout


def test_list_respects_who_is_asking(run: Run, store: Store, clock: Any) -> None:
    _request(run, "alice", "demo-0001")
    _request(run, "carol", "demo-0002")
    _finish_plan(store, clock, "demo-0001")
    own = _json(run("alice", "list", "--json").stdout)
    everyone = _json(run("bob", "list", "--json").stdout)
    filtered = _json(run("bob", "list", "--state", "planning", "--json").stdout)
    assert [e["environment_id"] for e in own] == ["demo-0001"]
    assert sorted(e["environment_id"] for e in everyone) == ["demo-0001", "demo-0002"]
    assert [e["environment_id"] for e in filtered] == ["demo-0002"]
    assert "demo-0002" in run("bob", "list").stdout


def test_operator_switches_provisioning(run: Run) -> None:
    denied = run("alice", "admin", "provisioning", "off")
    assert denied.exit_code == 1 and "Error (403)" in denied.stderr
    switched = run("olga", "admin", "provisioning", "off")
    assert switched.exit_code == 0 and "Provisioning off." in switched.stdout
    blocked = run("alice", "request", "demo-0001")
    assert blocked.exit_code == 1
    assert "provisioning is disabled" in blocked.stderr


def test_wait_returns_when_the_operation_finishes(
    run: Run, store: Store, clock: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []

    def plan_finishes(seconds: float) -> None:
        sleeps.append(seconds)
        _finish_plan(store, clock)

    monkeypatch.setattr(main, "pause", plan_finishes)
    result = run("alice", "request", "demo-0001", "--wait", "--json")
    assert result.exit_code == 0, result.output
    assert _json(result.stdout)["state"] == "AWAITING_APPROVAL"
    assert sleeps == [main.POLL_SECONDS]


def test_wait_exits_non_zero_when_the_operation_fails(
    run: Run, store: Store, clock: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "pause", lambda _: _finish_plan(store, clock, status="failed"))
    result = run("alice", "request", "demo-0001", "--wait", "--json")
    assert result.exit_code == 1
    assert _json(result.stdout)["state"] == "FAILED"


def test_signed_out_user_is_told_to_log_in(run: Run) -> None:
    result = run(None, "status", "demo-0001")
    assert result.exit_code == 1
    assert "run `envctl login`" in result.stderr


def test_missing_settings_name_the_variables(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ENVCTL_API_URL")
    result = run("alice", "status", "demo-0001")
    assert result.exit_code == 1
    assert "ENVCTL_API_URL" in result.stderr


def test_whoami_reads_the_cached_token(run: Run) -> None:
    result = run("dana", "whoami", "--json")
    assert _json(result.stdout)["groups"] == ["requester", "approver"]


def test_drift_check_is_requested_and_shown(run: Run, store: Store, clock: Any) -> None:
    _request(run)
    _finish_plan(store, clock)
    assert run("bob", "approve", "demo-0001", "--yes", "--json").exit_code == 0
    _finish_plan(store, clock)
    result = run("alice", "drift-check", "demo-0001")
    assert result.exit_code == 0, result.output
    assert "check requested at 2026-11-20 12:00:00" in result.stdout
    requested = store.get("demo-0001")
    assert requested is not None and requested.drift_requested_at is not None


def test_drift_check_outside_ready_explains_the_state(run: Run) -> None:
    _request(run)
    result = run("alice", "drift-check", "demo-0001")
    assert result.exit_code == 1
    assert "Error (409)" in result.stderr and "cannot check drift in PLANNING" in result.stderr
