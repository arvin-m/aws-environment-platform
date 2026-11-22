"""Reliability scenarios run through every component, each with its failure injected."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
from harness import ALICE, OLGA, Platform

from envplat_backend.github import GitHubError
from envplat_backend.reconciler import (
    MAX_DESTROY_ATTEMPTS,
    RESULT_GRACE,
    RETRY_DESTROY_AFTER,
    STUCK_AFTER,
)
from envplat_backend.store import Store
from envplat_backend.worker import ResultHandler
from envplat_contracts.states import EnvironmentState, OperationKind, OperationStatus

S = EnvironmentState


def _request_body(**overrides: Any) -> dict[str, Any]:
    body = {
        "environment_id": "demo-0001",
        "request_id": "req-0001",
        "template": "orders-api",
        "template_version": "1.1.0",
        "size": "small",
        "expires_at": "2026-11-20T16:00:00Z",
    }
    return body | overrides


def test_repeated_request_returns_the_existing_environment(
    platform: Platform, as_user: Callable[[str], TestClient]
) -> None:
    first = as_user("alice").post("/environments", json=_request_body())
    again = as_user("alice").post("/environments", json=_request_body())
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["operation"] == first.json()["operation"]
    assert platform.deliver() == "dispatched"
    assert platform.deliver() == "already-dispatched"
    assert len(platform.github.runs) == 1


def test_dispatch_that_times_out_after_starting_finds_the_run(platform: Platform) -> None:
    platform.request()
    platform.github.timeouts = 1
    with pytest.raises(GitHubError):
        platform.deliver()
    assert platform.environment().state is S.PLANNING
    assert platform.deliver() == "found"
    assert len(platform.github.runs) == 1
    platform.finish_run()
    assert platform.environment().state is S.AWAITING_APPROVAL


def test_lost_apply_result_is_repaired_with_its_outputs(platform: Platform) -> None:
    platform.provisioning()
    platform.finish_run(report=False)
    assert platform.environment().state is S.PROVISIONING
    platform.clock.now += RESULT_GRACE
    assert platform.reconciler().run() == {"restored": 1}
    ready = platform.environment()
    assert ready.state is S.READY
    assert ready.outputs["inventory"] == {"table": "orders"}


def test_worker_that_stops_after_dispatching_is_continued_by_the_next(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    platform.request()

    def crash(*args: Any) -> None:
        raise ClientError({"Error": {"Code": "ServiceUnavailable"}}, "TransactWriteItems")

    with monkeypatch.context() as patch:
        patch.setattr(Store, "record_dispatch", crash)
        with pytest.raises(ClientError):
            platform.deliver()
    assert platform.deliver() == "found"
    assert len(platform.github.runs) == 1
    platform.finish_run()
    assert platform.environment().state is S.AWAITING_APPROVAL


def test_work_lost_before_any_worker_saw_it_is_redriven(platform: Platform) -> None:
    platform.request()
    platform.clock.now += STUCK_AFTER
    assert platform.reconciler().run() == {"redriven": 1}
    assert platform.deliver_queued() == ["dispatched"]
    platform.finish_run()
    assert platform.environment().state is S.AWAITING_APPROVAL


def test_failed_apply_keeps_its_inventory_and_is_cleaned_up_by_destroy(
    platform: Platform,
) -> None:
    platform.provisioning()
    platform.finish_run(status="failed")
    failed = platform.environment()
    assert failed.state is S.FAILED and failed.resources_may_exist
    assert failed.operation is not None and failed.operation.kind is OperationKind.APPLY
    with pytest.raises(Exception, match="destroy instead of rejecting"):
        platform.service.reject(ALICE, "demo-0001")
    assert ("sub-alice", "reject", "refused") in platform.actions()
    platform.service.destroy(ALICE, "demo-0001")
    platform.deliver()
    platform.finish_run()
    destroyed = platform.environment()
    assert destroyed.state is S.DESTROYED and not destroyed.resources_may_exist


def test_failed_cleanup_is_retried_then_left_visible_for_an_operator(
    platform: Platform,
) -> None:
    platform.ready()
    platform.service.destroy(ALICE, "demo-0001")
    platform.deliver()
    platform.finish_run(status="failed")
    for _ in range(MAX_DESTROY_ATTEMPTS - 1):
        platform.clock.now += RETRY_DESTROY_AFTER
        assert platform.reconciler().run() == {"retried": 1}
        platform.deliver()
        platform.finish_run(status="failed")
    platform.clock.now += RETRY_DESTROY_AFTER
    assert platform.reconciler().run() == {"needs_attention": 1}
    stuck = platform.environment()
    assert stuck.state is S.FAILED and stuck.resources_may_exist
    assert stuck.destroy_attempts == MAX_DESTROY_ATTEMPTS
    assert len(platform.github.runs) == 2 + MAX_DESTROY_ATTEMPTS
    platform.service.destroy(OLGA, "demo-0001")
    platform.deliver()
    platform.finish_run()
    assert platform.environment().state is S.DESTROYED


def test_expiry_during_a_deployment_waits_then_cleans_up(platform: Platform) -> None:
    platform.provisioning(hours=1)
    platform.clock.now += timedelta(hours=2)
    assert platform.reconciler().run() == {}
    assert platform.environment().state is S.PROVISIONING
    platform.finish_run()
    assert platform.environment().state is S.READY
    assert platform.reconciler().run() == {"expired": 1}
    platform.deliver()
    platform.finish_run()
    assert platform.environment().state is S.DESTROYED


@pytest.mark.parametrize(
    "overrides",
    [{"template": "ec2-fleet"}, {"template_version": "9.9.9"}, {"size": "large"}],
)
def test_request_for_unallowed_resources_is_refused_and_recorded(
    platform: Platform, as_user: Callable[[str], TestClient], overrides: dict[str, str]
) -> None:
    response = as_user("alice").post("/environments", json=_request_body(**overrides))
    assert response.status_code == 422
    assert platform.store.get("demo-0001") is None
    assert platform.actions() == [("sub-alice", "request", "refused")]
    assert platform.github.runs == []


def test_old_result_arriving_after_a_newer_operation_is_refused(platform: Platform) -> None:
    platform.request()
    platform.deliver()
    plan_result = platform.finish_run()
    platform.service.plan(ALICE, "demo-0001")
    replanning = platform.environment()
    assert ResultHandler(platform.store, platform.clock).receive(plan_result) == "refused"
    assert platform.environment() == replanning
    assert ("pipeline", "plan-result", "refused") in platform.actions()
    operation = replanning.operation
    assert operation is not None and operation.status is OperationStatus.PENDING
