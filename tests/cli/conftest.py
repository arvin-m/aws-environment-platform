"""CLI fixtures: the real API in-process, and callers identified by token-shaped values."""

import base64
import json
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from typer.testing import CliRunner, Result

from envctl import auth, main
from envplat_backend.api import app, get_caller, get_service
from envplat_backend.identity import Caller, caller_from_claims
from envplat_backend.service import EnvironmentService

API_URL = "http://testserver"
LOGIN_URL = "https://login.test"
CLIENT_ID = "cli-client"

USERS = {
    "alice": ["requester"],
    "carol": ["requester"],
    "bob": ["approver"],
    "dana": ["requester", "approver"],
    "olga": ["operator"],
}


def token_for(user: str) -> str:
    """An unsigned token with Cognito-shaped claims; the test API trusts it like the authorizer."""

    def part(data: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    claims = {"sub": f"sub-{user}", "username": user, "cognito:groups": USERS[user]}
    return f"{part({'alg': 'none'})}.{part(claims)}.signature"


def _caller_from_token(request: Request) -> Caller:
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="missing identity")
    return caller_from_claims(auth.claims(header.removeprefix("Bearer ")))


Run = Callable[..., Result]


@pytest.fixture
def make_token() -> Callable[[str], str]:
    return token_for


@pytest.fixture
def run(
    service: EnvironmentService,
    clock: Callable[[], datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Run]:
    """Run envctl as a signed-in user against the in-process API."""
    app.dependency_overrides[get_service] = lambda: service
    app.dependency_overrides[get_caller] = _caller_from_token
    monkeypatch.setenv("ENVCTL_API_URL", API_URL)
    monkeypatch.setenv("ENVCTL_LOGIN_URL", LOGIN_URL)
    monkeypatch.setenv("ENVCTL_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(
        main,
        "http_client",
        lambda base_url="": TestClient(app, base_url=base_url) if base_url else httpx2.Client(),
    )
    monkeypatch.setattr(main, "now", clock)

    def invoke(user: str | None, *args: str, input: str | None = None) -> Result:
        directory = tmp_path / (user or "anonymous")
        monkeypatch.setenv("ENVCTL_CONFIG_DIR", str(directory))
        if user is not None:
            auth.TokenCache(directory / "tokens.json").save(
                auth.Tokens(token_for(user), "refresh", clock() + timedelta(hours=1))
            )
        return CliRunner().invoke(main.app, list(args), input=input)

    yield invoke
    app.dependency_overrides.clear()
