"""Worker: dispatch at most once per operation, and accept only current pipeline results."""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import pytest
from types_boto3_dynamodb.client import DynamoDBClient

from envplat_backend import worker
from envplat_backend.errors import ConflictError
from envplat_backend.github import GitHubError, Run
from envplat_backend.identity import Caller, Role
from envplat_backend.service import EnvironmentService
from envplat_backend.store import AuditEvent, Store
from envplat_backend.worker import Dispatcher, ResultHandler
from envplat_contracts.models import Environment
from envplat_contracts.states import EnvironmentState, OperationStatus
from envplat_contracts.transitions import StartDriftCheck, apply_event

START = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
TABLE = "envplat-control"
ALICE = Caller("sub-alice", "alice", frozenset({Role.REQUESTER}))
BOB = Caller("sub-bob", "bob", frozenset({Role.APPROVER}))
WORKFLOW_DIR = Path(__file__).parents[2] / ".github" / "workflows"
OLGA = Caller("sub-olga", "olga", frozenset({Role.OPERATOR}))


class Clock(Protocol):
    now: datetime

    def __call__(self) -> datetime: ...


class FakeRuns:
    def __init__(self) -> None:
        self.existing: dict[str, Run] = {}
        self.dispatched: list[tuple[str, str, dict[str, str]]] = []
        self.error: GitHubError | None = None

    def find(self, workflow: str, operation_id: str, since: datetime) -> Run | None:
        return self.existing.get(operation_id)

    def dispatch(self, workflow: str, ref: str, inputs: dict[str, str]) -> Run | None:
        if self.error:
            raise self.error
        self.dispatched.append((workflow, ref, inputs))
        run = Run(str(len(self.dispatched)), f"https://example.test/{len(self.dispatched)}")
        self.existing[inputs["operation_id"]] = run
        return run


@pytest.fixture
def runs() -> FakeRuns:
    return FakeRuns()


@pytest.fixture
def dispatcher(store: Store, runs: FakeRuns, clock: Clock) -> Dispatcher:
    return Dispatcher(store, runs, clock)


@pytest.fixture
def results(store: Store, clock: Clock) -> ResultHandler:
    return ResultHandler(store, clock)


def _request(service: EnvironmentService, environment_id: str = "demo-0001") -> Environment:
    environment, _ = service.request(
        ALICE,
        environment_id=environment_id,
        request_id=f"req-{environment_id}",
        template="orders-api",
        template_version="1.1.0",
        size="small",
        expires_at=START + timedelta(hours=4),
    )
    return environment


def _operation(environment: Environment) -> tuple[str, str]:
    assert environment.operation is not None
    return environment.operation.operation_id, environment.operation.nonce


def _result(environment: Environment, status: str = "succeeded", **overrides: Any) -> str:
    operation_id, nonce = _operation(environment)
    assert environment.operation is not None
    outputs: dict[str, Any] = {}
    if environment.operation.kind == "plan":
        outputs = {
            "bundle_sha256": "a" * 64,
            "source_sha": "b" * 40,
            "template_version": "1.1.0",
            "changes": {"create": 12},
        }
    body = {
        "operation_id": operation_id,
        "nonce": nonce,
        "environment_id": environment.environment_id,
        "phase": environment.operation.kind.value,
        "status": status,
        "run_id": "1",
        "run_attempt": "1",
        "outputs": outputs,
    }
    return json.dumps(body | overrides)


def _audit(store: Store, action: str, environment_id: str = "demo-0001") -> list[dict[str, Any]]:
    return [e for e in store.audit_events(environment_id) if e["action"] == action]


def test_pending_plan_is_dispatched_with_its_inputs(
    service: EnvironmentService, dispatcher: Dispatcher, runs: FakeRuns, store: Store
) -> None:
    environment = _request(service)
    operation_id, nonce = _operation(environment)
    assert dispatcher.dispatch("demo-0001", operation_id) == "dispatched"
    assert runs.dispatched == [
        (
            "plan.yml",
            "main",
            {
                "environment_id": "demo-0001",
                "operation_id": operation_id,
                "nonce": nonce,
                "request_id": "req-demo-0001",
                "size": "small",
            },
        )
    ]
    record = store.dispatch_record("demo-0001", operation_id)
    assert record is not None and record["run_id"] == "1"
    [audit] = _audit(store, "dispatch")
    assert (audit["actor"], audit["outcome"]) == ("worker", "allowed")
    assert nonce not in json.dumps(store.audit_events("demo-0001"))


def test_duplicate_delivery_does_not_start_a_second_run(
    service: EnvironmentService, dispatcher: Dispatcher, runs: FakeRuns
) -> None:
    operation_id, _ = _operation(_request(service))
    assert dispatcher.dispatch("demo-0001", operation_id) == "dispatched"
    assert dispatcher.dispatch("demo-0001", operation_id) == "already-dispatched"
    assert len(runs.dispatched) == 1


def test_run_started_before_a_lost_response_is_found_not_redispatched(
    service: EnvironmentService, dispatcher: Dispatcher, runs: FakeRuns, store: Store
) -> None:
    operation_id, _ = _operation(_request(service))
    runs.existing[operation_id] = Run("41", "https://example.test/41")
    assert dispatcher.dispatch("demo-0001", operation_id) == "found"
    assert runs.dispatched == []
    record = store.dispatch_record("demo-0001", operation_id)
    assert record is not None and record["run_id"] == "41"


def test_message_for_a_superseded_operation_is_dropped(
    service: EnvironmentService, dispatcher: Dispatcher, runs: FakeRuns
) -> None:
    _request(service)
    assert dispatcher.dispatch("demo-0001", "op-old") == "stale"
    assert dispatcher.dispatch("missing-0001", "op-old") == "stale"
    assert runs.dispatched == []


def test_message_for_a_finished_operation_is_dropped(
    service: EnvironmentService, dispatcher: Dispatcher, results: ResultHandler, runs: FakeRuns
) -> None:
    environment = _request(service)
    results.receive(_result(environment))
    assert dispatcher.dispatch("demo-0001", _operation(environment)[0]) == "stale"
    assert runs.dispatched == []


def test_disabled_provisioning_fails_a_pending_plan(
    service: EnvironmentService, dispatcher: Dispatcher, runs: FakeRuns, store: Store
) -> None:
    operation_id, _ = _operation(_request(service))
    service.set_provisioning(OLGA, False)
    assert dispatcher.dispatch("demo-0001", operation_id) == "failed"
    failed = store.get("demo-0001")
    assert failed is not None and failed.operation is not None
    assert failed.state is EnvironmentState.FAILED
    assert failed.operation.error == "provisioning is disabled by an operator"
    assert runs.dispatched == []
    [audit] = _audit(store, "dispatch")
    assert audit["outcome"] == "failed"


def test_disabled_provisioning_still_dispatches_destroys(
    service: EnvironmentService,
    dispatcher: Dispatcher,
    results: ResultHandler,
    runs: FakeRuns,
    store: Store,
) -> None:
    environment = _request(service)
    dispatcher.dispatch("demo-0001", _operation(environment)[0])
    results.receive(_result(environment, status="failed"))
    destroying = service.destroy(ALICE, "demo-0001")
    service.set_provisioning(OLGA, False)
    assert dispatcher.dispatch("demo-0001", _operation(destroying)[0]) == "dispatched"
    assert runs.dispatched[-1][0] == "destroy.yml"


def test_permanent_github_rejection_fails_the_operation(
    service: EnvironmentService, dispatcher: Dispatcher, runs: FakeRuns, store: Store
) -> None:
    operation_id, _ = _operation(_request(service))
    runs.error = GitHubError(422, "Unexpected inputs provided")
    assert dispatcher.dispatch("demo-0001", operation_id) == "failed"
    failed = store.get("demo-0001")
    assert failed is not None and failed.operation is not None
    assert failed.state is EnvironmentState.FAILED
    assert failed.operation.error == "GitHub returned 422: Unexpected inputs provided"


def test_transient_github_error_is_retried_without_changing_state(
    service: EnvironmentService, dispatcher: Dispatcher, runs: FakeRuns, store: Store
) -> None:
    environment = _request(service)
    operation_id, _ = _operation(environment)
    runs.error = GitHubError(502, "Bad gateway")
    with pytest.raises(GitHubError):
        dispatcher.dispatch("demo-0001", operation_id)
    assert store.get("demo-0001") == environment
    assert store.dispatch_record("demo-0001", operation_id) is None


def test_apply_carries_the_approved_plan(
    service: EnvironmentService,
    dispatcher: Dispatcher,
    results: ResultHandler,
    runs: FakeRuns,
    store: Store,
) -> None:
    environment = _request(service)
    results.receive(_result(environment))
    provisioning = service.approve(BOB, "demo-0001", plan_sha256="a" * 64, request_revision=1)
    operation_id, nonce = _operation(provisioning)
    assert dispatcher.dispatch("demo-0001", operation_id) == "dispatched"
    assert runs.dispatched == [
        (
            "apply.yml",
            "main",
            {
                "environment_id": "demo-0001",
                "operation_id": operation_id,
                "nonce": nonce,
                "bundle_sha256": "a" * 64,
                "source_sha": "b" * 40,
            },
        )
    ]


def test_plan_result_records_the_plan(
    service: EnvironmentService, results: ResultHandler, store: Store
) -> None:
    environment = _request(service)
    assert results.receive(_result(environment)) == "applied"
    awaiting = store.get("demo-0001")
    assert awaiting is not None and awaiting.plan is not None
    assert awaiting.state is EnvironmentState.AWAITING_APPROVAL
    assert awaiting.plan.bundle_sha256 == "a" * 64
    [audit] = _audit(store, "plan-result")
    assert (audit["actor"], audit["outcome"]) == ("pipeline", "allowed")


def test_repeated_result_changes_nothing(
    service: EnvironmentService, results: ResultHandler, store: Store
) -> None:
    environment = _request(service)
    body = _result(environment)
    results.receive(body)
    once = store.get("demo-0001")
    assert results.receive(body) == "duplicate"
    assert store.get("demo-0001") == once


def test_replayed_result_from_an_earlier_operation_is_refused_and_audited(
    service: EnvironmentService, results: ResultHandler, store: Store
) -> None:
    environment = _request(service)
    old = _result(environment)
    results.receive(old)
    replanning = service.plan(ALICE, "demo-0001")
    assert results.receive(old) == "refused"
    assert store.get("demo-0001") == replanning
    refused = [e for e in _audit(store, "plan-result") if e["outcome"] == "refused"]
    assert len(refused) == 1
    assert refused[0]["actor"] == "pipeline"


@pytest.mark.parametrize(
    "override", [{"nonce": "x" * 24}, {"phase": "destroy"}], ids=["wrong-nonce", "wrong-phase"]
)
def test_result_not_matching_the_operation_is_refused(
    service: EnvironmentService, results: ResultHandler, store: Store, override: dict[str, str]
) -> None:
    environment = _request(service)
    assert results.receive(_result(environment, **override)) == "refused"
    current = store.get("demo-0001")
    assert current is not None and current.operation is not None
    assert current.operation.status is OperationStatus.PENDING


def test_result_for_an_unknown_environment_is_dropped(results: ResultHandler) -> None:
    body = {
        "operation_id": "op-1",
        "nonce": "n" * 24,
        "environment_id": "missing-0001",
        "phase": "plan",
        "status": "failed",
        "run_id": "1",
        "run_attempt": "1",
    }
    assert results.receive(json.dumps(body)) == "unknown-environment"


@pytest.fixture
def lambda_env(
    monkeypatch: pytest.MonkeyPatch, dynamodb: DynamoDBClient, runs: FakeRuns, clock: Clock
) -> None:
    monkeypatch.setenv("CONTROL_TABLE", TABLE)
    worker._store.cache_clear()
    monkeypatch.setattr(worker, "_dispatcher", lambda: Dispatcher(worker._store(), runs, clock))


def _event(*bodies: str) -> dict[str, Any]:
    return {"Records": [{"messageId": f"m{i}", "body": b} for i, b in enumerate(bodies)]}


def test_results_handler_reports_only_retryable_messages(
    lambda_env: None, service: EnvironmentService, store: Store
) -> None:
    environment = _request(service)
    stale = _result(environment, operation_id="op-old")
    response = worker.handle_results(_event(_result(environment), "not json", stale), None)
    assert response == {"batchItemFailures": [{"itemIdentifier": "m1"}]}
    current = store.get("demo-0001")
    assert current is not None and current.state is EnvironmentState.AWAITING_APPROVAL


def test_work_handler_retries_transient_failures(
    lambda_env: None, service: EnvironmentService, runs: FakeRuns
) -> None:
    operation_id, _ = _operation(_request(service))
    message = json.dumps({"environment_id": "demo-0001", "operation_id": operation_id})
    runs.error = GitHubError(503, "unavailable")
    assert worker.handle_work(_event(message), None) == {
        "batchItemFailures": [{"itemIdentifier": "m0"}]
    }
    runs.error = None
    assert worker.handle_work(_event(message), None) == {"batchItemFailures": []}
    assert len(runs.dispatched) == 1


def test_handled_messages_are_logged_with_their_ids(
    lambda_env: None,
    service: EnvironmentService,
    runs: FakeRuns,
    caplog: pytest.LogCaptureFixture,
) -> None:
    operation_id, _ = _operation(_request(service))
    message = json.dumps({"environment_id": "demo-0001", "operation_id": operation_id})
    runs.error = GitHubError(503, "unavailable")
    worker.handle_work(_event(message), None)
    runs.error = None
    worker.handle_work(_event(message), None)
    logged = [(r.message, r.__dict__.get("outcome")) for r in caplog.records]
    assert logged == [("message will be retried", "retry"), ("message handled", "dispatched")]
    for record in caplog.records:
        fields = record.__dict__
        assert (fields["environment_id"], fields["operation_id"], fields["message_id"]) == (
            "demo-0001",
            operation_id,
            "m0",
        )


@pytest.mark.parametrize("body", ["not json", "[1]", '{"environment_id": 5}'])
def test_log_fields_survive_unreadable_bodies(body: str) -> None:
    assert worker.log_fields({"messageId": "m0", "body": body}) == {"message_id": "m0"}


def test_result_racing_another_change_is_retried(
    service: EnvironmentService,
    results: ResultHandler,
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environment = _request(service)
    results.receive(_result(environment, status="failed"))
    # The handler reads the record as it was before the other result landed.
    monkeypatch.setattr(store, "get", lambda environment_id: environment)
    with pytest.raises(ConflictError):
        results.receive(_result(environment))


# Drift reports


def _checking(
    service: EnvironmentService, results: ResultHandler, store: Store, clock: Clock
) -> Environment:
    planning = _request(service)
    results.receive(_result(planning))
    provisioning = service.approve(BOB, "demo-0001", plan_sha256="a" * 64, request_revision=1)
    results.receive(_result(provisioning))
    ready = store.get("demo-0001")
    assert ready is not None and ready.state is EnvironmentState.READY
    checking = apply_event(ready, StartDriftCheck(check_id="drift-1", nonce="n" * 24), clock())
    audit = AuditEvent("demo-0001", "reconciler", "drift-check", "allowed", "drift-1", clock())
    store.replace(checking, ready.version, audit)
    return checking


def _drift_report(**overrides: Any) -> str:
    body = {
        "operation_id": "drift-1",
        "nonce": "n" * 24,
        "environment_id": "demo-0001",
        "phase": "drift",
        "status": "succeeded",
        "run_id": "9",
        "run_attempt": "1",
        "outputs": {"resources": [{"address": "aws_dynamodb_table.orders", "actions": ["update"]}]},
    }
    return json.dumps(body | overrides)


def test_drift_report_is_recorded_and_audited(
    service: EnvironmentService, results: ResultHandler, store: Store, clock: Clock
) -> None:
    checking = _checking(service, results, store, clock)
    assert results.receive(_drift_report()) == "applied"
    reported = store.get("demo-0001")
    assert reported is not None and reported.drift is not None
    assert reported.drift.drifted and reported.state is EnvironmentState.READY
    assert reported.operation == checking.operation
    [audit] = _audit(store, "drift-result")
    assert (audit["actor"], audit["outcome"], audit["detail"]) == (
        "pipeline",
        "allowed",
        "drift-1 succeeded run 9",
    )


@pytest.mark.parametrize(
    "override",
    [
        {"nonce": "x" * 24},
        {"operation_id": "drift-2"},
        {"outputs": {"resources": "everything"}},
    ],
    ids=["nonce", "check", "outputs"],
)
def test_forged_drift_report_is_refused_and_audited(
    service: EnvironmentService,
    results: ResultHandler,
    store: Store,
    clock: Clock,
    override: dict[str, Any],
) -> None:
    checking = _checking(service, results, store, clock)
    assert results.receive(_drift_report(**override)) == "refused"
    assert store.get("demo-0001") == checking
    [audit] = _audit(store, "drift-result")
    assert audit["outcome"] == "refused"


def test_replayed_drift_report_is_a_duplicate(
    service: EnvironmentService, results: ResultHandler, store: Store, clock: Clock
) -> None:
    _checking(service, results, store, clock)
    assert results.receive(_drift_report()) == "applied"
    reported = store.get("demo-0001")
    assert results.receive(_drift_report()) == "duplicate"
    assert store.get("demo-0001") == reported


def test_drift_report_never_blocks_a_destroy(
    service: EnvironmentService, results: ResultHandler, store: Store, clock: Clock
) -> None:
    _checking(service, results, store, clock)
    destroying = service.destroy(ALICE, "demo-0001")
    assert results.receive(_drift_report()) == "refused"
    assert store.get("demo-0001") == destroying


def _declared_inputs(workflow: str) -> set[str]:
    text = (WORKFLOW_DIR / workflow).read_text()
    block = text.split("    inputs:\n", 1)[1].split("\npermissions:", 1)[0]
    return set(re.findall(r"^      (\w+):$", block, re.M))


def test_dispatched_inputs_match_what_each_workflow_declares(
    service: EnvironmentService,
    dispatcher: Dispatcher,
    results: ResultHandler,
    runs: FakeRuns,
) -> None:
    environment = _request(service)
    dispatcher.dispatch("demo-0001", _operation(environment)[0])
    results.receive(_result(environment))
    provisioning = service.approve(BOB, "demo-0001", plan_sha256="a" * 64, request_revision=1)
    dispatcher.dispatch("demo-0001", _operation(provisioning)[0])
    results.receive(_result(provisioning, status="failed"))
    destroying = service.destroy(ALICE, "demo-0001")
    dispatcher.dispatch("demo-0001", _operation(destroying)[0])
    sent = {workflow: set(inputs) for workflow, _, inputs in runs.dispatched}
    assert sent.keys() == set(worker.WORKFLOWS.values())
    for workflow, names in sent.items():
        assert names == _declared_inputs(workflow), workflow
