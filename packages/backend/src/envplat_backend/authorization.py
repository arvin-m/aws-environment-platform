"""Role and ownership rules, checked before any state transition."""

from __future__ import annotations

from envplat_backend.errors import ForbiddenError
from envplat_backend.identity import Caller, Role
from envplat_contracts.models import Environment


def _owns(caller: Caller, environment: Environment) -> bool:
    return caller.subject == environment.request.owner


def _reviewer(caller: Caller) -> bool:
    return caller.has(Role.APPROVER) or caller.has(Role.OPERATOR)


def require_create(caller: Caller) -> None:
    if not caller.has(Role.REQUESTER):
        raise ForbiddenError("only requesters can request environments")


def require_view(caller: Caller, environment: Environment) -> None:
    if not (_owns(caller, environment) or _reviewer(caller)):
        raise ForbiddenError("only the owner, approvers, and operators can view this environment")


def require_plan(caller: Caller, environment: Environment) -> None:
    if not (_owns(caller, environment) or caller.has(Role.OPERATOR)):
        raise ForbiddenError("only the owner or an operator can plan this environment")


def require_approve(caller: Caller, environment: Environment) -> None:
    if not caller.has(Role.APPROVER):
        raise ForbiddenError("only approvers can approve")
    if _owns(caller, environment):
        raise ForbiddenError("the requester cannot approve their own request")


def require_reject(caller: Caller, environment: Environment) -> None:
    if not (_owns(caller, environment) or caller.has(Role.APPROVER)):
        raise ForbiddenError("only an approver or the owner can reject this request")


def require_destroy(caller: Caller, environment: Environment) -> None:
    if not (_owns(caller, environment) or caller.has(Role.OPERATOR)):
        raise ForbiddenError("only the owner or an operator can destroy this environment")


def require_drift_check(caller: Caller, environment: Environment) -> None:
    if not (_owns(caller, environment) or _reviewer(caller)):
        raise ForbiddenError("only the owner, approvers, and operators can check drift")


def require_operator(caller: Caller) -> None:
    if not caller.has(Role.OPERATOR):
        raise ForbiddenError("only operators can change platform settings")
