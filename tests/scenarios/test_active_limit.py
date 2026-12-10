"""Active environment limits: who holds a place, when it is released, and races for the last one."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from harness import ALICE, BOB, Platform

from envplat_backend.errors import ConflictError
from envplat_backend.identity import Caller, Role
from envplat_backend.service import EnvironmentService
from envplat_backend.store import AuditEvent, Store
from envplat_contracts.errors import PolicyViolationError
from envplat_contracts.models import Environment
from envplat_contracts.policy import Policy
from envplat_contracts.states import EnvironmentState

CAROL = Caller("sub-carol", "carol", frozenset({Role.REQUESTER}))
OWNER_FULL = "limit of 2 active environments per owner reached"
PLATFORM_FULL = "limit of 3 active environments on the platform reached"


@pytest.fixture
def service(store: Store, clock: Any) -> EnvironmentService:
    return EnvironmentService(store, clock, Policy(max_active_per_owner=2, max_active=3))


def _request(platform: Platform, caller: Caller, environment_id: str) -> Environment:
    environment, _ = platform.service.request(
        caller,
        environment_id=environment_id,
        request_id=f"req-{environment_id}",
        template="orders-api",
        template_version="1.1.0",
        size="small",
        expires_at=platform.clock() + timedelta(hours=4),
    )
    return environment


def _held(platform: Platform, name: str) -> set[str]:
    key = {"pk": {"S": f"ACTIVE#{name}"}, "sk": {"S": "ACTIVE"}}
    item = platform.store._client.get_item(TableName=platform.store._table, Key=key).get("Item", {})
    return set(item.get("environment_ids", {}).get("SS", []))


def test_owner_limit_refuses_and_audits(platform: Platform) -> None:
    _request(platform, ALICE, "demo-0001")
    _request(platform, ALICE, "demo-0002")
    with pytest.raises(PolicyViolationError) as caught:
        _request(platform, ALICE, "demo-0003")
    assert caught.value.reasons == [OWNER_FULL]
    assert platform.store.get("demo-0003") is None
    [event] = platform.store.audit_events("demo-0003")
    assert (event["action"], event["outcome"], event["detail"]) == (
        "request",
        "refused",
        OWNER_FULL,
    )
    _request(platform, CAROL, "demo-0004")


def test_platform_limit_applies_across_owners(platform: Platform) -> None:
    _request(platform, ALICE, "demo-0001")
    _request(platform, ALICE, "demo-0002")
    _request(platform, CAROL, "demo-0003")
    with pytest.raises(PolicyViolationError) as caught:
        _request(platform, CAROL, "demo-0004")
    assert caught.value.reasons == [PLATFORM_FULL]
    with pytest.raises(PolicyViolationError) as caught:
        _request(platform, ALICE, "demo-0005")
    assert caught.value.reasons == [OWNER_FULL, PLATFORM_FULL]


def test_refused_request_id_can_be_used_again(platform: Platform) -> None:
    _request(platform, ALICE, "demo-0001")
    _request(platform, ALICE, "demo-0002")
    with pytest.raises(PolicyViolationError):
        _request(platform, ALICE, "demo-0003")
    platform.deliver("demo-0001")
    platform.finish_run("demo-0001")
    platform.service.reject(BOB, "demo-0001")
    _request(platform, ALICE, "demo-0003")


def _reject(platform: Platform) -> None:
    platform.request()
    platform.deliver()
    platform.finish_run()
    platform.service.reject(BOB, "demo-0001")


def _expire_before_approval(platform: Platform) -> None:
    platform.request()
    platform.deliver()
    platform.finish_run()
    platform.clock.now += timedelta(hours=5)
    platform.reconciler().run()


def _destroy(platform: Platform) -> None:
    platform.ready()
    platform.service.destroy(ALICE, "demo-0001")
    assert _held(platform, "PLATFORM") == {"demo-0001"}
    platform.deliver()
    platform.finish_run()


def _repair_a_lost_destroy_result(platform: Platform) -> None:
    platform.ready()
    platform.service.destroy(ALICE, "demo-0001")
    platform.deliver()
    platform.finish_run(report=False)
    platform.clock.now += timedelta(minutes=30)
    platform.reconciler().run()


@pytest.mark.parametrize(
    "route", [_reject, _expire_before_approval, _destroy, _repair_a_lost_destroy_result]
)
def test_every_route_to_destroyed_releases_the_place(
    platform: Platform, route: Callable[[Platform], None]
) -> None:
    route(platform)
    assert platform.environment().state is EnvironmentState.DESTROYED
    assert _held(platform, "PLATFORM") == _held(platform, "OWNER#sub-alice") == set()


def test_failed_environment_keeps_one_place_through_retries(platform: Platform) -> None:
    platform.ready()
    platform.service.destroy(ALICE, "demo-0001")
    platform.deliver()
    platform.finish_run(status="failed")
    assert platform.environment().state is EnvironmentState.FAILED
    assert _held(platform, "OWNER#sub-alice") == {"demo-0001"}
    platform.service.destroy(ALICE, "demo-0001")
    assert _held(platform, "OWNER#sub-alice") == {"demo-0001"}
    _request(platform, ALICE, "demo-0002")
    with pytest.raises(PolicyViolationError):
        _request(platform, ALICE, "demo-0003")


def test_request_racing_for_the_last_place_is_refused(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    _request(platform, ALICE, "demo-0001")
    create = platform.store.create

    def overtaken(*args: Any, **kwargs: Any) -> None:
        # Another request lands after this one's checks and before its write.
        monkeypatch.setattr(platform.store, "create", create)
        _request(platform, ALICE, "demo-0002")
        create(*args, **kwargs)

    monkeypatch.setattr(platform.store, "create", overtaken)
    with pytest.raises(PolicyViolationError):
        _request(platform, ALICE, "demo-0003")
    assert _held(platform, "PLATFORM") == {"demo-0001", "demo-0002"}


def test_colliding_writes_ask_for_a_retry(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = platform.store._client

    def collide(**_: Any) -> None:
        codes = ["None", "None", "None", "TransactionConflict", "None"]
        raise client.exceptions.TransactionCanceledException(
            {
                "Error": {"Code": "TransactionCanceledException", "Message": "cancelled"},
                "CancellationReasons": [{"Code": code} for code in codes],
            },
            "TransactWriteItems",
        )

    monkeypatch.setattr(client, "transact_write_items", collide)
    with pytest.raises(ConflictError, match="try again"):
        _request(platform, ALICE, "demo-0001")


def test_releasing_twice_changes_nothing(platform: Platform) -> None:
    _reject(platform)
    environment = platform.environment()
    event = AuditEvent("demo-0001", "test", "noop", "allowed", "", platform.clock())
    platform.store.replace(environment, environment.version, event)
    assert _held(platform, "PLATFORM") == set()
