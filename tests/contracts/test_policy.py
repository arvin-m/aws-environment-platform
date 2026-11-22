"""Request policy: template allowlist, size, and lifetime limits."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from envplat_contracts.errors import PolicyViolationError
from envplat_contracts.models import EnvironmentRequest
from envplat_contracts.policy import Policy, validate_request

NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)


def _request(**overrides: Any) -> EnvironmentRequest:
    fields: dict[str, Any] = {
        "environment_id": "demo-0001",
        "request_id": "req-0001",
        "owner": "alice",
        "template": "orders-api",
        "template_version": "1.1.0",
        "size": "small",
        "expires_at": NOW + timedelta(days=1),
    }
    return EnvironmentRequest(**(fields | overrides))


def test_allowed_request_passes() -> None:
    validate_request(_request(), Policy(), NOW)


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"template": "web-app"}, "template 'web-app' is not allowed"),
        ({"template_version": "0.9.0"}, "template version '0.9.0' is not allowed"),
        ({"expires_at": NOW + timedelta(minutes=30)}, "at least"),
        ({"expires_at": NOW + timedelta(minutes=58)}, "at least"),
        ({"expires_at": NOW + timedelta(days=8)}, "at most"),
        ({"expires_at": NOW - timedelta(hours=1)}, "at least"),
    ],
)
def test_policy_rejections(override: dict[str, Any], reason: str) -> None:
    with pytest.raises(PolicyViolationError, match=reason):
        validate_request(_request(**override), Policy(), NOW)


def test_policy_can_restrict_sizes() -> None:
    with pytest.raises(PolicyViolationError, match="size 'medium'"):
        validate_request(_request(size="medium"), Policy(sizes=frozenset({"small"})), NOW)


def test_every_violation_is_reported() -> None:
    with pytest.raises(PolicyViolationError) as caught:
        validate_request(
            _request(template="web-app", expires_at=NOW + timedelta(days=30)), Policy(), NOW
        )
    assert len(caught.value.reasons) == 2


@pytest.mark.parametrize(
    "override",
    [
        {"environment_id": "Demo"},
        {"environment_id": "a;rm"},
        {"size": "large"},
        {"expires_at": datetime(2026, 11, 3, 12, 0)},
        {"owner": ""},
        {"unexpected": "field"},
    ],
    ids=["uppercase-id", "shell-id", "unknown-size", "naive-expiry", "empty-owner", "extra-field"],
)
def test_malformed_requests_fail_validation(override: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _request(**override)


def test_minimum_lifetime_measured_by_the_client_is_accepted() -> None:
    # A client asking for exactly the minimum computes the expiry a moment before the check runs.
    requested = _request(expires_at=NOW + timedelta(hours=1))
    validate_request(requested, Policy(), NOW + timedelta(seconds=2))
