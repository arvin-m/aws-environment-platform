"""Platform policy checks applied to a request before anything is planned."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from envplat_contracts.errors import PolicyViolationError
from envplat_contracts.models import EnvironmentRequest


@dataclass(frozen=True)
class Policy:
    templates: Mapping[str, frozenset[str]] = field(
        default_factory=lambda: {"orders-api": frozenset({"1.1.0"})}
    )
    sizes: frozenset[str] = frozenset({"small", "medium"})
    min_lifetime: timedelta = timedelta(hours=1)
    # Expiry is computed by the client, so it arrives slightly after it was measured.
    clock_allowance: timedelta = timedelta(minutes=1)
    max_lifetime: timedelta = timedelta(days=7)
    # Environments not yet DESTROYED; checked in the write that records a request.
    max_active_per_owner: int = 3
    max_active: int = 10


def validate_request(request: EnvironmentRequest, policy: Policy, now: datetime) -> None:
    """Raise PolicyViolationError listing every rule the request breaks."""
    reasons: list[str] = []
    versions = policy.templates.get(request.template)
    if versions is None:
        reasons.append(f"template {request.template!r} is not allowed")
    elif request.template_version not in versions:
        reasons.append(f"template version {request.template_version!r} is not allowed")
    if request.size not in policy.sizes:
        reasons.append(f"size {request.size!r} is not allowed")
    lifetime = request.expires_at - now
    if lifetime < policy.min_lifetime - policy.clock_allowance:
        reasons.append(f"expiry must be at least {policy.min_lifetime} from now")
    if lifetime > policy.max_lifetime:
        reasons.append(f"expiry must be at most {policy.max_lifetime} from now")
    if reasons:
        raise PolicyViolationError(reasons)
