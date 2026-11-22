"""Sign-in with the authorization code flow and PKCE, and a cached access token kept fresh."""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import shutil
import subprocess
import time
import urllib.parse
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2

from envctl.config import Settings

CALLBACK_PORT = 8765
# Must match the callback URL registered on the Cognito app client.
REDIRECT_URI = f"http://localhost:{CALLBACK_PORT}/callback"
SCOPES = "openid envplat/api"
REFRESH_MARGIN = timedelta(seconds=60)
LOGIN_TIMEOUT_SECONDS = 300


class AuthError(Exception):
    pass


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str
    expires_at: datetime


class TokenCache:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> Tokens | None:
        if not self.path.exists():
            return None
        data = json.loads(self.path.read_text())
        return Tokens(
            data["access_token"],
            data["refresh_token"],
            datetime.fromisoformat(data["expires_at"]),
        )

    def save(self, tokens: Tokens) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {
                "access_token": tokens.access_token,
                "refresh_token": tokens.refresh_token,
                "expires_at": tokens.expires_at.isoformat(),
            }
        )
        # Created owner-only, so the token is never readable by other users, even briefly.
        descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            handle.write(payload)
        self.path.chmod(0o600)

    def clear(self) -> bool:
        if self.path.exists():
            self.path.unlink()
            return True
        return False


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def authorize_url(settings: Settings, state: str, challenge: str) -> str:
    query = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": settings.client_id,
            "redirect_uri": REDIRECT_URI,
            "scope": SCOPES,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{settings.login_url}/oauth2/authorize?{query}"


def wait_for_code(
    state: str, port: int = CALLBACK_PORT, timeout: float = LOGIN_TIMEOUT_SECONDS
) -> str:
    """Serve the callback until the browser returns a code for this login attempt."""
    outcome: dict[str, str] = {}

    class Callback(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            url = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(url.query)
            if url.path == "/callback" and query.get("state") == [state]:
                if "code" in query:
                    outcome["code"] = query["code"][0]
                else:
                    outcome["error"] = query.get("error", ["sign-in failed"])[0]
            done = bool(outcome)
            self.send_response(200 if done else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            if done:
                self.wfile.write(b"Signed in. You can close this tab and return to the terminal.")

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", port), Callback)
    deadline = time.monotonic() + timeout
    try:
        while not outcome:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AuthError("timed out waiting for the browser sign-in")
            server.timeout = remaining
            server.handle_request()
    finally:
        server.server_close()
    if "error" in outcome:
        raise AuthError(f"sign-in was not completed: {outcome['error']}")
    return outcome["code"]


def _running_in_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


def open_browser(url: str) -> bool:
    """Open the URL in a browser; under WSL that is the Windows default browser."""
    if _running_in_wsl() and (powershell := shutil.which("powershell.exe")):
        # explorer.exe drops query strings; Start-Process hands the whole URL to the browser.
        quoted = url.replace("'", "''")
        command = [
            powershell,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f"Start-Process '{quoted}'",
        ]
        return subprocess.run(command, check=False, capture_output=True).returncode == 0
    try:
        return webbrowser.open(url)
    except webbrowser.Error:
        return False


def _token_request(http: httpx2.Client, settings: Settings, form: dict[str, str]) -> dict[str, Any]:
    response = http.post(
        f"{settings.login_url}/oauth2/token",
        data={"client_id": settings.client_id, **form},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    if response.status_code != 200:
        error = response.json().get("error", "unknown error") if response.content else ""
        raise AuthError(f"token request failed ({response.status_code}): {error}")
    data: dict[str, Any] = response.json()
    return data


def exchange_code(
    http: httpx2.Client, settings: Settings, code: str, verifier: str, now: datetime
) -> Tokens:
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT_URI,
        "code_verifier": verifier,
    }
    try:
        data = _token_request(http, settings, form)
    except AuthError as error:
        if "invalid_grant" not in str(error):
            raise
        raise AuthError(
            f"{error}. The browser may have reused a sign-in for another user;"
            " sign out of the login page or use a new private window, then retry."
        ) from error
    return Tokens(
        data["access_token"], data["refresh_token"], now + timedelta(seconds=data["expires_in"])
    )


def refresh(http: httpx2.Client, settings: Settings, tokens: Tokens, now: datetime) -> Tokens:
    data = _token_request(
        http, settings, {"grant_type": "refresh_token", "refresh_token": tokens.refresh_token}
    )
    # Cognito does not rotate the refresh token, so the cached one is kept.
    return Tokens(
        data["access_token"],
        data.get("refresh_token", tokens.refresh_token),
        now + timedelta(seconds=data["expires_in"]),
    )


def claims(access_token: str) -> dict[str, Any]:
    """Read the token's claims for display; the API, not the CLI, verifies the signature."""
    payload = access_token.split(".")[1]
    data: dict[str, Any] = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return data


class Session:
    """Hands out a valid access token, refreshing it when it is about to expire."""

    def __init__(
        self,
        cache: TokenCache,
        settings: Settings,
        http: httpx2.Client,
        clock: Callable[[], datetime],
    ) -> None:
        self._cache = cache
        self._settings = settings
        self._http = http
        self._clock = clock

    def access_token(self) -> str:
        tokens = self._cache.load()
        if tokens is None:
            raise AuthError("not signed in: run `envctl login`")
        now = self._clock()
        if tokens.expires_at - now <= REFRESH_MARGIN:
            try:
                tokens = refresh(self._http, self._settings, tokens, now)
            except AuthError as error:
                raise AuthError(f"session expired: run `envctl login` ({error})") from error
            self._cache.save(tokens)
        return tokens.access_token
