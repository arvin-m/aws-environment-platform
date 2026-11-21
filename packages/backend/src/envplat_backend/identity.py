"""Caller identity taken from the claims the JWT authorizer validated."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class Role(StrEnum):
    REQUESTER = "requester"
    APPROVER = "approver"
    OPERATOR = "operator"


@dataclass(frozen=True)
class Caller:
    subject: str
    username: str
    roles: frozenset[Role]

    def has(self, role: Role) -> bool:
        return role in self.roles


def _groups(value: Any) -> list[str]:
    # API Gateway passes list claims to Lambda as a bracketed, space-separated string.
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, str):
        return value.strip("[]").split()
    return []


def caller_from_claims(claims: Mapping[str, Any]) -> Caller:
    """Build the caller from validated token claims; unknown groups are ignored."""
    known = {r.value for r in Role}
    return Caller(
        subject=str(claims["sub"]),
        username=str(claims.get("username", claims["sub"])),
        roles=frozenset(Role(g) for g in _groups(claims.get("cognito:groups")) if g in known),
    )
