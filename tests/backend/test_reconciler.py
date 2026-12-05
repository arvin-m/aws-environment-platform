"""Reconciler: expiry, re-driving undispatched work, and repairing lost results."""

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, cast

import boto3
import pytest
from types_boto3_dynamodb.client import DynamoDBClient

from envplat_backend import reconciler as reconciler_module
from envplat_backend.github import GitHubError, Run, RunStatus
from envplat_backend.identity import Caller, Role
from envplat_backend.reconciler import (
    DRIFT_INTERVAL,
    MAX_DESTROY_ATTEMPTS,
    OUTCOMES,
    RETRY_DESTROY_AFTER,
    Reconciler,
    S3Results,
    SqsWork,
)
from envplat_backend.service import EnvironmentService
from envplat_backend.store import AuditEvent, Store
from envplat_backend.worker import ResultHandler
from envplat_contracts.models import Environment
from envplat_contracts.states import EnvironmentState, OperationKind, OperationStatus

S = EnvironmentState
ALICE = Caller("sub-alice", "alice", frozenset({Role.REQUESTER}))
BOB = Caller("sub-bob", "bob", frozenset({Role.APPROVER}))
OLGA = Caller("sub-olga", "olga", frozenset({Role.OPERATOR}))
BUCKET = "state-bucket"
PLAN_SHA = "a" * 64
WORKFLOW_DIR = Path(__file__).parents[2] / ".github" / "workflows"


class Clock(Protocol):
    now: datetime

    def __call__(self) -> datetime: ...


class FakeRuns:
    def __init__(self) -> None:
        self.found: dict[str, Run] = {}
        self.statuses: dict[str, RunStatus] = {}
        self.failing: set[str] = set()
        self.deleted: set[str] = set()
        self.dispatched: list[tuple[str, dict[str, str]]] = []
        self.dispatch_fails = False

    def dispatch(self, workflow: str, ref: str, inputs: dict[str, str]) -> Run | None:
        if self.dispatch_fails:
            raise GitHubError(502, "Bad gateway")
        self.dispatched.append((workflow, inputs))
        return Run(str(900 + len(self.dispatched)), "https://example.test/runs/drift")

    def find(self, workflow: str, operation_id: str, since: datetime) -> Run | None:
        return self.found.get(operation_id)

    def status(self, run_id: str) -> RunStatus:
        if run_id in self.failing:
            raise GitHubError(502, "Bad gateway")
        if run_id in self.deleted:
            raise GitHubError(404, "Not Found")
        return self.statuses[run_id]


class FakeQueue:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    def send(self, environment_id: str, operation_id: str, deduplication_id: str) -> None:
        self.sent.append((environment_id, operation_id, deduplication_id))


@pytest.fixture
def s3(dynamodb: DynamoDBClient) -> Any:
    client = boto3.client("s3")
    client.create_bucket(Bucket=BUCKET)
    return client


@pytest.fixture
def runs() -> FakeRuns:
    return FakeRuns()


@pytest.fixture
def queue() -> FakeQueue:
    return FakeQueue()


@pytest.fixture
def reconciler(store: Store, runs: FakeRuns, s3: Any, queue: FakeQueue, clock: Clock) -> Reconciler:
    return Reconciler(store, runs, S3Results(s3, BUCKET), queue, clock)


def _request(
    service: EnvironmentService, clock: Clock, environment_id: str = "demo-0001", hours: int = 2
) -> Environment:
    environment, _ = service.request(
        ALICE,
        environment_id=environment_id,
        request_id=f"req-{environment_id}",
        template="orders-api",
        template_version="1.1.0",
        size="small",
        expires_at=clock() + timedelta(hours=hours),
    )
    return environment


def _result_body(environment: Environment, status: str = "succeeded", **overrides: Any) -> str:
    operation = environment.operation
    assert operation is not None
    outputs: dict[str, Any] = {}
    if status == "succeeded" and operation.kind is OperationKind.PLAN:
        outputs = {
            "bundle_sha256": PLAN_SHA,
            "source_sha": "b" * 40,
            "template_version": "1.1.0",
            "changes": {"create": 12},
        }
    body = {
        "operation_id": operation.operation_id,
        "nonce": operation.nonce,
        "environment_id": environment.environment_id,
        "phase": operation.kind.value,
        "status": status,
        "run_id": "70",
        "run_attempt": "1",
        "outputs": outputs,
    }
    return json.dumps(body | overrides)


def _finish(
    store: Store, clock: Clock, environment_id: str, status: str = "succeeded"
) -> Environment:
    current = store.get(environment_id)
    assert current is not None
    ResultHandler(store, clock).receive(_result_body(current, status))
    finished = store.get(environment_id)
    assert finished is not None
    return finished


def _ready(service: EnvironmentService, store: Store, clock: Clock) -> Environment:
    _request(service, clock)
    _finish(store, clock, "demo-0001")
    service.approve(BOB, "demo-0001", plan_sha256=PLAN_SHA, request_revision=1)
    return _finish(store, clock, "demo-0001")


def _dispatched(
    store: Store, clock: Clock, environment: Environment, run_id: str | None = "70"
) -> None:
    operation = environment.operation
    assert operation is not None
    run = Run(run_id, "https://example.test") if run_id else None
    store.record_dispatch(
        environment.environment_id,
        operation.operation_id,
        run,
        clock(),
        AuditEvent(environment.environment_id, "worker", "dispatch", "allowed", "", clock()),
    )


def _audit(store: Store, action: str) -> list[dict[str, Any]]:
    return [e for e in store.audit_events("demo-0001") if e["action"] == action]


# Expiry


def test_expired_ready_environment_starts_a_destroy(
    service: EnvironmentService, store: Store, clock: Clock, reconciler: Reconciler
) -> None:
    _ready(service, store, clock)
    clock.now += timedelta(hours=2)
    assert reconciler.run() == {"expired": 1}
    destroying = store.get("demo-0001")
    assert destroying is not None and destroying.operation is not None
    assert destroying.state is S.DESTROYING
    assert destroying.operation.kind is OperationKind.DESTROY
    assert destroying.operation.status is OperationStatus.PENDING
    [audit] = _audit(store, "expire")
    assert (audit["actor"], audit["outcome"]) == ("reconciler", "allowed")


def test_environment_before_expiry_is_left_alone(
    service: EnvironmentService, store: Store, clock: Clock, reconciler: Reconciler
) -> None:
    _ready(service, store, clock)
    assert reconciler.run() == {"drift_started": 1}
    checked = store.get("demo-0001")
    clock.now += timedelta(hours=2) - timedelta(seconds=1)
    assert reconciler.run() == {}
    assert store.get("demo-0001") == checked


def test_expired_request_with_nothing_deployed_is_closed(
    service: EnvironmentService, store: Store, clock: Clock, reconciler: Reconciler
) -> None:
    _request(service, clock)
    _finish(store, clock, "demo-0001")
    clock.now += timedelta(hours=3)
    assert reconciler.run() == {"expired": 1}
    closed = store.get("demo-0001")
    assert closed is not None and closed.state is S.DESTROYED


def test_expired_request_after_a_failed_apply_is_destroyed(
    service: EnvironmentService, store: Store, clock: Clock, reconciler: Reconciler
) -> None:
    _request(service, clock)
    _finish(store, clock, "demo-0001")
    service.approve(BOB, "demo-0001", plan_sha256=PLAN_SHA, request_revision=1)
    _finish(store, clock, "demo-0001", status="failed")
    service.plan(ALICE, "demo-0001")
    awaiting = _finish(store, clock, "demo-0001")
    assert awaiting.state is S.AWAITING_APPROVAL and awaiting.resources_may_exist
    clock.now += timedelta(hours=3)
    assert reconciler.run() == {"expired": 1}
    destroying = store.get("demo-0001")
    assert destroying is not None and destroying.state is S.DESTROYING


def test_expired_failed_environment_is_destroyed(
    service: EnvironmentService, store: Store, clock: Clock, reconciler: Reconciler
) -> None:
    _request(service, clock)
    _finish(store, clock, "demo-0001", status="failed")
    clock.now += timedelta(hours=3)
    assert reconciler.run() == {"expired": 1}
    destroying = store.get("demo-0001")
    assert destroying is not None and destroying.state is S.DESTROYING


def _failed_destroy(service: EnvironmentService, store: Store, clock: Clock) -> Environment:
    _ready(service, store, clock)
    service.destroy(ALICE, "demo-0001")
    return _finish(store, clock, "demo-0001", status="failed")


def test_failed_destroy_is_retried_after_a_wait(
    service: EnvironmentService, store: Store, clock: Clock, reconciler: Reconciler
) -> None:
    failed = _failed_destroy(service, store, clock)
    clock.now += RETRY_DESTROY_AFTER - timedelta(seconds=1)
    assert reconciler.run() == {"retry_waiting": 1}
    assert store.get("demo-0001") == failed
    clock.now += timedelta(seconds=1)
    assert reconciler.run() == {"retried": 1}
    retrying = store.get("demo-0001")
    assert retrying is not None and retrying.operation is not None
    assert retrying.state is S.DESTROYING
    assert retrying.operation.kind is OperationKind.DESTROY
    assert retrying.destroy_attempts == 2
    [audit] = _audit(store, "retry-destroy")
    assert (audit["actor"], audit["detail"]) == ("reconciler", retrying.operation.operation_id)


def test_failed_destroy_is_left_for_an_operator_after_the_last_attempt(
    service: EnvironmentService, store: Store, clock: Clock, reconciler: Reconciler
) -> None:
    _failed_destroy(service, store, clock)
    for _ in range(MAX_DESTROY_ATTEMPTS - 1):
        clock.now += RETRY_DESTROY_AFTER
        assert reconciler.run() == {"retried": 1}
        _finish(store, clock, "demo-0001", status="failed")
    exhausted = store.get("demo-0001")
    assert exhausted is not None and exhausted.destroy_attempts == MAX_DESTROY_ATTEMPTS
    clock.now += timedelta(hours=3)
    assert reconciler.run() == {"needs_attention": 1}
    assert store.get("demo-0001") == exhausted


def test_operator_can_destroy_after_retries_run_out(
    service: EnvironmentService, store: Store, clock: Clock, reconciler: Reconciler
) -> None:
    _failed_destroy(service, store, clock)
    for _ in range(MAX_DESTROY_ATTEMPTS - 1):
        clock.now += RETRY_DESTROY_AFTER
        reconciler.run()
        _finish(store, clock, "demo-0001", status="failed")
    service.destroy(OLGA, "demo-0001")
    destroyed = _finish(store, clock, "demo-0001")
    assert destroyed.state is S.DESTROYED and not destroyed.resources_may_exist


def test_expiry_waits_for_an_operation_in_flight(
    service: EnvironmentService, store: Store, clock: Clock, reconciler: Reconciler, runs: FakeRuns
) -> None:
    planning = _request(service, clock)
    _dispatched(store, clock, planning)
    runs.statuses["70"] = RunStatus(False, None, clock())
    clock.now += timedelta(hours=3)
    assert reconciler.run() == {}
    current = store.get("demo-0001")
    assert current is not None and current.state is S.PLANNING


# Drift


def _report_drift(store: Store, clock: Clock, resources: list[dict[str, Any]]) -> Environment:
    current = store.get("demo-0001")
    assert current is not None and current.drift_check is not None
    body = {
        "operation_id": current.drift_check.check_id,
        "nonce": current.drift_check.nonce,
        "environment_id": "demo-0001",
        "phase": "drift",
        "status": "succeeded",
        "run_id": "901",
        "run_attempt": "1",
        "outputs": {"resources": resources},
    }
    assert ResultHandler(store, clock).receive(json.dumps(body)) == "applied"
    reported = store.get("demo-0001")
    assert reported is not None
    return reported


def test_ready_environment_gets_a_drift_check_bound_to_its_dispatch(
    service: EnvironmentService,
    store: Store,
    clock: Clock,
    runs: FakeRuns,
    reconciler: Reconciler,
) -> None:
    ready = _ready(service, store, clock)
    assert reconciler.run() == {"drift_started": 1}
    checking = store.get("demo-0001")
    assert checking is not None and checking.drift_check is not None
    assert (checking.state, checking.operation) == (S.READY, ready.operation)
    [(workflow, inputs)] = runs.dispatched
    assert workflow == "drift.yml"
    assert inputs == {
        "environment_id": "demo-0001",
        "request_id": "req-demo-0001",
        "size": "small",
        "check_id": checking.drift_check.check_id,
        "nonce": checking.drift_check.nonce,
    }
    [audit] = _audit(store, "drift-check")
    assert (audit["actor"], audit["detail"]) == ("reconciler", checking.drift_check.check_id)


def test_drift_inputs_match_what_the_workflow_declares(
    service: EnvironmentService,
    store: Store,
    clock: Clock,
    runs: FakeRuns,
    reconciler: Reconciler,
) -> None:
    _ready(service, store, clock)
    reconciler.run()
    [(workflow, inputs)] = runs.dispatched
    text = (WORKFLOW_DIR / workflow).read_text()
    block = text.split("    inputs:\n", 1)[1].split("\npermissions:", 1)[0]
    assert set(inputs) == set(re.findall(r"^      (\w+):$", block, re.M))


def test_drift_is_checked_once_per_interval(
    service: EnvironmentService,
    store: Store,
    clock: Clock,
    runs: FakeRuns,
    reconciler: Reconciler,
) -> None:
    _request(service, clock, hours=72)
    _finish(store, clock, "demo-0001")
    service.approve(BOB, "demo-0001", plan_sha256=PLAN_SHA, request_revision=1)
    _finish(store, clock, "demo-0001")
    assert reconciler.run() == {"drift_started": 1}
    clock.now += DRIFT_INTERVAL - timedelta(seconds=1)
    assert reconciler.run() == {}
    clock.now += timedelta(seconds=1)
    assert reconciler.run() == {"drift_started": 1}
    assert len(runs.dispatched) == 2


def test_requested_drift_check_starts_on_the_next_sweep(
    service: EnvironmentService,
    store: Store,
    clock: Clock,
    runs: FakeRuns,
    reconciler: Reconciler,
) -> None:
    _ready(service, store, clock)
    reconciler.run()
    clock.now += timedelta(hours=1)
    service.request_drift_check(ALICE, "demo-0001")
    assert reconciler.run() == {"drift_started": 1}
    started = store.get("demo-0001")
    assert started is not None and started.drift_requested_at is None
    assert len(runs.dispatched) == 2


def test_failed_drift_dispatch_records_nothing_and_is_tried_again(
    service: EnvironmentService,
    store: Store,
    clock: Clock,
    runs: FakeRuns,
    reconciler: Reconciler,
) -> None:
    ready = _ready(service, store, clock)
    runs.dispatch_fails = True
    assert reconciler.run() == {"error": 1}
    assert store.get("demo-0001") == ready
    runs.dispatch_fails = False
    assert reconciler.run() == {"drift_started": 1}


def test_expiry_comes_before_a_drift_check(
    service: EnvironmentService,
    store: Store,
    clock: Clock,
    runs: FakeRuns,
    reconciler: Reconciler,
) -> None:
    _ready(service, store, clock)
    clock.now += timedelta(hours=2)
    assert reconciler.run() == {"expired": 1}
    assert runs.dispatched == []


def test_drifted_environments_are_counted_every_sweep(
    service: EnvironmentService, store: Store, clock: Clock, reconciler: Reconciler
) -> None:
    _ready(service, store, clock)
    reconciler.run()
    _report_drift(store, clock, [{"address": "aws_dynamodb_table.orders", "actions": ["update"]}])
    assert reconciler.run() == {"drifted": 1}
    assert reconciler.run() == {"drifted": 1}


def test_clean_report_is_not_counted(
    service: EnvironmentService, store: Store, clock: Clock, reconciler: Reconciler
) -> None:
    _ready(service, store, clock)
    reconciler.run()
    _report_drift(store, clock, [])
    assert reconciler.run() == {}


# Re-drive


def test_undispatched_operation_is_redriven_after_the_threshold(
    service: EnvironmentService,
    store: Store,
    clock: Clock,
    reconciler: Reconciler,
    queue: FakeQueue,
) -> None:
    planning = _request(service, clock)
    operation_id = planning.operation.operation_id  # type: ignore[union-attr]
    clock.now += timedelta(minutes=14)
    assert reconciler.run() == {}
    clock.now += timedelta(minutes=1)
    assert reconciler.run() == {"redriven": 1}
    [(environment_id, sent_operation, deduplication)] = queue.sent
    assert (environment_id, sent_operation) == ("demo-0001", operation_id)
    assert deduplication.startswith(f"redrive-{operation_id}-")
    assert len(_audit(store, "redrive")) == 1


# Lost results


def test_running_or_just_finished_runs_are_left_alone(
    service: EnvironmentService, store: Store, clock: Clock, reconciler: Reconciler, runs: FakeRuns
) -> None:
    planning = _request(service, clock)
    _dispatched(store, clock, planning)
    started = clock()
    # A long run: still in progress, last updated well past the grace period.
    runs.statuses["70"] = RunStatus(False, None, started)
    clock.now += timedelta(minutes=12)
    assert reconciler.run() == {}
    runs.statuses["70"] = RunStatus(True, "success", clock())
    clock.now += timedelta(minutes=4)
    assert reconciler.run() == {}
    assert store.get("demo-0001") == planning


def test_lost_result_is_restored_from_storage(
    service: EnvironmentService,
    store: Store,
    clock: Clock,
    reconciler: Reconciler,
    runs: FakeRuns,
    s3: Any,
) -> None:
    planning = _request(service, clock)
    _dispatched(store, clock, planning)
    operation_id = planning.operation.operation_id  # type: ignore[union-attr]
    s3.put_object(
        Bucket=BUCKET, Key=f"results/demo-0001/{operation_id}.json", Body=_result_body(planning)
    )
    runs.statuses["70"] = RunStatus(True, "success", clock())
    clock.now += timedelta(minutes=6)
    assert reconciler.run() == {"restored": 1}
    restored = store.get("demo-0001")
    assert restored is not None and restored.plan is not None
    assert restored.state is S.AWAITING_APPROVAL
    assert restored.plan.bundle_sha256 == PLAN_SHA
    [audit] = _audit(store, "plan-result")
    assert audit["actor"] == "reconciler"
    assert "restored from storage" in audit["detail"]


def test_lost_result_without_a_stored_copy_fails_the_operation(
    service: EnvironmentService, store: Store, clock: Clock, reconciler: Reconciler, runs: FakeRuns
) -> None:
    _request(service, clock)
    _finish(store, clock, "demo-0001")
    provisioning = service.approve(BOB, "demo-0001", plan_sha256=PLAN_SHA, request_revision=1)
    _dispatched(store, clock, provisioning, run_id="71")
    runs.statuses["71"] = RunStatus(True, "cancelled", clock())
    clock.now += timedelta(minutes=6)
    assert reconciler.run() == {"failed": 1}
    failed = store.get("demo-0001")
    assert failed is not None and failed.operation is not None
    assert failed.state is S.FAILED
    assert failed.resources_may_exist
    assert failed.operation.error == "run 71 finished (cancelled) without reporting a result"


def test_stored_result_that_does_not_match_is_refused(
    service: EnvironmentService,
    store: Store,
    clock: Clock,
    reconciler: Reconciler,
    runs: FakeRuns,
    s3: Any,
) -> None:
    planning = _request(service, clock)
    _dispatched(store, clock, planning)
    operation_id = planning.operation.operation_id  # type: ignore[union-attr]
    forged = _result_body(planning, nonce="x" * 24)
    s3.put_object(Bucket=BUCKET, Key=f"results/demo-0001/{operation_id}.json", Body=forged)
    runs.statuses["70"] = RunStatus(True, "success", clock())
    clock.now += timedelta(minutes=6)
    assert reconciler.run() == {"refused": 1}
    assert store.get("demo-0001") == planning
    [audit] = _audit(store, "plan-result")
    assert audit["outcome"] == "refused"


def test_run_is_found_by_name_when_the_dispatch_lost_its_id(
    service: EnvironmentService,
    store: Store,
    clock: Clock,
    reconciler: Reconciler,
    runs: FakeRuns,
) -> None:
    planning = _request(service, clock)
    _dispatched(store, clock, planning, run_id=None)
    runs.found[planning.operation.operation_id] = Run("72", "u")  # type: ignore[union-attr]
    runs.statuses["72"] = RunStatus(True, "failure", clock())
    clock.now += timedelta(minutes=6)
    assert reconciler.run() == {"failed": 1}


def test_one_failing_environment_does_not_stop_the_sweep(
    service: EnvironmentService,
    store: Store,
    clock: Clock,
    reconciler: Reconciler,
    runs: FakeRuns,
) -> None:
    broken = _request(service, clock, "demo-0001")
    _dispatched(store, clock, broken)
    runs.failing.add("70")
    _request(service, clock, "demo-0002", hours=1)
    _finish(store, clock, "demo-0002")
    clock.now += timedelta(hours=1)
    assert reconciler.run() == {"error": 1, "expired": 1}


# Adapters


def test_s3_results_reads_a_stored_result_and_misses_cleanly(s3: Any) -> None:
    s3.put_object(Bucket=BUCKET, Key="results/demo-0001/op-1.json", Body=b'{"a": 1}')
    archive = S3Results(s3, BUCKET)
    assert archive.fetch("demo-0001", "op-1") == '{"a": 1}'
    assert archive.fetch("demo-0001", "op-2") is None


def test_redrive_message_matches_what_the_pipe_sends(dynamodb: DynamoDBClient) -> None:
    sqs = boto3.client("sqs")
    url = sqs.create_queue(QueueName="work.fifo", Attributes={"FifoQueue": "true"})["QueueUrl"]
    SqsWork(sqs, url).send("demo-0001", "op-1", "redrive-op-1-7")
    [message] = sqs.receive_message(
        QueueUrl=url, AttributeNames=["MessageGroupId", "MessageDeduplicationId"]
    )["Messages"]
    assert json.loads(message["Body"]) == {"environment_id": "demo-0001", "operation_id": "op-1"}
    assert message["Attributes"]["MessageGroupId"] == "demo-0001"
    assert message["Attributes"]["MessageDeduplicationId"] == "redrive-op-1-7"


class PagedTable:
    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self.pages = pages
        self.calls: list[dict[str, Any]] = []

    def query(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return self.pages.pop(0)


def test_state_sweep_follows_every_page() -> None:
    table = PagedTable([{"Items": [], "LastEvaluatedKey": {"pk": {"S": "x"}}}, {"Items": []}])
    store = Store(cast(DynamoDBClient, table), "envplat-control")
    assert list(store.all_in_state(S.READY)) == []
    assert len(table.calls) == 2
    assert table.calls[1]["ExclusiveStartKey"] == {"pk": {"S": "x"}}


def test_every_outcome_is_logged_by_the_sweep() -> None:
    source = Path(reconciler_module.__file__).read_text()
    returned = set(re.findall(r'return "(\w+)"', source)) | {"error"}
    counted = set(re.findall(r'counts\["(\w+)"\]', source))
    assert returned | counted == set(OUTCOMES)


def test_sweep_logs_every_count_with_zeros(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Sweep:
        def run(self) -> dict[str, int]:
            return {"needs_attention": 2}

    monkeypatch.setattr(reconciler_module, "_reconciler", lambda: Sweep())
    assert reconciler_module.handle({}, None) == {"needs_attention": 2}
    [record] = caplog.records
    assert record.message == "sweep"
    assert {o: record.__dict__[o] for o in OUTCOMES} == {
        o: 2 if o == "needs_attention" else 0 for o in OUTCOMES
    }


def test_checked_environments_are_logged_with_their_ids(
    service: EnvironmentService,
    store: Store,
    clock: Clock,
    reconciler: Reconciler,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ready = _ready(service, store, clock)
    clock.now += timedelta(hours=2)
    reconciler.run()
    [record] = caplog.records
    assert ready.operation is not None
    fields = record.__dict__
    assert (
        record.message,
        fields["outcome"],
        fields["environment_id"],
        fields["operation_id"],
    ) == (
        "environment checked",
        "expired",
        "demo-0001",
        ready.operation.operation_id,
    )


def test_deleted_run_fails_its_operation_instead_of_erroring(
    service: EnvironmentService, store: Store, clock: Clock, reconciler: Reconciler, runs: FakeRuns
) -> None:
    planning = _request(service, clock)
    _dispatched(store, clock, planning)
    runs.deleted.add("70")
    assert reconciler.run() == {"failed": 1}
    failed = store.get("demo-0001")
    assert failed is not None and failed.state is S.FAILED
    assert failed.operation is not None and failed.operation.error is not None
    assert "run 70 finished (deleted)" in failed.operation.error
