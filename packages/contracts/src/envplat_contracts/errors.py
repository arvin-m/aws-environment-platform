"""Errors raised when a request or event breaks a contract rule."""

from __future__ import annotations


class ContractError(Exception):
    """Base class for rejected requests and events."""


class InvalidTransitionError(ContractError):
    """The event is not allowed in the environment's current state."""


class StaleResultError(ContractError):
    """A pipeline result does not belong to the environment's current operation."""


class SelfApprovalError(ContractError):
    """The requester tried to approve their own request."""


class ApprovalMismatchError(ContractError):
    """The approval names a plan or request revision other than the current one."""


class ApprovalExpiredError(ContractError):
    """The plan is older than the approval window."""


class PolicyViolationError(ContractError):
    """The request breaks one or more platform policy rules."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons
