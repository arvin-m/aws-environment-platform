"""envctl: request, review, approve, and remove short-lived environments."""

from __future__ import annotations

import json
import secrets
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any

import httpx2
import typer
from rich.console import Console
from rich.markup import escape

from envctl import auth, config, render
from envctl.client import Api, ApiError
from envplat_contracts.policy import Policy
from envplat_contracts.states import EnvironmentState

POLL_SECONDS = 5
WAIT_TIMEOUT = timedelta(minutes=30)
_POLICY = Policy()
DEFAULT_TEMPLATE = next(iter(_POLICY.templates))
DEFAULT_TEMPLATE_VERSION = max(_POLICY.templates[DEFAULT_TEMPLATE])

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help="Request, review, approve, and remove short-lived environments.",
)
admin = typer.Typer(no_args_is_help=True, help="Platform settings (operators only).")
app.add_typer(admin, name="admin")

console = Console()
errors = Console(stderr=True)


class Size(StrEnum):
    SMALL = "small"
    MEDIUM = "medium"


class Switch(StrEnum):
    ON = "on"
    OFF = "off"


EnvironmentArg = Annotated[str, typer.Argument(help="Environment ID.")]
JsonOption = Annotated[bool, typer.Option("--json", help="Print the API response as JSON.")]
WaitOption = Annotated[
    bool, typer.Option("--wait", help="Wait until the started operation finishes.")
]
YesOption = Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation.")]


def now() -> datetime:
    return datetime.now(UTC)


def pause(seconds: float) -> None:
    time.sleep(seconds)


def http_client(base_url: str = "") -> httpx2.Client:
    return httpx2.Client(base_url=base_url, timeout=30)


def token_cache() -> auth.TokenCache:
    return auth.TokenCache(config.config_dir() / "tokens.json")


def build_api() -> Api:
    settings = config.load()
    session = auth.Session(token_cache(), settings, http_client(), now)
    return Api(http_client(settings.api_url), session.access_token)


@contextmanager
def _reported() -> Iterator[None]:
    """Turn expected failures into a message and exit code 1."""
    try:
        yield
    except ApiError as error:
        # The message already joins the policy reasons, so they are listed instead of repeated.
        message = "the request breaks platform policy:" if error.reasons else str(error)
        errors.print(f"[red]Error ({error.status}):[/red] {escape(message)}")
        for reason in error.reasons:
            errors.print(f"  - {escape(reason)}")
        raise typer.Exit(1) from error
    except (auth.AuthError, config.ConfigError, httpx2.TransportError) as error:
        errors.print(f"[red]Error:[/red] {escape(str(error))}")
        raise typer.Exit(1) from error


def _emit(data: Any, as_json: bool, show: Callable[[], None]) -> None:
    if as_json:
        typer.echo(json.dumps(data, indent=2))
    else:
        show()


def _show_environment(env: dict[str, Any], *, detail: bool = False) -> None:
    console.print(render.environment(env, detail=detail))


def _wait(api: Api, environment_id: str, quiet: bool) -> dict[str, Any]:
    deadline = now() + WAIT_TIMEOUT
    with (
        console.status("Waiting for the operation to finish...", spinner="dots")
        if not quiet
        else _no_status()
    ):
        while True:
            env = api.get(environment_id)
            operation = env.get("operation")
            if not operation or operation["status"] != "pending":
                return env
            if now() > deadline:
                raise ApiError(
                    408, f"still {env['state']} after {WAIT_TIMEOUT}; check `envctl status`"
                )
            pause(POLL_SECONDS)


@contextmanager
def _no_status() -> Iterator[None]:
    yield


def _finish(api: Api, env: dict[str, Any], wait: bool, as_json: bool) -> None:
    if wait:
        env = _wait(api, env["environment_id"], as_json)
    _emit(env, as_json, lambda: _show_environment(env))
    if wait and env["state"] == "FAILED":
        raise typer.Exit(1)


@app.command()
def configure(
    api_url: Annotated[str, typer.Option(help="Platform API base URL.")],
    login_url: Annotated[str, typer.Option(help="Cognito login base URL.")],
    client_id: Annotated[str, typer.Option(help="Cognito app client ID for the CLI.")],
) -> None:
    """Save where the platform is."""
    path = config.save(config.Settings(api_url.rstrip("/"), login_url.rstrip("/"), client_id))
    console.print(f"Saved {escape(str(path))}", soft_wrap=True)


@app.command()
def login(
    no_browser: Annotated[
        bool,
        typer.Option(
            "--no-browser",
            help="Only print the sign-in URL, for example to open it in a private window.",
        ),
    ] = False,
) -> None:
    """Sign in through the browser."""
    with _reported():
        settings = config.load()
        verifier, challenge = auth.pkce_pair()
        state = secrets.token_urlsafe(24)
        url = auth.authorize_url(settings, state, challenge)
        opened = not no_browser and auth.open_browser(url)
        if opened:
            console.print("Opened the sign-in page in your browser. If it did not appear, visit:\n")
        else:
            console.print("Open this URL in a browser on this machine:\n")
        # Unwrapped, so the URL can be copied from any terminal width.
        console.print(escape(url), soft_wrap=True)
        console.print()
        code = auth.wait_for_code(state)
        tokens = auth.exchange_code(http_client(), settings, code, verifier, now())
        token_cache().save(tokens)
        claims = auth.claims(tokens.access_token)
        groups = ", ".join(claims.get("cognito:groups", [])) or "no groups"
        console.print(
            f"Signed in as [bold]{escape(claims.get('username', '?'))}[/bold] ({escape(groups)})."
        )


@app.command()
def logout() -> None:
    """Forget the cached sign-in."""
    removed = token_cache().clear()
    console.print("Signed out." if removed else "Not signed in.")


@app.command()
def whoami(as_json: JsonOption = False) -> None:
    """Show the signed-in user and groups."""
    with _reported():
        tokens = token_cache().load()
        if tokens is None:
            raise auth.AuthError("not signed in: run `envctl login`")
        claims = auth.claims(tokens.access_token)
        info = {
            "username": claims.get("username"),
            "subject": claims.get("sub"),
            "groups": claims.get("cognito:groups", []),
            "access_token_expires_at": tokens.expires_at.isoformat(),
        }
        groups = ", ".join(info["groups"]) or "no groups"
        _emit(
            info,
            as_json,
            lambda: console.print(
                f"{escape(str(info['username']))} ({escape(groups)}), "
                f"token valid until {tokens.expires_at:%Y-%m-%d %H:%M} UTC"
            ),
        )


@app.command()
def request(
    environment_id: EnvironmentArg,
    size: Annotated[Size, typer.Option(help="Environment size.")] = Size.SMALL,
    hours: Annotated[float, typer.Option(help="Hours until the environment expires.")] = 4,
    template: Annotated[str, typer.Option(help="Template name.")] = DEFAULT_TEMPLATE,
    template_version: Annotated[
        str, typer.Option(help="Template version.")
    ] = DEFAULT_TEMPLATE_VERSION,
    request_id: Annotated[
        str | None,
        typer.Option(help="Reuse a request ID so a retried request is not created twice."),
    ] = None,
    wait: WaitOption = False,
    as_json: JsonOption = False,
) -> None:
    """Request an environment; its plan starts immediately."""
    request_id = request_id or f"req-{uuid.uuid4().hex[:16]}"
    with _reported():
        api = build_api()
        env = api.create(
            environment_id,
            request_id,
            template,
            template_version,
            size.value,
            now() + timedelta(hours=hours),
        )
        if not as_json:
            console.print(f"Request ID: {request_id}")
        _finish(api, env, wait, as_json)


@app.command()
def plan(
    environment_id: EnvironmentArg,
    size: Annotated[Size | None, typer.Option(help="Change the size.")] = None,
    hours: Annotated[float | None, typer.Option(help="New hours until expiry.")] = None,
    wait: WaitOption = False,
    as_json: JsonOption = False,
) -> None:
    """Plan again, optionally revising the size or expiry."""
    revision: dict[str, str] = {}
    if size is not None:
        revision["size"] = size.value
    if hours is not None:
        revision["expires_at"] = (now() + timedelta(hours=hours)).isoformat()
    with _reported():
        api = build_api()
        _finish(api, api.plan(environment_id, revision), wait, as_json)


@app.command()
def approve(
    environment_id: EnvironmentArg,
    yes: YesOption = False,
    wait: WaitOption = False,
    as_json: JsonOption = False,
) -> None:
    """Approve the plan shown, binding the approval to its hash and request revision."""
    if as_json and not yes:
        raise typer.BadParameter("--json needs --yes, since there is no prompt to answer")
    with _reported():
        api = build_api()
        env = api.get(environment_id)
        plan_record = env.get("plan")
        if env["state"] != "AWAITING_APPROVAL" or not plan_record:
            raise ApiError(409, f"nothing to approve: {environment_id} is {env['state']}")
        if not as_json:
            _show_environment(env)
        if not yes and not typer.confirm("Approve this plan?"):
            raise typer.Exit(1)
        approved = api.approve(
            environment_id, plan_record["bundle_sha256"], plan_record["request_revision"]
        )
        _finish(api, approved, wait, as_json)


@app.command()
def reject(environment_id: EnvironmentArg, as_json: JsonOption = False) -> None:
    """Reject a request, or withdraw your own, before anything is deployed."""
    with _reported():
        env = build_api().reject(environment_id)
        _emit(env, as_json, lambda: _show_environment(env))


@app.command()
def destroy(
    environment_id: EnvironmentArg,
    yes: YesOption = False,
    wait: WaitOption = False,
    as_json: JsonOption = False,
) -> None:
    """Remove an environment and everything it deployed."""
    if as_json and not yes:
        raise typer.BadParameter("--json needs --yes, since there is no prompt to answer")
    if not yes and not typer.confirm(f"Destroy {environment_id}?"):
        raise typer.Exit(1)
    with _reported():
        api = build_api()
        _finish(api, api.destroy(environment_id), wait, as_json)


@app.command("drift-check")
def drift_check(environment_id: EnvironmentArg, as_json: JsonOption = False) -> None:
    """Check a READY environment for changes made outside the platform."""
    with _reported():
        env = build_api().request_drift_check(environment_id)
        _emit(env, as_json, lambda: _show_environment(env))


@app.command()
def status(environment_id: EnvironmentArg, as_json: JsonOption = False) -> None:
    """Show an environment's state, current operation, and plan."""
    with _reported():
        env = build_api().get(environment_id)
        _emit(env, as_json, lambda: _show_environment(env))


@app.command()
def inspect(environment_id: EnvironmentArg, as_json: JsonOption = False) -> None:
    """Show everything about an environment, including its audit trail."""
    with _reported():
        api = build_api()
        env = api.get(environment_id)
        events = api.audit(environment_id)

        def show() -> None:
            _show_environment(env, detail=True)
            console.print()
            console.print(render.audit(events))

        _emit({"environment": env, "audit": events}, as_json, show)


@app.command("list")
def list_environments(
    state: Annotated[
        EnvironmentState | None,
        typer.Option(help="Only environments in this state.", case_sensitive=False),
    ] = None,
    as_json: JsonOption = False,
) -> None:
    """List the environments you can see."""
    with _reported():
        items = build_api().list_environments(state.value if state else None)
        _emit(items, as_json, lambda: console.print(render.environments(items)))


@admin.command()
def provisioning(switch: Annotated[Switch, typer.Argument(help="on or off.")]) -> None:
    """Allow or stop new plans and deployments; destroys always continue."""
    with _reported():
        build_api().set_provisioning(switch is Switch.ON)
        console.print(f"Provisioning {switch.value}.")
