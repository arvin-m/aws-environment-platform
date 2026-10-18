"""Lambda entry point for API Gateway HTTP API (payload format 2.0)."""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from functools import cache
from typing import Any

import boto3

from orders_api.store import OrderExistsError, OrderStore

MAX_QUANTITY = 1000
MAX_ITEM_LENGTH = 100


def _response(status: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(body),
    }


def _parse_order(raw: str | None) -> dict[str, Any] | str:
    """Return a validated order payload, or an error message."""
    try:
        data = json.loads(raw or "")
    except json.JSONDecodeError:
        return "body must be JSON"
    if not isinstance(data, dict):
        return "body must be a JSON object"
    item, quantity = data.get("item"), data.get("quantity")
    if not isinstance(item, str) or not 0 < len(item.strip()) <= MAX_ITEM_LENGTH:
        return f"item must be a non-empty string of at most {MAX_ITEM_LENGTH} characters"
    # bool is a subclass of int, so it is excluded explicitly.
    if isinstance(quantity, bool) or not isinstance(quantity, int):
        return "quantity must be an integer"
    if not 0 < quantity <= MAX_QUANTITY:
        return f"quantity must be between 1 and {MAX_QUANTITY}"
    return {"item": item.strip(), "quantity": quantity}


def route(event: dict[str, Any], store: OrderStore) -> dict[str, Any]:
    route_key = event.get("routeKey")
    if route_key == "GET /health":
        return _response(200, {"status": "ok"})
    if route_key == "POST /orders":
        parsed = _parse_order(event.get("body"))
        if isinstance(parsed, str):
            return _response(400, {"error": parsed})
        order = {
            "order_id": str(uuid.uuid4()),
            "created_at": datetime.now(UTC).isoformat(),
            **parsed,
        }
        try:
            store.create(order)
        except OrderExistsError:
            return _response(409, {"error": "order already exists"})
        return _response(201, order)
    if route_key == "GET /orders/{order_id}":
        order_id = (event.get("pathParameters") or {}).get("order_id", "")
        found = store.get(order_id)
        if found is None:
            return _response(404, {"error": "order not found"})
        return _response(200, found)
    return _response(404, {"error": "route not found"})


@cache
def _store() -> OrderStore:
    return OrderStore(boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"]))


def handle(event: dict[str, Any], context: object) -> dict[str, Any]:
    return route(event, _store())
