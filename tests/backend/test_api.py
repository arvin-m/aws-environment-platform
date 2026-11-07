"""HTTP API routing."""

import json

import pytest

from envplat_backend.api import handle


def _event(method: str, path: str) -> dict[str, object]:
    return {"requestContext": {"http": {"method": method, "path": path}}}


def test_health_reports_ok() -> None:
    response = handle(_event("GET", "/health"), None)
    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {"status": "ok"}


@pytest.mark.parametrize(("method", "path"), [("GET", "/other"), ("POST", "/health")])
def test_other_requests_are_not_found(method: str, path: str) -> None:
    assert handle(_event(method, path), None)["statusCode"] == 404
