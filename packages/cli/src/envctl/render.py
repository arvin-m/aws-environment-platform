"""Tables for environments, plans, and audit trails."""

from __future__ import annotations

from typing import Any

from rich.markup import escape
from rich.table import Table

STATE_STYLES = {
    "READY": "green",
    "AWAITING_APPROVAL": "yellow",
    "FAILED": "red",
    "DESTROYED": "dim",
}


def _state(state: str) -> str:
    style = STATE_STYLES.get(state)
    return f"[{style}]{escape(state)}[/{style}]" if style else escape(state)


def _time(value: str | None) -> str:
    return value.replace("T", " ")[:19] if value else "-"


def _changes(changes: dict[str, int]) -> str:
    return ", ".join(f"{count} {action}" for action, count in sorted(changes.items())) or "none"


def operation_line(operation: dict[str, Any] | None) -> str:
    if not operation:
        return "-"
    line = f"{operation['kind']} {operation['status']} ({operation['operation_id']})"
    if operation.get("run_id"):
        line += f", run {operation['run_id']}"
    if operation.get("error"):
        line += f": {operation['error']}"
    return line


def output_rows(outputs: dict[str, Any]) -> list[tuple[str, str]]:
    """One row per output; a mapping such as the inventory gets one row per entry."""
    rows = []
    for key, value in sorted(outputs.items()):
        if isinstance(value, dict):
            rows += [(f"Output {key}.{name}", str(item)) for name, item in sorted(value.items())]
        else:
            rows.append((f"Output {key}", str(value)))
    return rows


def plan_rows(plan: dict[str, Any] | None) -> list[tuple[str, str]]:
    if not plan:
        return [("Plan", "-")]
    return [
        ("Plan hash", plan["bundle_sha256"]),
        ("Plan changes", _changes(plan["changes"])),
        ("Planned from", f"{plan['source_sha'][:12]}, template {plan['template_version']}"),
        ("Planned for", f"request revision {plan['request_revision']}"),
        ("Planned at", _time(plan["recorded_at"])),
    ]


def environment(env: dict[str, Any], *, detail: bool = False) -> Table:
    request = env["request"]
    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_column(style="bold")
    table.add_column()
    rows = [
        ("Environment", env["environment_id"]),
        ("State", _state(env["state"])),
        ("Template", f"{request['template']} {request['template_version']}, {request['size']}"),
        ("Expires", _time(request["expires_at"])),
        ("Revision", str(env["request_revision"])),
        ("Operation", operation_line(env.get("operation"))),
        *plan_rows(env.get("plan")),
    ]
    if detail:
        approval = env.get("approval")
        rows += [
            ("Request ID", request["request_id"]),
            ("Owner", request["owner"]),
            (
                "Approved",
                f"by {approval['approver']} at {_time(approval['approved_at'])}"
                if approval
                else "-",
            ),
            ("Resources may exist", "yes" if env["resources_may_exist"] else "no"),
            ("Destroy attempts", str(env.get("destroy_attempts", 0))),
            ("Created", _time(env["created_at"])),
            ("Updated", _time(env["updated_at"])),
        ]
        rows += output_rows(env["outputs"])
    for name, value in rows:
        table.add_row(name, value if name == "State" else escape(value))
    return table


def environments(items: list[dict[str, Any]]) -> Table:
    table = Table("Environment", "State", "Size", "Expires", "Operation", "Updated")
    for env in sorted(items, key=lambda e: e["updated_at"], reverse=True):
        table.add_row(
            escape(env["environment_id"]),
            _state(env["state"]),
            escape(env["request"]["size"]),
            _time(env["request"]["expires_at"]),
            escape(operation_line(env.get("operation"))),
            _time(env["updated_at"]),
        )
    return table


def audit(events: list[dict[str, Any]]) -> Table:
    table = Table("At", "Action", "Outcome", "Actor", "Detail")
    for event in sorted(events, key=lambda e: e["at"]):
        style = "red" if event["outcome"] in ("refused", "failed") else ""
        outcome = escape(event["outcome"])
        table.add_row(
            _time(event["at"]),
            escape(event["action"]),
            f"[{style}]{outcome}[/{style}]" if style else outcome,
            escape(event["actor"]),
            escape(event["detail"]),
        )
    return table
