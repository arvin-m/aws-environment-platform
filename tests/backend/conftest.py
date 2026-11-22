"""Backend fixtures: test callers and an API client that calls as one of them."""

from collections.abc import Callable, Iterator

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from envplat_backend.api import app, get_caller, get_service
from envplat_backend.identity import Caller, Role
from envplat_backend.service import EnvironmentService

CALLERS = {
    "alice": Caller("sub-alice", "alice", frozenset({Role.REQUESTER})),
    "carol": Caller("sub-carol", "carol", frozenset({Role.REQUESTER})),
    "bob": Caller("sub-bob", "bob", frozenset({Role.APPROVER})),
    "olga": Caller("sub-olga", "olga", frozenset({Role.OPERATOR})),
    "nobody": Caller("sub-nobody", "nobody", frozenset()),
}


def _test_caller(request: Request) -> Caller:
    return CALLERS[request.headers["x-test-user"]]


@pytest.fixture
def as_user(service: EnvironmentService) -> Iterator[Callable[[str], TestClient]]:
    """Return a client that calls the API as the named test user."""
    app.dependency_overrides[get_service] = lambda: service
    app.dependency_overrides[get_caller] = _test_caller

    def client_for(name: str) -> TestClient:
        return TestClient(app, headers={"x-test-user": name})

    yield client_for
    app.dependency_overrides.clear()
