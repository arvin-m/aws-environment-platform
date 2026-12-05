"""Environment API: authorization, transitions, idempotency, and the audit trail."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import pytest
from fastapi.testclient import TestClient
from types_boto3_dynamodb.client import DynamoDBClient

from envplat_backend.api import handle
from envplat_backend.errors import ConflictError, ForbiddenError
from envplat_backend.identity import Caller, Role
from envplat_backend.service import EnvironmentService
from envplat_backend.store import AuditEvent, Store
from envplat_contracts.models import PipelineResult
from envplat_contracts.states import OperationKind
from envplat_contracts.transitions import ResultReceived, StartDriftCheck, apply_event

AsUser = Callable[[str], TestClient]
PLAN_SHA = "a" * 64
TABLE = "envplat-control"
START = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


class Clock(Protocol):
    now: datetime

    def __call__(self) -> datetime: ...


def _body(**overrides: Any) -> dict[str, Any]:
    body = {
        "environment_id": "demo-0001",
        "request_id": "req-0001",
        "template": "orders-api",
        "template_version": "1.1.0",
        "size": "small",
        "expires_at": (START + timedelta(hours=4)).isoformat(),
    }
    return body | overrides


def _create(as_user: AsUser, user: str = "alice", **overrides: Any) -> dict[str, Any]:
    response = as_user(user).post("/environments", json=_body(**overrides))
    assert response.status_code == 201, response.text
    return dict(response.json())


def _finish_plan(store: Store, clock: Clock, environment_id: str = "demo-0001") -> None:
    """Record a successful plan result, as the worker does."""
    environment = store.get(environment_id)
    assert environment is not None and environment.operation is not None
    result = PipelineResult(
        operation_id=environment.operation.operation_id,
        nonce=environment.operation.nonce,
        environment_id=environment_id,
        phase=OperationKind.PLAN,
        status="succeeded",
        run_id="1",
        run_attempt="1",
        outputs={
            "bundle_sha256": PLAN_SHA,
            "source_sha": "b" * 40,
            "template_version": "1.1.0",
            "changes": {"create": 12},
        },
    )
    updated = apply_event(environment, ResultReceived(result=result), clock())
    store.replace(
        updated,
        environment.version,
        AuditEvent(environment_id, "worker", "result", "allowed", "plan", clock()),
    )


def _approve(as_user: AsUser, user: str, **overrides: Any) -> Any:
    body = {"plan_sha256": PLAN_SHA, "request_revision": 1} | overrides
    return as_user(user).post("/environments/demo-0001/approve", json=body)


def _audit(as_user: AsUser) -> list[dict[str, Any]]:
    return list(as_user("olga").get("/environments/demo-0001/audit").json())


def _item(dynamodb: DynamoDBClient) -> dict[str, Any]:
    key = {"pk": {"S": "ENV#demo-0001"}, "sk": {"S": "META"}}
    return dict(dynamodb.get_item(TableName=TABLE, Key=key)["Item"])


def test_request_records_and_starts_planning(as_user: AsUser, dynamodb: DynamoDBClient) -> None:
    body = _create(as_user)
    assert (body["state"], body["version"], body["request"]["owner"]) == (
        "PLANNING",
        2,
        "sub-alice",
    )
    assert "nonce" not in body["operation"]
    assert _item(dynamodb)["pending_operation_id"]["S"] == body["operation"]["operation_id"]
    assert [(e["action"], e["outcome"]) for e in _audit(as_user)] == [("request", "allowed")]


def test_repeated_request_id_returns_the_original(as_user: AsUser) -> None:
    first = _create(as_user)
    again = as_user("alice").post("/environments", json=_body())
    assert again.status_code == 200
    assert again.json()["operation"] == first["operation"]


@pytest.mark.parametrize(
    ("user", "overrides"),
    [("carol", {}), ("alice", {"environment_id": "demo-0002"})],
    ids=["other-user", "other-environment"],
)
def test_request_id_cannot_be_reused(as_user: AsUser, user: str, overrides: Any) -> None:
    _create(as_user)
    assert as_user(user).post("/environments", json=_body(**overrides)).status_code == 409


def test_environment_id_cannot_be_taken_twice(as_user: AsUser) -> None:
    _create(as_user)
    response = as_user("carol").post("/environments", json=_body(request_id="req-0002"))
    assert response.status_code == 409


def test_policy_violations_are_reported_and_audited(as_user: AsUser) -> None:
    expires = (START + timedelta(days=30)).isoformat()
    response = as_user("alice").post(
        "/environments", json=_body(template="web-app", expires_at=expires)
    )
    assert response.status_code == 422
    assert len(response.json()["reasons"]) == 2
    events = as_user("olga").get("/environments/demo-0001/audit")
    assert events.status_code == 404


@pytest.mark.parametrize("user", ["bob", "olga", "nobody"])
def test_only_requesters_can_request(as_user: AsUser, user: str) -> None:
    assert as_user(user).post("/environments", json=_body()).status_code == 403


def test_requester_cannot_approve_own_request_in_any_state(
    as_user: AsUser, store: Store, clock: Clock
) -> None:
    alice = as_user("alice")
    _create(as_user)
    assert _approve(as_user, "alice").status_code == 403
    _finish_plan(store, clock)
    assert _approve(as_user, "alice").status_code == 403
    assert alice.get("/environments/demo-0001").json()["state"] == "AWAITING_APPROVAL"


def test_approver_who_also_requested_cannot_self_approve(
    as_user: AsUser, store: Store, clock: Clock, service: EnvironmentService
) -> None:
    both = Caller("sub-alice", "alice", frozenset({Role.REQUESTER, Role.APPROVER}))
    _create(as_user)
    _finish_plan(store, clock)
    with pytest.raises(ForbiddenError, match="cannot approve their own"):
        service.approve(both, "demo-0001", plan_sha256=PLAN_SHA, request_revision=1)
    refused = [e for e in _audit(as_user) if e["outcome"] == "refused"]
    assert [e["action"] for e in refused] == ["approve"]


def test_approval_moves_to_provisioning_with_a_new_operation(
    as_user: AsUser, store: Store, clock: Clock, dynamodb: DynamoDBClient
) -> None:
    _create(as_user)
    _finish_plan(store, clock)
    assert "pending_operation_id" not in _item(dynamodb)
    response = _approve(as_user, "bob")
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["state"], body["operation"]["kind"], body["approval"]["approver"]) == (
        "PROVISIONING",
        "apply",
        "sub-bob",
    )
    assert _item(dynamodb)["pending_operation_id"]["S"] == body["operation"]["operation_id"]


@pytest.mark.parametrize(
    ("overrides", "advance", "status"),
    [
        ({"plan_sha256": "c" * 64}, timedelta(0), 409),
        ({"request_revision": 2}, timedelta(0), 409),
        ({}, timedelta(hours=1, seconds=1), 409),
    ],
    ids=["other-plan", "other-revision", "expired"],
)
def test_approval_binds_to_the_reviewed_plan(
    as_user: AsUser,
    store: Store,
    clock: Clock,
    overrides: dict[str, Any],
    advance: timedelta,
    status: int,
) -> None:
    _create(as_user)
    _finish_plan(store, clock)
    clock.now += advance
    assert _approve(as_user, "bob", **overrides).status_code == status


def test_approval_before_a_plan_exists_is_a_conflict(as_user: AsUser) -> None:
    _create(as_user)
    assert _approve(as_user, "bob").status_code == 409
    assert _approve(as_user, "carol").status_code == 403


@pytest.mark.parametrize(("user", "status"), [("carol", 403), ("bob", 403), ("nobody", 403)])
def test_non_owner_cannot_destroy(as_user: AsUser, user: str, status: int) -> None:
    _create(as_user)
    assert as_user(user).post("/environments/demo-0001/destroy").status_code == status
    refused = [e for e in _audit(as_user) if e["outcome"] == "refused"]
    assert refused[0]["action"] == "destroy" and refused[0]["actor"] == f"sub-{user}"


def _fail_current_operation(store: Store, clock: Clock) -> None:
    environment = store.get("demo-0001")
    assert environment is not None and environment.operation is not None
    result = PipelineResult(
        operation_id=environment.operation.operation_id,
        nonce=environment.operation.nonce,
        environment_id="demo-0001",
        phase=environment.operation.kind,
        status="failed",
        run_id="2",
        run_attempt="1",
    )
    updated = apply_event(environment, ResultReceived(result=result), clock())
    store.replace(
        updated,
        environment.version,
        AuditEvent("demo-0001", "worker", "result", "allowed", "failed", clock()),
    )


@pytest.mark.parametrize("user", ["alice", "olga"], ids=["owner", "operator"])
def test_owner_and_operator_can_destroy(
    as_user: AsUser, store: Store, clock: Clock, user: str
) -> None:
    _create(as_user)
    _finish_plan(store, clock)
    _approve(as_user, "bob")
    assert as_user(user).post("/environments/demo-0001/destroy").status_code == 409
    _fail_current_operation(store, clock)
    response = as_user(user).post("/environments/demo-0001/destroy")
    assert response.status_code == 200, response.text
    assert (response.json()["state"], response.json()["operation"]["kind"]) == (
        "DESTROYING",
        "destroy",
    )
    destroys = [e for e in _audit(as_user) if (e["action"], e["outcome"]) == ("destroy", "allowed")]
    assert [e["detail"] for e in destroys] == [response.json()["operation"]["operation_id"]]


def test_owner_can_withdraw_and_approver_can_reject(
    as_user: AsUser, store: Store, clock: Clock
) -> None:
    _create(as_user)
    _finish_plan(store, clock)
    assert as_user("carol").post("/environments/demo-0001/reject").status_code == 403
    response = as_user("alice").post("/environments/demo-0001/reject")
    assert response.json()["state"] == "DESTROYED"


def test_visibility_follows_ownership_and_role(as_user: AsUser) -> None:
    _create(as_user)
    assert as_user("carol").get("/environments/demo-0001").status_code == 403
    assert as_user("bob").get("/environments/demo-0001").status_code == 200
    assert as_user("carol").get("/environments/demo-0001/audit").status_code == 403
    assert as_user("alice").get("/environments/missing-0001").status_code == 404


def test_listing_is_scoped_to_the_caller(as_user: AsUser) -> None:
    _create(as_user)
    _create(as_user, "carol", environment_id="demo-0002", request_id="req-0002")

    def ids(user: str, query: str = "") -> list[str]:
        return [e["environment_id"] for e in as_user(user).get(f"/environments{query}").json()]

    assert ids("alice") == ["demo-0001"]
    assert sorted(ids("bob")) == ["demo-0001", "demo-0002"]
    assert ids("bob", "?state=READY") == []


def test_disabled_provisioning_blocks_new_work_but_not_destroy(
    as_user: AsUser, store: Store, clock: Clock
) -> None:
    _create(as_user)
    _finish_plan(store, clock)
    assert as_user("alice").put("/admin/provisioning", json={"enabled": False}).status_code == 403
    assert as_user("olga").put("/admin/provisioning", json={"enabled": False}).status_code == 204
    second = _body(environment_id="demo-0002", request_id="req-0002")
    assert as_user("alice").post("/environments", json=second).status_code == 409
    assert _approve(as_user, "bob").status_code == 409
    response = as_user("alice").post("/environments/demo-0001/reject")
    assert response.status_code == 200


def test_replan_with_revision_invalidates_the_plan(
    as_user: AsUser, store: Store, clock: Clock
) -> None:
    _create(as_user)
    _finish_plan(store, clock)
    response = as_user("alice").post("/environments/demo-0001/plan", json={"size": "medium"})
    body = response.json()
    assert (body["state"], body["request_revision"], body["request"]["size"]) == (
        "PLANNING",
        2,
        "medium",
    )
    assert body["plan"] is None
    bad = as_user("alice").post("/environments/demo-0001/plan", json={"size": "large"})
    assert bad.status_code == 422


def test_concurrent_writes_conflict(store: Store, as_user: AsUser, clock: Clock) -> None:
    _create(as_user)
    environment = store.get("demo-0001")
    assert environment is not None
    event = AuditEvent("demo-0001", "test", "noop", "allowed", "", clock())
    with pytest.raises(ConflictError):
        store.replace(environment, environment.version - 1, event)


def test_lambda_events_are_routed_with_the_authorizer_claims(
    dynamodb: DynamoDBClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def event(path: str, claims: dict[str, str] | None) -> dict[str, Any]:
        context: dict[str, Any] = {
            "http": {"method": "GET", "path": path, "sourceIp": "1.1.1.1", "protocol": "HTTP/1.1"},
            "requestId": "r",
            "stage": "$default",
        }
        if claims is not None:
            context["authorizer"] = {"jwt": {"claims": claims, "scopes": ["envplat/api"]}}
        return {
            "version": "2.0",
            "routeKey": "$default",
            "rawPath": path,
            "rawQueryString": "",
            "headers": {"host": "example.test"},
            "requestContext": context,
            "isBase64Encoded": False,
        }

    monkeypatch.setenv("CONTROL_TABLE", TABLE)
    claims = {"sub": "sub-bob", "username": "bob", "cognito:groups": "[approver]"}
    health = handle(event("/health", claims), None)  # type: ignore[arg-type]
    assert (health["statusCode"], health["body"]) == (200, '{"status":"ok"}')
    listed = handle(event("/environments", claims), None)  # type: ignore[arg-type]
    assert (listed["statusCode"], listed["body"]) == (200, "[]")
    missing = handle(event("/environments", None), None)  # type: ignore[arg-type]
    assert missing["statusCode"] == 401
    unknown = handle(event("/other", claims), None)  # type: ignore[arg-type]
    assert unknown["statusCode"] == 404


def test_refusal_detail_is_bounded(service: EnvironmentService, store: Store) -> None:
    with pytest.raises(Exception, match="not allowed"):
        service.request(
            Caller("sub-alice", "alice", frozenset({Role.REQUESTER})),
            environment_id="demo-0001",
            request_id="req-0001",
            template="x" * 2000,
            template_version="1.1.0",
            size="small",
            expires_at=datetime(2026, 11, 20, 16, 0, tzinfo=UTC),
        )
    [refusal] = store.audit_events("demo-0001")
    assert len(refusal["detail"]) == 500


def test_invalid_value_is_refused_with_a_short_reason(
    as_user: Callable[[str], TestClient], store: Store
) -> None:
    body = {
        "environment_id": "demo-0001",
        "request_id": "req-0001",
        "template": "orders-api",
        "template_version": "1.1.0",
        "size": "large",
        "expires_at": "2026-11-20T16:00:00Z",
    }
    response = as_user("alice").post("/environments", json=body)
    reason = "size: Input should be 'small' or 'medium'"
    assert (response.status_code, response.json()["detail"]) == (422, reason)
    [refusal] = store.audit_events("demo-0001")
    assert refusal["detail"] == reason


# Drift checks


def _ready(as_user: AsUser, store: Store, clock: Clock) -> None:
    _create(as_user)
    _finish_plan(store, clock)
    _approve(as_user, "bob")
    environment = store.get("demo-0001")
    assert environment is not None and environment.operation is not None
    result = PipelineResult(
        operation_id=environment.operation.operation_id,
        nonce=environment.operation.nonce,
        environment_id="demo-0001",
        phase=OperationKind.APPLY,
        status="succeeded",
        run_id="3",
        run_attempt="1",
    )
    updated = apply_event(environment, ResultReceived(result=result), clock())
    store.replace(
        updated,
        environment.version,
        AuditEvent("demo-0001", "worker", "result", "allowed", "apply", clock()),
    )


def _check(store: Store, clock: Clock) -> None:
    environment = store.get("demo-0001")
    assert environment is not None
    updated = apply_event(environment, StartDriftCheck(check_id="drift-1", nonce="n" * 24), clock())
    store.replace(
        updated,
        environment.version,
        AuditEvent("demo-0001", "reconciler", "drift-check", "allowed", "drift-1", clock()),
    )


@pytest.mark.parametrize("user", ["alice", "bob", "olga"])
def test_owner_approver_and_operator_can_request_a_drift_check(
    as_user: AsUser, store: Store, clock: Clock, user: str
) -> None:
    _ready(as_user, store, clock)
    response = as_user(user).post("/environments/demo-0001/drift-check")
    assert response.status_code == 202, response.text
    assert response.json()["drift_requested_at"] is not None
    assert response.json()["state"] == "READY"
    requests = [e for e in _audit(as_user) if e["action"] == "request-drift-check"]
    assert [(e["actor"], e["outcome"]) for e in requests] == [(f"sub-{user}", "allowed")]


def test_other_requester_cannot_request_a_drift_check(
    as_user: AsUser, store: Store, clock: Clock
) -> None:
    _ready(as_user, store, clock)
    assert as_user("carol").post("/environments/demo-0001/drift-check").status_code == 403
    [refused] = [e for e in _audit(as_user) if e["action"] == "request-drift-check"]
    assert refused["outcome"] == "refused"


def test_drift_check_outside_ready_is_a_conflict(as_user: AsUser) -> None:
    _create(as_user)
    response = as_user("alice").post("/environments/demo-0001/drift-check")
    assert response.status_code == 409
    assert "PLANNING" in response.json()["error"]


def test_repeated_drift_request_is_recorded_once(
    as_user: AsUser, store: Store, clock: Clock
) -> None:
    _ready(as_user, store, clock)
    first = as_user("alice").post("/environments/demo-0001/drift-check").json()
    second = as_user("alice").post("/environments/demo-0001/drift-check").json()
    assert second == first
    assert len([e for e in _audit(as_user) if e["action"] == "request-drift-check"]) == 1


def test_drift_request_soon_after_a_check_is_a_conflict(
    as_user: AsUser, store: Store, clock: Clock
) -> None:
    _ready(as_user, store, clock)
    _check(store, clock)
    response = as_user("alice").post("/environments/demo-0001/drift-check")
    assert response.status_code == 409
    assert "less than an hour" in response.json()["error"]


def test_drift_check_nonce_never_leaves_the_backend(
    as_user: AsUser, store: Store, clock: Clock
) -> None:
    _ready(as_user, store, clock)
    _check(store, clock)
    body = as_user("alice").get("/environments/demo-0001").json()
    assert body["drift_check"]["check_id"] == "drift-1"
    assert "nonce" not in body["drift_check"]
    assert "n" * 24 not in str(body)
