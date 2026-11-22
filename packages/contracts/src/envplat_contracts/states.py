"""Environment lifecycle states and the transitions allowed between them."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum


class EnvironmentState(StrEnum):
    REQUESTED = "REQUESTED"
    PLANNING = "PLANNING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    PROVISIONING = "PROVISIONING"
    READY = "READY"
    DESTROYING = "DESTROYING"
    DESTROYED = "DESTROYED"
    FAILED = "FAILED"


class OperationKind(StrEnum):
    PLAN = "plan"
    APPLY = "apply"
    DESTROY = "destroy"


class OperationStatus(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


_S = EnvironmentState

TRANSITIONS: Mapping[EnvironmentState, frozenset[EnvironmentState]] = {
    _S.REQUESTED: frozenset({_S.PLANNING}),
    _S.PLANNING: frozenset({_S.AWAITING_APPROVAL, _S.FAILED}),
    _S.AWAITING_APPROVAL: frozenset({_S.PLANNING, _S.PROVISIONING, _S.DESTROYING, _S.DESTROYED}),
    _S.PROVISIONING: frozenset({_S.READY, _S.FAILED}),
    _S.READY: frozenset({_S.DESTROYING}),
    _S.DESTROYING: frozenset({_S.DESTROYED, _S.FAILED}),
    _S.FAILED: frozenset({_S.PLANNING, _S.DESTROYING}),
    _S.DESTROYED: frozenset(),
}


def is_allowed(source: EnvironmentState, target: EnvironmentState) -> bool:
    return target in TRANSITIONS[source]
