"""Errors the API maps to HTTP responses."""

from __future__ import annotations

from pydantic import ValidationError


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


def describe(error: Exception) -> str:
    """Return a refusal reason; validation errors become one `field: problem` per error."""
    if isinstance(error, ValidationError):
        return "; ".join(
            f"{'.'.join(str(part) for part in item['loc']) or 'request'}: {item['msg']}"
            for item in error.errors()
        )
    return str(error)
