"""GitHub App tokens and workflow runs against a recorded transport."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from envplat_backend.github import API_VERSION, GitHubApp, GitHubError, GitHubRuns, Run, RunStatus

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.TraditionalOpenSSL,
    serialization.NoEncryption(),
).decode()


class Transport:
    def __init__(self, *responses: tuple[int, Any]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str, dict[str, str], Any]] = []

    def __call__(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> tuple[int, bytes]:
        self.calls.append((method, url, headers, json.loads(body) if body else None))
        status, payload = self.responses.pop(0)
        return status, json.dumps(payload).encode() if payload is not None else b""


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


def _token_response(expires_in: timedelta = timedelta(hours=1)) -> tuple[int, Any]:
    return 201, {"token": "ghs_test", "expires_at": (NOW + expires_in).isoformat()}


def _app(transport: Transport, clock: Clock | None = None) -> GitHubApp:
    return GitHubApp("Iv23client", "1234", lambda: PEM, clock or Clock(), transport)


def test_app_jwt_is_signed_by_the_key_and_short_lived() -> None:
    token = _app(Transport()).app_jwt()
    claims = jwt.decode(
        token, KEY.public_key(), algorithms=["RS256"], options={"verify_exp": False}
    )
    assert claims["iss"] == "Iv23client"
    assert claims["iat"] == int((NOW - timedelta(seconds=60)).timestamp())
    assert claims["exp"] == int((NOW + timedelta(minutes=9)).timestamp())


def test_installation_token_is_cached_until_close_to_expiry() -> None:
    transport = Transport(_token_response(), _token_response())
    clock = Clock()
    app = _app(transport, clock)
    assert app.token() == app.token() == "ghs_test"
    assert len(transport.calls) == 1
    method, url, headers, _ = transport.calls[0]
    assert (method, url) == ("POST", "https://api.github.com/app/installations/1234/access_tokens")
    assert headers["X-GitHub-Api-Version"] == API_VERSION
    clock.now = NOW + timedelta(minutes=56)
    app.token()
    assert len(transport.calls) == 2


def test_failed_token_exchange_raises() -> None:
    with pytest.raises(GitHubError, match="401: Bad credentials"):
        _app(Transport((401, {"message": "Bad credentials"}))).token()


def _runs(*responses: tuple[int, Any]) -> tuple[GitHubRuns, Transport]:
    transport = Transport(_token_response(), *responses)
    return GitHubRuns(_app(transport), "owner/repo", transport), transport


def test_find_matches_the_operation_id_as_a_whole_word() -> None:
    page = {
        "workflow_runs": [
            {"id": 1, "display_title": "plan demo-0001 op-12", "html_url": "u1"},
            {"id": 2, "display_title": "plan demo-0001 op-1", "html_url": "u2"},
        ]
    }
    runs, transport = _runs((200, page))
    assert runs.find("plan.yml", "op-1", NOW) == Run("2", "u2")
    _, url, headers, _ = transport.calls[1]
    parsed = urlparse(url)
    assert parsed.path == "/repos/owner/repo/actions/workflows/plan.yml/runs"
    assert parse_qs(parsed.query) == {
        "event": ["workflow_dispatch"],
        "created": [">=2026-11-20T12:00:00Z"],
        "per_page": ["100"],
    }
    assert headers["Authorization"] == "Bearer ghs_test"


def test_find_returns_nothing_when_no_run_names_the_operation() -> None:
    runs, _ = _runs((200, {"workflow_runs": []}))
    assert runs.find("plan.yml", "op-1", NOW) is None


def test_dispatch_sends_ref_and_inputs_and_returns_the_run() -> None:
    runs, transport = _runs((200, {"workflow_run_id": 99, "html_url": "u99", "run_url": "r"}))
    assert runs.dispatch("plan.yml", "main", {"operation_id": "op-1"}) == Run("99", "u99")
    method, url, headers, body = transport.calls[1]
    assert (method, url) == (
        "POST",
        "https://api.github.com/repos/owner/repo/actions/workflows/plan.yml/dispatches",
    )
    assert body == {"ref": "main", "inputs": {"operation_id": "op-1"}}
    assert headers["Content-Type"] == "application/json"


@pytest.mark.parametrize(
    ("status", "permanent"), [(422, True), (404, True), (502, False), (403, False)]
)
def test_only_unfixable_rejections_are_permanent(status: int, permanent: bool) -> None:
    runs, _ = _runs((status, {"message": "nope"}))
    with pytest.raises(GitHubError) as raised:
        runs.dispatch("plan.yml", "main", {})
    assert raised.value.permanent is permanent


def test_status_reads_completion_conclusion_and_time() -> None:
    runs, transport = _runs(
        (
            200,
            {"status": "completed", "conclusion": "success", "updated_at": "2026-11-20T12:05:00Z"},
        ),
        (200, {"status": "in_progress", "conclusion": None, "updated_at": "2026-11-20T12:06:00Z"}),
    )
    assert runs.status("99") == RunStatus(True, "success", NOW + timedelta(minutes=5))
    assert runs.status("99") == RunStatus(False, None, NOW + timedelta(minutes=6))
    assert transport.calls[1][1] == "https://api.github.com/repos/owner/repo/actions/runs/99"
