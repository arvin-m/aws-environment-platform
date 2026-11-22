"""Tables show API text as written, never as console markup."""

from rich.console import Console

from envctl import render


def _text(table: object) -> str:
    console = Console(record=True, width=200)
    console.print(table)
    return console.export_text()


def test_audit_detail_is_shown_literally() -> None:
    event = {
        "at": "2026-11-20T12:00:00+00:00",
        "action": "plan-result",
        "outcome": "refused",
        "actor": "pipeline",
        "detail": "[bold]op-1[/bold] does not match",
    }
    assert "[bold]op-1[/bold] does not match" in _text(render.audit([event]))


def test_operation_error_is_shown_literally() -> None:
    operation = {
        "operation_id": "op-1",
        "kind": "plan",
        "status": "failed",
        "run_id": None,
        "error": "GitHub returned 422: [inputs] invalid",
    }
    assert (
        render.operation_line(operation)
        == "plan failed (op-1): GitHub returned 422: [inputs] invalid"
    )
    env = {
        "environment_id": "demo-0001",
        "state": "FAILED",
        "request": {
            "template": "orders-api",
            "template_version": "1.1.0",
            "size": "small",
            "expires_at": "2026-11-20T16:00:00+00:00",
        },
        "request_revision": 1,
        "operation": operation,
        "plan": None,
    }
    assert "[inputs] invalid" in _text(render.environment(env))


def test_nested_outputs_get_one_row_per_entry() -> None:
    outputs = {
        "endpoint": "https://api.example.test/",
        "inventory": {"table_arn": "arn:aws:dynamodb:x", "api_id": "abc123"},
    }
    assert render.output_rows(outputs) == [
        ("Output endpoint", "https://api.example.test/"),
        ("Output inventory.api_id", "abc123"),
        ("Output inventory.table_arn", "arn:aws:dynamodb:x"),
    ]


def test_detail_shows_destroy_attempts() -> None:
    env = {
        "environment_id": "demo-0001",
        "state": "FAILED",
        "request": {
            "request_id": "req-0001",
            "owner": "sub-alice",
            "template": "orders-api",
            "template_version": "1.1.0",
            "size": "small",
            "expires_at": "2026-11-20T16:00:00+00:00",
        },
        "request_revision": 1,
        "operation": None,
        "plan": None,
        "approval": None,
        "resources_may_exist": True,
        "destroy_attempts": 3,
        "outputs": {},
        "created_at": "2026-11-20T12:00:00+00:00",
        "updated_at": "2026-11-20T13:00:00+00:00",
    }
    lines = _text(render.environment(env, detail=True)).splitlines()
    [row] = [line for line in lines if "Destroy attempts" in line]
    assert row.split() == ["Destroy", "attempts", "3"]
