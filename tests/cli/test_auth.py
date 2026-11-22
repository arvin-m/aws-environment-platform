"""Sign-in: PKCE, the localhost callback, token exchange and refresh, and the token cache."""

import base64
import hashlib
import socket
import stat
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from typer.testing import CliRunner

from envctl import auth, main
from envctl.client import Api, ApiError
from envctl.config import Settings

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
SETTINGS = Settings("http://api.test", "https://login.test", "cli-client")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _browser(port: int, *queries: dict[str, str], path: str = "/callback") -> list[int]:
    statuses = []
    for query in queries:
        url = f"http://127.0.0.1:{port}{path}?{urllib.parse.urlencode(query)}"
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                statuses.append(response.status)
        except urllib.error.HTTPError as error:
            statuses.append(error.code)
    return statuses


def _serve(state: str, port: int, timeout: float = 5) -> tuple[threading.Thread, dict[str, Any]]:
    outcome: dict[str, Any] = {}

    def target() -> None:
        try:
            outcome["code"] = auth.wait_for_code(state, port, timeout)
        except auth.AuthError as error:
            outcome["error"] = str(error)

    thread = threading.Thread(target=target)
    thread.start()
    return thread, outcome


def _wait_until_listening(port: int) -> None:
    for _ in range(100):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return
        threading.Event().wait(0.02)
    raise AssertionError("callback server did not start")


def test_pkce_challenge_is_the_hashed_verifier() -> None:
    verifier, challenge = auth.pkce_pair()
    digest = hashlib.sha256(verifier.encode()).digest()
    assert challenge == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    assert len(verifier) >= 43


def test_authorize_url_asks_for_a_code_with_pkce() -> None:
    url = urllib.parse.urlparse(auth.authorize_url(SETTINGS, "st", "ch"))
    query = urllib.parse.parse_qs(url.query)
    assert f"{url.scheme}://{url.netloc}{url.path}" == "https://login.test/oauth2/authorize"
    assert query == {
        "response_type": ["code"],
        "client_id": ["cli-client"],
        "redirect_uri": ["http://localhost:8765/callback"],
        "scope": ["openid envplat/api"],
        "state": ["st"],
        "code_challenge": ["ch"],
        "code_challenge_method": ["S256"],
    }


def test_callback_ignores_other_requests_and_returns_the_matching_code() -> None:
    port = _free_port()
    thread, outcome = _serve("right", port)
    _wait_until_listening(port)
    statuses = _browser(port, {}, path="/favicon.ico")
    statuses += _browser(
        port, {"state": "wrong", "code": "stolen"}, {"state": "right", "code": "good"}
    )
    thread.join(5)
    assert outcome == {"code": "good"}
    assert statuses == [404, 404, 200]


def test_callback_reports_a_refused_sign_in() -> None:
    port = _free_port()
    thread, outcome = _serve("right", port)
    _wait_until_listening(port)
    _browser(port, {"state": "right", "error": "access_denied"})
    thread.join(5)
    assert outcome == {"error": "sign-in was not completed: access_denied"}


def test_callback_gives_up_after_the_timeout() -> None:
    thread, outcome = _serve("right", _free_port(), timeout=0.2)
    thread.join(5)
    assert outcome == {"error": "timed out waiting for the browser sign-in"}


def _token_endpoint(
    responses: list[dict[str, Any]], seen: list[dict[str, list[str]]]
) -> httpx2.Client:
    def handle(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == "https://login.test/oauth2/token"
        seen.append(urllib.parse.parse_qs(request.content.decode()))
        body = responses.pop(0)
        return httpx2.Response(body.pop("status", 200), json=body)

    return httpx2.Client(transport=httpx2.MockTransport(handle))


def test_code_exchange_sends_the_verifier_and_records_expiry() -> None:
    seen: list[dict[str, list[str]]] = []
    http = _token_endpoint([{"access_token": "a", "refresh_token": "r", "expires_in": 3600}], seen)
    tokens = auth.exchange_code(http, SETTINGS, "code-1", "verifier-1", NOW)
    assert tokens == auth.Tokens("a", "r", NOW + timedelta(hours=1))
    assert seen == [
        {
            "client_id": ["cli-client"],
            "grant_type": ["authorization_code"],
            "code": ["code-1"],
            "redirect_uri": ["http://localhost:8765/callback"],
            "code_verifier": ["verifier-1"],
        }
    ]


def test_rejected_code_explains_a_reused_browser_session() -> None:
    http = _token_endpoint([{"status": 400, "error": "invalid_grant"}], [])
    with pytest.raises(auth.AuthError, match=r"invalid_grant.*new private window"):
        auth.exchange_code(http, SETTINGS, "code", "verifier", NOW)


def test_other_exchange_failures_are_reported_as_they_are() -> None:
    http = _token_endpoint([{"status": 400, "error": "invalid_client"}], [])
    with pytest.raises(auth.AuthError) as raised:
        auth.exchange_code(http, SETTINGS, "code", "verifier", NOW)
    assert str(raised.value) == "token request failed (400): invalid_client"


def test_token_file_is_created_owner_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Without the follow-up chmod, the mode comes from creation alone.
    monkeypatch.setattr(Path, "chmod", lambda self, mode: None)
    cache = auth.TokenCache(tmp_path / "tokens.json")
    cache.save(auth.Tokens("a", "r", NOW))
    assert stat.S_IMODE(cache.path.stat().st_mode) == 0o600


def test_existing_token_file_is_tightened(tmp_path: Path) -> None:
    path = tmp_path / "tokens.json"
    path.write_text("{}")
    path.chmod(0o644)
    auth.TokenCache(path).save(auth.Tokens("a", "r", NOW))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_token_cache_is_owner_only(tmp_path: Path) -> None:
    cache = auth.TokenCache(tmp_path / "envctl" / "tokens.json")
    tokens = auth.Tokens("a", "r", NOW)
    cache.save(tokens)
    assert cache.load() == tokens
    assert stat.S_IMODE(cache.path.stat().st_mode) == 0o600
    assert cache.clear() and cache.load() is None


def test_session_refreshes_a_token_about_to_expire(tmp_path: Path) -> None:
    cache = auth.TokenCache(tmp_path / "tokens.json")
    cache.save(auth.Tokens("old", "r", NOW + timedelta(seconds=30)))
    seen: list[dict[str, list[str]]] = []
    http = _token_endpoint([{"access_token": "new", "expires_in": 3600}], seen)
    session = auth.Session(cache, SETTINGS, http, lambda: NOW)
    assert session.access_token() == "new"
    assert seen[0]["grant_type"] == ["refresh_token"] and seen[0]["refresh_token"] == ["r"]
    assert cache.load() == auth.Tokens("new", "r", NOW + timedelta(hours=1))
    assert session.access_token() == "new"
    assert len(seen) == 1


def test_expired_session_asks_for_login(tmp_path: Path) -> None:
    cache = auth.TokenCache(tmp_path / "tokens.json")
    cache.save(auth.Tokens("old", "r", NOW))
    http = _token_endpoint([{"status": 400, "error": "invalid_grant"}], [])
    with pytest.raises(auth.AuthError, match="session expired: run `envctl login`"):
        auth.Session(cache, SETTINGS, http, lambda: NOW).access_token()


def test_wsl_opens_the_whole_url_in_the_windows_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(auth, "_running_in_wsl", lambda: True)
    monkeypatch.setattr("shutil.which", lambda name: f"/mnt/c/Windows/{name}")
    monkeypatch.setattr("subprocess.run", run)
    assert auth.open_browser("https://login.test/x?a=1&b=2&c='q'")
    command = calls[0]
    assert command[0] == "/mnt/c/Windows/powershell.exe"
    # A single quote is doubled inside a PowerShell single-quoted string.
    assert command[-1] == "Start-Process 'https://login.test/x?a=1&b=2&c=''q'''"


def test_login_caches_tokens_and_names_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_token: Callable[[str], str]
) -> None:
    monkeypatch.setenv("ENVCTL_CONFIG_DIR", str(tmp_path))
    for name, value in {"API_URL": "http://api.test", "LOGIN_URL": "https://login.test"}.items():
        monkeypatch.setenv(f"ENVCTL_{name}", value)
    monkeypatch.setenv("ENVCTL_CLIENT_ID", "cli-client")
    opened: list[str] = []

    def open_browser(url: str) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr(auth, "open_browser", open_browser)

    def browser_returns(state: str) -> str:
        assert f"state={state}" in opened[0]
        return "code-1"

    monkeypatch.setattr(auth, "wait_for_code", browser_returns)
    access = make_token("dana")
    responses = [{"access_token": access, "refresh_token": "r", "expires_in": 3600}]
    monkeypatch.setattr(main, "http_client", lambda base_url="": _token_endpoint(responses, []))
    result = CliRunner().invoke(main.app, ["login"])
    assert result.exit_code == 0, result.output
    assert "Signed in as dana (requester, approver)" in result.stdout
    assert opened[0] in result.stdout.splitlines()
    cached = auth.TokenCache(tmp_path / "tokens.json").load()
    assert cached is not None and cached.access_token == access


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (401, {"message": "Unauthorized"}, "not signed in or session expired: run `envctl login`"),
        (409, {"error": "cannot approve in PLANNING"}, "cannot approve in PLANNING"),
        (422, {"detail": [{"msg": "field required"}]}, "invalid request: field required"),
        (503, {"message": "Service Unavailable"}, "Service Unavailable"),
    ],
)
def test_api_errors_become_one_readable_message(
    status: int, body: dict[str, Any], message: str
) -> None:
    transport = httpx2.MockTransport(lambda request: httpx2.Response(status, json=body))
    api = Api(httpx2.Client(base_url="http://api.test", transport=transport), lambda: "t")
    with pytest.raises(ApiError) as raised:
        api.get("demo-0001")
    assert (raised.value.status, str(raised.value)) == (status, message)


def test_api_sends_the_bearer_token() -> None:
    seen: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.headers["authorization"])
        return httpx2.Response(200, json=[])

    api = Api(
        httpx2.Client(base_url="http://api.test", transport=httpx2.MockTransport(handle)),
        lambda: "tok",
    )
    assert api.list_environments("READY") == []
    assert seen == ["Bearer tok"]


def test_login_without_browser_only_prints_the_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_token: Callable[[str], str]
) -> None:
    monkeypatch.setenv("ENVCTL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ENVCTL_API_URL", "http://api.test")
    monkeypatch.setenv("ENVCTL_LOGIN_URL", "https://login.test")
    monkeypatch.setenv("ENVCTL_CLIENT_ID", "cli-client")

    def must_not_open(url: str) -> bool:
        raise AssertionError("browser opened")

    monkeypatch.setattr(auth, "open_browser", must_not_open)
    monkeypatch.setattr(auth, "wait_for_code", lambda state: "code-1")
    responses = [{"access_token": make_token("bob"), "refresh_token": "r", "expires_in": 3600}]
    monkeypatch.setattr(main, "http_client", lambda base_url="": _token_endpoint(responses, []))
    result = CliRunner().invoke(main.app, ["login", "--no-browser"])
    assert result.exit_code == 0, result.output
    assert "Open this URL in a browser on this machine:" in result.stdout
    assert "https://login.test/oauth2/authorize?" in result.stdout
