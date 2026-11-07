"""HTTP API entry point."""

from typing import Any, Literal

from envplat_contracts.models import Contract


class Health(Contract):
    status: Literal["ok"]


def _response(status: int, body: str) -> dict[str, Any]:
    return {"statusCode": status, "headers": {"content-type": "application/json"}, "body": body}


def handle(event: dict[str, Any], _context: object) -> dict[str, Any]:
    """Route one API Gateway HTTP API request."""
    http = event["requestContext"]["http"]
    if (http["method"], http["path"]) == ("GET", "/health"):
        return _response(200, Health(status="ok").model_dump_json())
    return _response(404, '{"error":"not found"}')
