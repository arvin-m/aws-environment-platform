"""Tables show API text as written, never as console markup."""

from typing import Any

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


def _drift_env(**fields: Any) -> dict[str, Any]:
    return {"drift": None, "drift_check": None, "drift_requested_at": None} | fields


CHECK = {"check_id": "drift-2", "started_at": "2026-11-21T12:00:00+00:00"}
DRIFTED = {
    "check_id": "drift-1",
    "status": "succeeded",
    "drifted": True,
    "resources": [
        {"address": "aws_dynamodb_table.orders", "actions": ["update"]},
        {"address": "aws_s3_bucket.assets", "actions": ["delete"]},
    ],
    "run_id": "9",
    "finished_at": "2026-11-20T12:05:00+00:00",
    "error": None,
}


def test_drift_line_describes_each_report() -> None:
    clean = DRIFTED | {"drifted": False, "resources": []}
    failed = DRIFTED | {"status": "failed", "drifted": False, "error": "run 9 failed"}
    assert render.drift_line(_drift_env()) == "-"
    assert render.drift_line(_drift_env(drift=clean)) == "none (checked 2026-11-20 12:05:00)"
    assert render.drift_line(_drift_env(drift=DRIFTED)) == (
        "2 resources changed outside the platform (checked 2026-11-20 12:05:00)"
    )
    assert render.drift_line(_drift_env(drift=failed)) == (
        "check failed at 2026-11-20 12:05:00: run 9 failed"
    )


def test_drift_line_shows_a_running_check_beside_the_last_report() -> None:
    finished = CHECK | {"check_id": "drift-1"}
    assert render.drift_line(_drift_env(drift=DRIFTED, drift_check=finished)).startswith("2 ")
    assert render.drift_line(_drift_env(drift=DRIFTED, drift_check=CHECK)).endswith(
        "; checking since 2026-11-21 12:00:00"
    )
    requested = _drift_env(drift_requested_at="2026-11-21T13:00:00+00:00")
    assert render.drift_line(requested) == "check requested at 2026-11-21 13:00:00"


def test_drifted_resources_get_one_row_each_and_are_shown_literally() -> None:
    address = 'aws_s3_bucket.b["[bold]x[/bold]"]'
    report = DRIFTED | {"resources": [{"address": address, "actions": ["update"]}]}
    assert render.drift_rows(report) == [(f"Drifted {address}", "update")]
    assert render.drift_rows(None) == []
    env = {
        "environment_id": "demo-0001",
        "state": "READY",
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
        "destroy_attempts": 0,
        "outputs": {},
        "created_at": "2026-11-20T12:00:00+00:00",
        "updated_at": "2026-11-20T13:00:00+00:00",
    } | _drift_env(drift=report)
    assert f"Drifted {address}" in _text(render.environment(env, detail=True))
