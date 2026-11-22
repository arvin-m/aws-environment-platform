"""GitHub App authentication and workflow runs for one repository."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

import jwt

API_URL = "https://api.github.com"
API_VERSION = "2026-03-10"
JWT_LIFETIME = timedelta(minutes=9)
# GitHub rejects a JWT issued in the future, so allow for clock drift.
JWT_BACKDATE = timedelta(seconds=60)
TOKEN_REFRESH_MARGIN = timedelta(minutes=5)
# Rejections that retrying the same request cannot fix.
PERMANENT_STATUSES = frozenset({400, 404, 410, 422})


class GitHubError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"GitHub returned {status}: {message}")
        self.status = status

    @property
    def permanent(self) -> bool:
        return self.status in PERMANENT_STATUSES


@dataclass(frozen=True)
class Run:
    run_id: str
    url: str


@dataclass(frozen=True)
class RunStatus:
    completed: bool
    conclusion: str | None
    updated_at: datetime


class Transport(Protocol):
    def __call__(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> tuple[int, bytes]: ...


def urllib_transport(
    method: str, url: str, headers: dict[str, str], body: bytes | None
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


class WorkflowRuns(Protocol):
    def find(self, workflow: str, operation_id: str, since: datetime) -> Run | None: ...

    def dispatch(self, workflow: str, ref: str, inputs: dict[str, str]) -> Run | None: ...


class RunLookup(Protocol):
    def find(self, workflow: str, operation_id: str, since: datetime) -> Run | None: ...

    def status(self, run_id: str) -> RunStatus: ...


class GitHubApp:
    """Installation tokens for one installation, refreshed before they expire."""

    def __init__(
        self,
        client_id: str,
        installation_id: str,
        private_key: Callable[[], str],
        clock: Callable[[], datetime],
        transport: Transport = urllib_transport,
    ) -> None:
        self._client_id = client_id
        self._installation_id = installation_id
        self._private_key = private_key
        self._clock = clock
        self._transport = transport
        self._token: tuple[str, datetime] | None = None

    def app_jwt(self) -> str:
        now = self._clock()
        claims = {
            "iat": int((now - JWT_BACKDATE).timestamp()),
            "exp": int((now + JWT_LIFETIME).timestamp()),
            "iss": self._client_id,
        }
        return jwt.encode(claims, self._private_key(), algorithm="RS256")

    def token(self) -> str:
        if self._token and self._token[1] - self._clock() > TOKEN_REFRESH_MARGIN:
            return self._token[0]
        status, body = self._transport(
            "POST",
            f"{API_URL}/app/installations/{self._installation_id}/access_tokens",
            _headers(self.app_jwt()),
            None,
        )
        data = _parse(status, body, expected=201)
        token = str(data["token"])
        self._token = (token, datetime.fromisoformat(data["expires_at"]))
        return token


class GitHubRuns:
    """Workflow runs in one repository, found by the operation ID in the run name."""

    def __init__(self, app: GitHubApp, repository: str, transport: Transport = urllib_transport):
        self._app = app
        self._repository = repository
        self._transport = transport

    def _call(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> tuple[int, bytes]:
        body = json.dumps(payload).encode() if payload is not None else None
        headers = _headers(self._app.token())
        if body is not None:
            headers["Content-Type"] = "application/json"
        return self._transport(method, f"{API_URL}/repos/{self._repository}{path}", headers, body)

    def find(self, workflow: str, operation_id: str, since: datetime) -> Run | None:
        query = urllib.parse.urlencode(
            {
                "event": "workflow_dispatch",
                "created": f">={since.strftime('%Y-%m-%dT%H:%M:%SZ')}",
                "per_page": "100",
            }
        )
        status, body = self._call("GET", f"/actions/workflows/{workflow}/runs?{query}")
        for run in _parse(status, body, expected=200)["workflow_runs"]:
            # Workflows name each run "<kind> <environment> <operation>".
            if operation_id in run.get("display_title", "").split():
                return Run(str(run["id"]), run["html_url"])
        return None

    def dispatch(self, workflow: str, ref: str, inputs: dict[str, str]) -> Run | None:
        status, body = self._call(
            "POST", f"/actions/workflows/{workflow}/dispatches", {"ref": ref, "inputs": inputs}
        )
        data = _parse(status, body, expected=200)
        if "workflow_run_id" not in data:
            return None
        return Run(str(data["workflow_run_id"]), data.get("html_url", ""))

    def status(self, run_id: str) -> RunStatus:
        status, body = self._call("GET", f"/actions/runs/{run_id}")
        run = _parse(status, body, expected=200)
        return RunStatus(
            completed=run["status"] == "completed",
            conclusion=run.get("conclusion"),
            updated_at=datetime.fromisoformat(run["updated_at"]),
        )


def _headers(token: str) -> dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "envplat-worker",
        "X-GitHub-Api-Version": API_VERSION,
    }


def _parse(status: int, body: bytes, *, expected: int) -> dict[str, Any]:
    if status != expected:
        try:
            message = json.loads(body).get("message", "")
        except ValueError, AttributeError:
            message = body[:200].decode(errors="replace")
        raise GitHubError(status, message)
    return json.loads(body) if body else {}
