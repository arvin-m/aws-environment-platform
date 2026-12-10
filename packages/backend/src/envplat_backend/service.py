"""Environment actions: authorize, apply the state machine, persist with an audit event."""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from envplat_backend import authorization as authz
from envplat_backend.errors import (
    ConflictError,
    DecisionError,
    NotFoundError,
    ProvisioningDisabledError,
    describe,
)
from envplat_backend.identity import Caller, Role
from envplat_backend.store import AuditEvent, Store
from envplat_contracts.errors import ContractError
from envplat_contracts.models import Environment, EnvironmentRequest, new_environment
from envplat_contracts.policy import Policy, validate_request
from envplat_contracts.states import EnvironmentState
from envplat_contracts.transitions import (
    Approve,
    Event,
    Reject,
    RequestDriftCheck,
    StartDestroy,
    StartPlan,
    apply_event,
)


def _operation() -> tuple[str, str]:
    return f"op-{uuid.uuid4().hex}", secrets.token_urlsafe(32)


class EnvironmentService:
    def __init__(
        self, store: Store, clock: Callable[[], datetime], policy: Policy | None = None
    ) -> None:
        self._store = store
        self._clock = clock
        self._policy = policy or Policy()

    def _refuse(
        self, caller: Caller, environment_id: str | None, action: str, error: Exception
    ) -> None:
        self._store.audit(
            AuditEvent(
                environment_id,
                caller.subject,
                action,
                "refused",
                describe(error)[:500],
                self._clock(),
            )
        )

    def _load(self, environment_id: str) -> Environment:
        environment = self._store.get(environment_id)
        if environment is None:
            raise NotFoundError(f"environment {environment_id!r} not found")
        return environment

    def _require_provisioning(self) -> None:
        if not self._store.provisioning_enabled():
            raise ProvisioningDisabledError("provisioning is disabled by an operator")

    def request(
        self,
        caller: Caller,
        *,
        environment_id: str,
        request_id: str,
        template: str,
        template_version: str,
        size: str,
        expires_at: datetime,
    ) -> tuple[Environment, bool]:
        """Record a request and start its plan; a repeated request ID returns the original."""
        existing = self._store.request_owner(request_id)
        if existing is not None:
            existing_id, owner = existing
            if owner == caller.subject and existing_id == environment_id:
                return self._load(existing_id), False
            raise ConflictError("request ID already used for a different request")
        try:
            authz.require_create(caller)
            self._require_provisioning()
            request = EnvironmentRequest.model_validate(
                {
                    "environment_id": environment_id,
                    "request_id": request_id,
                    "owner": caller.subject,
                    "template": template,
                    "template_version": template_version,
                    "size": size,
                    "expires_at": expires_at,
                }
            )
            now = self._clock()
            validate_request(request, self._policy, now)
            operation_id, nonce = _operation()
            environment = apply_event(
                new_environment(request, now),
                StartPlan(operation_id=operation_id, nonce=nonce),
                now,
            )
            self._store.create(
                environment,
                request_id,
                AuditEvent(
                    environment_id,
                    caller.subject,
                    "request",
                    "allowed",
                    operation_id,
                    now,
                    environment.version,
                ),
                max_active_per_owner=self._policy.max_active_per_owner,
                max_active=self._policy.max_active,
            )
        except (DecisionError, ContractError, ValidationError) as error:
            self._refuse(caller, environment_id, "request", error)
            raise
        return environment, True

    def _transition(
        self,
        caller: Caller,
        environment_id: str,
        action: str,
        check: Callable[[Caller, Environment], None],
        build: Callable[[Environment], Event],
        *,
        needs_provisioning: bool = False,
    ) -> Environment:
        environment = self._load(environment_id)
        try:
            check(caller, environment)
            if needs_provisioning:
                self._require_provisioning()
            event = build(environment)
            now = self._clock()
            updated = apply_event(environment, event, now)
            if updated is environment:
                return environment
            detail = getattr(event, "operation_id", "")
            self._store.replace(
                updated,
                environment.version,
                AuditEvent(
                    environment_id, caller.subject, action, "allowed", detail, now, updated.version
                ),
            )
        except (DecisionError, ContractError, ValidationError) as error:
            self._refuse(caller, environment_id, action, error)
            raise
        return updated

    def plan(
        self, caller: Caller, environment_id: str, revision: dict[str, Any] | None = None
    ) -> Environment:
        def build(environment: Environment) -> Event:
            operation_id, nonce = _operation()
            revised = None
            if revision:
                revised = environment.request.model_copy(update=revision)
                revised = EnvironmentRequest.model_validate(revised.model_dump())
                validate_request(revised, self._policy, self._clock())
            return StartPlan(operation_id=operation_id, nonce=nonce, revised_request=revised)

        return self._transition(
            caller, environment_id, "plan", authz.require_plan, build, needs_provisioning=True
        )

    def approve(
        self, caller: Caller, environment_id: str, *, plan_sha256: str, request_revision: int
    ) -> Environment:
        def build(environment: Environment) -> Event:
            operation_id, nonce = _operation()
            return Approve(
                operation_id=operation_id,
                nonce=nonce,
                approver=caller.subject,
                request_revision=request_revision,
                plan_sha256=plan_sha256,
            )

        return self._transition(
            caller, environment_id, "approve", authz.require_approve, build, needs_provisioning=True
        )

    def reject(self, caller: Caller, environment_id: str) -> Environment:
        return self._transition(
            caller,
            environment_id,
            "reject",
            authz.require_reject,
            lambda environment: Reject(actor=caller.subject),
        )

    def destroy(self, caller: Caller, environment_id: str) -> Environment:
        def build(environment: Environment) -> Event:
            operation_id, nonce = _operation()
            owner = caller.subject == environment.request.owner
            return StartDestroy(
                operation_id=operation_id, nonce=nonce, reason="requested" if owner else "cleanup"
            )

        return self._transition(caller, environment_id, "destroy", authz.require_destroy, build)

    def request_drift_check(self, caller: Caller, environment_id: str) -> Environment:
        """Ask the next sweep to check for drift; a repeated request changes nothing."""
        return self._transition(
            caller,
            environment_id,
            "request-drift-check",
            authz.require_drift_check,
            lambda environment: RequestDriftCheck(),
        )

    def get(self, caller: Caller, environment_id: str) -> Environment:
        environment = self._load(environment_id)
        authz.require_view(caller, environment)
        return environment

    def audit_events(self, caller: Caller, environment_id: str) -> list[dict[str, Any]]:
        self.get(caller, environment_id)
        return self._store.audit_events(environment_id)

    def list(self, caller: Caller, state: EnvironmentState | None = None) -> list[Environment]:
        if caller.has(Role.APPROVER) or caller.has(Role.OPERATOR):
            states = [state] if state else list(EnvironmentState)
            return [e for s in states for e in self._store.by_state(s)]
        return [e for e in self._store.by_owner(caller.subject) if state in (None, e.state)]

    def set_provisioning(self, caller: Caller, enabled: bool) -> None:
        try:
            authz.require_operator(caller)
        except DecisionError as error:
            self._refuse(caller, None, "set-provisioning", error)
            raise
        self._store.set_provisioning(
            enabled,
            AuditEvent(
                None, caller.subject, "set-provisioning", "allowed", str(enabled), self._clock()
            ),
        )
