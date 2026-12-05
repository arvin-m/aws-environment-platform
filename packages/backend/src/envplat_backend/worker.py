"""Queue consumers: dispatch pending operations and apply pipeline results."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any

import boto3
from botocore.exceptions import ClientError
from pydantic import ValidationError

from envplat_backend.errors import ConflictError
from envplat_backend.github import GitHubApp, GitHubError, GitHubRuns, Run, WorkflowRuns
from envplat_backend.store import AuditEvent, Store
from envplat_contracts.errors import ContractError
from envplat_contracts.models import DriftResult, Environment, Operation, PipelineResult
from envplat_contracts.states import OperationKind, OperationStatus
from envplat_contracts.transitions import (
    DriftReceived,
    Event,
    OperationFailed,
    ResultReceived,
    apply_event,
)

WORKFLOWS = {
    OperationKind.PLAN: "plan.yml",
    OperationKind.APPLY: "apply.yml",
    OperationKind.DESTROY: "destroy.yml",
}
DRIFT_WORKFLOW = "drift.yml"
WORKFLOW_REF = "main"
# Runs are searched from slightly before the operation started, for clock drift.
FIND_MARGIN = timedelta(minutes=5)
WORKER = "worker"
PIPELINE = "pipeline"

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def workflow_inputs(environment: Environment, operation: Operation) -> dict[str, str]:
    request = environment.request
    common = {
        "environment_id": environment.environment_id,
        "operation_id": operation.operation_id,
        "nonce": operation.nonce,
    }
    if operation.kind is OperationKind.APPLY:
        if environment.plan is None or environment.approval is None:
            raise ContractError("an apply needs an approved plan")
        return common | {
            "bundle_sha256": environment.approval.plan_sha256,
            "source_sha": environment.plan.source_sha,
        }
    return common | {"request_id": request.request_id, "size": request.size}


class Dispatcher:
    def __init__(self, store: Store, runs: WorkflowRuns, clock: Callable[[], datetime]) -> None:
        self._store = store
        self._runs = runs
        self._clock = clock

    def dispatch(self, environment_id: str, operation_id: str) -> str:
        """Start the workflow for a pending operation at most once; return what happened."""
        environment = self._store.get(environment_id)
        operation = environment.operation if environment else None
        if (
            environment is None
            or operation is None
            or operation.operation_id != operation_id
            or operation.status is not OperationStatus.PENDING
        ):
            return "stale"
        if operation.kind is not OperationKind.DESTROY and not self._store.provisioning_enabled():
            self._fail(environment, operation, "provisioning is disabled by an operator")
            return "failed"
        if self._store.dispatch_record(environment_id, operation_id) is not None:
            return "already-dispatched"

        workflow = WORKFLOWS[operation.kind]
        run = self._runs.find(workflow, operation_id, operation.started_at - FIND_MARGIN)
        outcome = "found"
        if run is None:
            try:
                run = self._runs.dispatch(
                    workflow, WORKFLOW_REF, workflow_inputs(environment, operation)
                )
            except GitHubError as error:
                if not error.permanent:
                    raise
                self._fail(environment, operation, str(error))
                return "failed"
            except ContractError as error:
                self._fail(environment, operation, str(error))
                return "failed"
            outcome = "dispatched"
        self._record(environment_id, operation_id, run, outcome)
        return outcome

    def _record(
        self, environment_id: str, operation_id: str, run: Run | None, outcome: str
    ) -> None:
        now = self._clock()
        detail = f"{operation_id} {outcome} run {run.run_id if run else 'unknown'}"
        self._store.record_dispatch(
            environment_id,
            operation_id,
            run,
            now,
            AuditEvent(environment_id, WORKER, "dispatch", "allowed", detail, now),
        )

    def _fail(self, environment: Environment, operation: Operation, reason: str) -> None:
        now = self._clock()
        updated = apply_event(
            environment, OperationFailed(operation_id=operation.operation_id, reason=reason), now
        )
        self._store.replace(
            updated,
            environment.version,
            AuditEvent(
                environment.environment_id,
                WORKER,
                "dispatch",
                "failed",
                f"{operation.operation_id}: {reason}",
                now,
                updated.version,
            ),
        )


class ResultHandler:
    def __init__(self, store: Store, clock: Callable[[], datetime]) -> None:
        self._store = store
        self._clock = clock

    def receive(self, body: str) -> str:
        """Apply a pipeline result or drift report to its environment; return what happened."""
        result: PipelineResult | DriftResult
        event: Event
        if _phase(body) == "drift":
            result = DriftResult.model_validate_json(body)
            event = DriftReceived(result=result)
        else:
            result = PipelineResult.model_validate_json(body)
            event = ResultReceived(result=result)
        environment = self._store.get(result.environment_id)
        now = self._clock()
        if environment is None:
            return "unknown-environment"
        action = f"{result.phase}-result"
        try:
            updated = apply_event(environment, event, now)
        except (ContractError, ValidationError) as error:
            detail = f"{result.operation_id} run {result.run_id}: {error}"
            self._store.audit(
                AuditEvent(result.environment_id, PIPELINE, action, "refused", detail[:500], now)
            )
            return "refused"
        if updated is environment:
            return "duplicate"
        self._store.replace(
            updated,
            environment.version,
            AuditEvent(
                result.environment_id,
                PIPELINE,
                action,
                "allowed",
                f"{result.operation_id} {result.status} run {result.run_id}",
                now,
                updated.version,
            ),
        )
        return "applied"


def _phase(body: str) -> object:
    try:
        message = json.loads(body)
    except ValueError:
        return None
    return message.get("phase") if isinstance(message, dict) else None


def log_fields(record: dict[str, Any]) -> dict[str, str]:
    """Identify a queue message in log lines; both message kinds carry these IDs."""
    try:
        body = json.loads(record["body"])
    except KeyError, TypeError, ValueError:
        body = None
    fields = {"message_id": str(record.get("messageId", ""))}
    if isinstance(body, dict):
        for key in ("environment_id", "operation_id"):
            if isinstance(body.get(key), str):
                fields[key] = body[key]
    return fields


def _failures(event: dict[str, Any], handle: Callable[[dict[str, Any]], str]) -> dict[str, Any]:
    failures = []
    for record in event.get("Records", []):
        fields = log_fields(record)
        try:
            outcome = handle(record)
            logger.info("message handled", extra=fields | {"outcome": outcome})
        except (ClientError, ConflictError, GitHubError, ValidationError, OSError) as error:
            logger.warning(
                "message will be retried", extra=fields | {"outcome": "retry", "error": str(error)}
            )
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}


def _now() -> datetime:
    return datetime.now(UTC)


@cache
def _store() -> Store:
    return Store(boto3.client("dynamodb"), os.environ["CONTROL_TABLE"])


@cache
def _private_key() -> str:
    secret = boto3.client("secretsmanager").get_secret_value(
        SecretId=os.environ["GITHUB_APP_KEY_SECRET"]
    )
    return str(secret["SecretString"])


@cache
def _dispatcher() -> Dispatcher:
    app = GitHubApp(
        os.environ["GITHUB_APP_CLIENT_ID"],
        os.environ["GITHUB_INSTALLATION_ID"],
        _private_key,
        _now,
    )
    return Dispatcher(_store(), GitHubRuns(app, os.environ["GITHUB_REPOSITORY"]), _now)


def handle_work(event: dict[str, Any], context: object) -> dict[str, Any]:
    def handle(record: dict[str, Any]) -> str:
        message = json.loads(record["body"])
        return _dispatcher().dispatch(message["environment_id"], message["operation_id"])

    return _failures(event, handle)


def handle_results(event: dict[str, Any], context: object) -> dict[str, Any]:
    handler = ResultHandler(_store(), _now)
    return _failures(event, lambda record: handler.receive(record["body"]))
