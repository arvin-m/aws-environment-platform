"""Errors the API maps to HTTP responses."""

from __future__ import annotations


class DecisionError(Exception):
    """Base class for refused API decisions."""


class ForbiddenError(DecisionError):
    """The caller's role or ownership does not allow the action."""


class NotFoundError(DecisionError):
    """The environment does not exist."""


class ConflictError(DecisionError):
    """The action conflicts with the environment's current record."""


class ProvisioningDisabledError(DecisionError):
    """Operators have turned provisioning off."""
