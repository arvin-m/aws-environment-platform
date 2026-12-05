"""Scheduled sweep: expire, retry failed destroys, check drift, re-drive work, repair results."""

from __future__ import annotations

import json
import logging
import os
import secrets
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any, Protocol

import boto3
from botocore.exceptions import ClientError
from pydantic import ValidationError

from envplat_backend.errors import ConflictError
from envplat_backend.github import GitHubApp, GitHubError, GitHubRuns, RunLookup
from envplat_backend.store import AuditEvent, Store
from envplat_backend.worker import DRIFT_WORKFLOW, FIND_MARGIN, WORKFLOW_REF, WORKFLOWS
from envplat_contracts.errors import ContractError
from envplat_contracts.models import Environment, Operation, PipelineResult
from envplat_contracts.states import EnvironmentState, OperationKind, OperationStatus
from envplat_contracts.transitions import (
    Event,
    OperationFailed,
    Reject,
    ResultReceived,
    StartDestroy,
    StartDriftCheck,
    apply_event,
)

# An operation not dispatched by then lost its stream record and is queued again.
STUCK_AFTER = timedelta(minutes=15)
# A finished run normally reports within seconds; after this, its result is treated as lost.
RESULT_GRACE = timedelta(minutes=5)
# A failed destroy is retried until this many have run, then left for an operator.
MAX_DESTROY_ATTEMPTS = 3
RETRY_DESTROY_AFTER = timedelta(minutes=30)
# Each READY environment gets a refresh-only check this often, or sooner when one is requested.
DRIFT_INTERVAL = timedelta(hours=24)
RECONCILER = "reconciler"
# Every sweep logs each of these, zero included, so the metrics built from them have no gaps.
OUTCOMES = (
    "expired",
    "retried",
    "retry_waiting",
    "needs_attention",
    "drift_started",
    "drifted",
    "redriven",
    "restored",
    "failed",
    "refused",
    "error",
)

_S = EnvironmentState
IN_FLIGHT = (_S.PLANNING, _S.PROVISIONING, _S.DESTROYING)

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


class ResultArchive(Protocol):
    def fetch(self, environment_id: str, operation_id: str) -> str | None: ...


class WorkQueue(Protocol):
    def send(self, environment_id: str, operation_id: str, deduplication_id: str) -> None: ...


class S3Results:
    """Results the pipelines store before sending them, read when the message was lost."""

    def __init__(self, client: Any, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    def fetch(self, environment_id: str, operation_id: str) -> str | None:
        key = f"results/{environment_id}/{operation_id}.json"
        try:
            body = self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read()
        except self._client.exceptions.NoSuchKey:
            return None
        return str(body.decode())


class SqsWork:
    def __init__(self, client: Any, queue_url: str) -> None:
        self._client = client
        self._queue_url = queue_url

    def send(self, environment_id: str, operation_id: str, deduplication_id: str) -> None:
        self._client.send_message(
            QueueUrl=self._queue_url,
            MessageBody=json.dumps(
                {"environment_id": environment_id, "operation_id": operation_id}
            ),
            MessageGroupId=environment_id,
            MessageDeduplicationId=deduplication_id,
        )


class Reconciler:
    def __init__(
        self,
        store: Store,
        runs: RunLookup,
        archive: ResultArchive,
        queue: WorkQueue,
        clock: Callable[[], datetime],
    ) -> None:
        self._store = store
        self._runs = runs
        self._archive = archive
        self._queue = queue
        self._clock = clock

    def run(self) -> dict[str, int]:
        """Sweep once; one environment's failure never stops the others."""
        counts: Counter[str] = Counter()
        sweeps = [(_S.READY, self._check_ready), (_S.AWAITING_APPROVAL, self._expire)]
        sweeps += [(_S.FAILED, self._check_failed)]
        sweeps += [(state, self._check_in_flight) for state in IN_FLIGHT]
        for state, check in sweeps:
            for environment in self._store.all_in_state(state):
                fields = {"environment_id": environment.environment_id}
                if environment.operation is not None:
                    fields["operation_id"] = environment.operation.operation_id
                try:
                    outcome = check(environment)
                except (ClientError, ConflictError, GitHubError) as error:
                    logger.warning("environment check failed", extra=fields | {"error": str(error)})
                    outcome = "error"
                if outcome:
                    logger.info("environment checked", extra=fields | {"outcome": outcome})
                    counts[outcome] += 1
                if environment.drift is not None and environment.drift.drifted:
                    counts["drifted"] += 1
        return dict(counts)

    def _write(
        self,
        environment: Environment,
        event: Event,
        action: str,
        outcome: str,
        detail: str,
    ) -> None:
        now = self._clock()
        updated = apply_event(environment, event, now)
        self._store.replace(
            updated,
            environment.version,
            AuditEvent(
                environment.environment_id,
                RECONCILER,
                action,
                outcome,
                detail[:500],
                now,
                updated.version,
            ),
        )

    def _expire(self, environment: Environment) -> str | None:
        if environment.request.expires_at > self._clock():
            return None
        if environment.state is _S.AWAITING_APPROVAL and not environment.resources_may_exist:
            self._write(
                environment, Reject(actor=RECONCILER), "expire", "allowed", "nothing deployed"
            )
            return "expired"
        operation_id = f"op-{uuid.uuid4().hex}"
        event = StartDestroy(
            operation_id=operation_id, nonce=secrets.token_urlsafe(32), reason="expired"
        )
        self._write(environment, event, "expire", "allowed", operation_id)
        return "expired"

    def _check_ready(self, environment: Environment) -> str | None:
        expired = self._expire(environment)
        if expired:
            return expired
        check = environment.drift_check
        if (
            check is not None
            and environment.drift_requested_at is None
            and self._clock() - check.started_at < DRIFT_INTERVAL
        ):
            return None
        check_id, nonce = f"drift-{uuid.uuid4().hex}", secrets.token_urlsafe(32)
        request = environment.request
        # Dispatched before it is recorded, so a GitHub failure leaves the check due next sweep.
        self._runs.dispatch(
            DRIFT_WORKFLOW,
            WORKFLOW_REF,
            {
                "environment_id": environment.environment_id,
                "request_id": request.request_id,
                "size": request.size,
                "check_id": check_id,
                "nonce": nonce,
            },
        )
        event = StartDriftCheck(check_id=check_id, nonce=nonce)
        self._write(environment, event, "drift-check", "allowed", check_id)
        return "drift_started"

    def _check_failed(self, environment: Environment) -> str | None:
        operation = environment.operation
        if operation is None or operation.kind is not OperationKind.DESTROY:
            return self._expire(environment)
        if environment.destroy_attempts >= MAX_DESTROY_ATTEMPTS:
            return "needs_attention"
        failed_at = operation.finished_at or operation.started_at
        if self._clock() - failed_at < RETRY_DESTROY_AFTER:
            return "retry_waiting"
        operation_id = f"op-{uuid.uuid4().hex}"
        event = StartDestroy(
            operation_id=operation_id, nonce=secrets.token_urlsafe(32), reason="retry"
        )
        self._write(environment, event, "retry-destroy", "allowed", operation_id)
        return "retried"

    def _check_in_flight(self, environment: Environment) -> str | None:
        operation = environment.operation
        if operation is None or operation.status is not OperationStatus.PENDING:
            return None
        now = self._clock()
        record = self._store.dispatch_record(environment.environment_id, operation.operation_id)
        if record is None:
            if now - operation.started_at < STUCK_AFTER:
                return None
            # One retry per sweep window; the worker ignores duplicates anyway.
            window = int(now.timestamp() // STUCK_AFTER.total_seconds())
            self._queue.send(
                environment.environment_id,
                operation.operation_id,
                f"redrive-{operation.operation_id}-{window}",
            )
            self._store.audit(
                AuditEvent(
                    environment.environment_id,
                    RECONCILER,
                    "redrive",
                    "allowed",
                    operation.operation_id,
                    now,
                )
            )
            return "redriven"
        run_id = record.get("run_id") or self._find_run(operation)
        if run_id is None:
            return None
        try:
            status = self._runs.status(run_id)
        except GitHubError as error:
            if error.status != 404:
                raise
            # A deleted run can never report, so it is repaired now instead of erroring every sweep.
            return self._repair(environment, operation, run_id, "deleted")
        if not status.completed or now - status.updated_at < RESULT_GRACE:
            return None
        return self._repair(environment, operation, run_id, status.conclusion)

    def _find_run(self, operation: Operation) -> str | None:
        since = operation.started_at - FIND_MARGIN
        run = self._runs.find(WORKFLOWS[operation.kind], operation.operation_id, since)
        return run.run_id if run else None

    def _repair(
        self, environment: Environment, operation: Operation, run_id: str, conclusion: str | None
    ) -> str:
        stored = self._archive.fetch(environment.environment_id, operation.operation_id)
        if stored is None:
            reason = f"run {run_id} finished ({conclusion}) without reporting a result"
            failure = OperationFailed(operation_id=operation.operation_id, reason=reason)
            self._write(
                environment, failure, "repair", "failed", f"{operation.operation_id}: {reason}"
            )
            return "failed"
        action = f"{operation.kind}-result"
        try:
            result = PipelineResult.model_validate_json(stored)
            self._write(
                environment,
                ResultReceived(result=result),
                action,
                "allowed",
                f"{result.operation_id} {result.status} run {result.run_id}, restored from storage",
            )
        except (ContractError, ValidationError) as error:
            self._store.audit(
                AuditEvent(
                    environment.environment_id,
                    RECONCILER,
                    action,
                    "refused",
                    f"{operation.operation_id}: stored result rejected: {error}"[:500],
                    self._clock(),
                )
            )
            return "refused"
        return "restored"


def _now() -> datetime:
    return datetime.now(UTC)


@cache
def _reconciler() -> Reconciler:
    def private_key() -> str:
        secret = boto3.client("secretsmanager").get_secret_value(
            SecretId=os.environ["GITHUB_APP_KEY_SECRET"]
        )
        return str(secret["SecretString"])

    app = GitHubApp(
        os.environ["GITHUB_APP_CLIENT_ID"],
        os.environ["GITHUB_INSTALLATION_ID"],
        cache(private_key),
        _now,
    )
    return Reconciler(
        Store(boto3.client("dynamodb"), os.environ["CONTROL_TABLE"]),
        GitHubRuns(app, os.environ["GITHUB_REPOSITORY"]),
        S3Results(boto3.client("s3"), os.environ["STATE_BUCKET"]),
        SqsWork(boto3.client("sqs"), os.environ["WORK_QUEUE_URL"]),
        _now,
    )


def handle(event: dict[str, Any], context: object) -> dict[str, int]:
    counts = _reconciler().run()
    logger.info("sweep", extra={outcome: counts.get(outcome, 0) for outcome in OUTCOMES})
    return counts
