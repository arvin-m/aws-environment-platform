"""A whole platform in one process: service, worker, results, reconciler, and a fake GitHub."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from envplat_backend.github import GitHubError, Run, RunStatus
from envplat_backend.identity import Caller, Role
from envplat_backend.reconciler import Reconciler, S3Results
from envplat_backend.service import EnvironmentService
from envplat_backend.store import Store
from envplat_backend.worker import Dispatcher, ResultHandler
from envplat_contracts.models import Environment

BUCKET = "state-bucket"
PLAN_SHA = "a" * 64
ALICE = Caller("sub-alice", "alice", frozenset({Role.REQUESTER}))
BOB = Caller("sub-bob", "bob", frozenset({Role.APPROVER}))
OLGA = Caller("sub-olga", "olga", frozenset({Role.OPERATOR}))


@dataclass
class FakeRun:
    run_id: str
    workflow: str
    inputs: dict[str, str]
    created_at: datetime
    completed: bool = False
    conclusion: str | None = None
    updated_at: datetime | None = None


@dataclass
class FakeGitHub:
    """Workflow runs as GitHub keeps them; dispatches can fail after the run has started."""

    clock: Callable[[], datetime]
    runs: list[FakeRun] = field(default_factory=list)
    timeouts: int = 0

    def find(self, workflow: str, operation_id: str, since: datetime) -> Run | None:
        for run in self.runs:
            if (
                run.workflow == workflow
                and run.inputs.get("operation_id") == operation_id
                and run.created_at >= since
            ):
                return Run(run.run_id, f"https://example.test/runs/{run.run_id}")
        return None

    def dispatch(self, workflow: str, ref: str, inputs: dict[str, str]) -> Run | None:
        run = FakeRun(str(100 + len(self.runs)), workflow, inputs, self.clock())
        self.runs.append(run)
        if self.timeouts:
            self.timeouts -= 1
            raise GitHubError(504, "Gateway timeout")
        return Run(run.run_id, f"https://example.test/runs/{run.run_id}")

    def status(self, run_id: str) -> RunStatus:
        run = self.run(run_id)
        return RunStatus(run.completed, run.conclusion, run.updated_at or run.created_at)

    def run(self, run_id: str) -> FakeRun:
        return next(run for run in self.runs if run.run_id == run_id)

    def for_operation(self, operation_id: str) -> list[FakeRun]:
        return [run for run in self.runs if run.inputs.get("operation_id") == operation_id]


class Queue:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def send(self, environment_id: str, operation_id: str, deduplication_id: str) -> None:
        self.messages.append((environment_id, operation_id))


@dataclass
class Platform:
    store: Store
    service: EnvironmentService
    github: FakeGitHub
    queue: Queue
    s3: Any
    clock: Any

    def worker(self) -> Dispatcher:
        """A worker as a fresh Lambda instance would build it."""
        return Dispatcher(self.store, self.github, self.clock)

    def reconciler(self) -> Reconciler:
        return Reconciler(
            self.store, self.github, S3Results(self.s3, BUCKET), self.queue, self.clock
        )

    def environment(self, environment_id: str = "demo-0001") -> Environment:
        environment = self.store.get(environment_id)
        assert environment is not None
        return environment

    def deliver(self, environment_id: str = "demo-0001") -> str:
        """Deliver the work message the table stream produces for the pending operation."""
        operation = self.environment(environment_id).operation
        assert operation is not None
        return self.worker().dispatch(environment_id, operation.operation_id)

    def deliver_queued(self) -> list[str]:
        messages, self.queue.messages = self.queue.messages, []
        return [self.worker().dispatch(env, op) for env, op in messages]

    def finish_run(
        self, environment_id: str = "demo-0001", status: str = "succeeded", report: bool = True
    ) -> str:
        """Finish the pending operation's run the way a pipeline does; return its result."""
        operation = self.environment(environment_id).operation
        assert operation is not None
        [run] = self.github.for_operation(operation.operation_id)
        body = json.dumps(
            {
                "operation_id": run.inputs["operation_id"],
                "nonce": run.inputs["nonce"],
                "environment_id": environment_id,
                "phase": operation.kind.value,
                "status": status,
                "run_id": run.run_id,
                "run_attempt": "1",
                "outputs": _outputs(operation.kind.value, status),
            }
        )
        key = f"results/{environment_id}/{operation.operation_id}.json"
        self.s3.put_object(Bucket=BUCKET, Key=key, Body=body.encode())
        run.completed, run.conclusion = True, "success" if status == "succeeded" else "failure"
        run.updated_at = self.clock()
        if report:
            ResultHandler(self.store, self.clock).receive(body)
        return body

    def finish_drift_check(
        self, resources: list[dict[str, Any]], environment_id: str = "demo-0001"
    ) -> str:
        """Finish the latest drift run the way the drift workflow does; return its report."""
        run = [r for r in self.github.runs if r.workflow == "drift.yml"][-1]
        body = json.dumps(
            {
                "operation_id": run.inputs["check_id"],
                "nonce": run.inputs["nonce"],
                "environment_id": environment_id,
                "phase": "drift",
                "status": "succeeded",
                "run_id": run.run_id,
                "run_attempt": "1",
                "outputs": {"resources": resources},
            }
        )
        run.completed, run.conclusion, run.updated_at = True, "success", self.clock()
        ResultHandler(self.store, self.clock).receive(body)
        return body

    def request(self, environment_id: str = "demo-0001", hours: int = 4) -> Environment:
        environment, _ = self.service.request(
            ALICE,
            environment_id=environment_id,
            request_id=f"req-{environment_id}",
            template="orders-api",
            template_version="1.1.0",
            size="small",
            expires_at=self.clock() + timedelta(hours=hours),
        )
        return environment

    def provisioning(self, environment_id: str = "demo-0001", hours: int = 4) -> Environment:
        self.request(environment_id, hours)
        self.deliver(environment_id)
        self.finish_run(environment_id)
        self.service.approve(BOB, environment_id, plan_sha256=PLAN_SHA, request_revision=1)
        self.deliver(environment_id)
        return self.environment(environment_id)

    def ready(self, environment_id: str = "demo-0001", hours: int = 4) -> Environment:
        self.provisioning(environment_id, hours)
        self.finish_run(environment_id)
        return self.environment(environment_id)

    def actions(self, environment_id: str = "demo-0001") -> list[tuple[str, str, str]]:
        return [
            (e["actor"], e["action"], e["outcome"]) for e in self.store.audit_events(environment_id)
        ]


def _outputs(phase: str, status: str) -> dict[str, Any]:
    if status != "succeeded":
        return {}
    if phase == "plan":
        return {
            "bundle_sha256": PLAN_SHA,
            "source_sha": "b" * 40,
            "template_version": "1.1.0",
            "changes": {"create": 12},
        }
    if phase == "apply":
        return {"endpoint": "https://example.test/", "inventory": {"table": "orders"}}
    return {}
