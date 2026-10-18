"""Orders API routing, validation, and persistence against an in-memory DynamoDB."""

import json
from collections.abc import Iterator
from typing import Any

import boto3
import pytest
from moto import mock_aws

from orders_api.handler import route
from orders_api.store import OrderExistsError, OrderStore


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Iterator[OrderStore]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    for name in ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(name, raising=False)
    with mock_aws():
        table = boto3.resource("dynamodb").create_table(
            TableName="orders",
            KeySchema=[{"AttributeName": "order_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "order_id", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        yield OrderStore(table)


def _call(store: OrderStore, route_key: str, **event: Any) -> tuple[int, Any]:
    response = route({"routeKey": route_key, **event}, store)
    return response["statusCode"], json.loads(response["body"])


def test_health(store: OrderStore) -> None:
    assert _call(store, "GET /health") == (200, {"status": "ok"})


def test_create_then_read_round_trips(store: OrderStore) -> None:
    status, created = _call(
        store, "POST /orders", body=json.dumps({"item": " widget ", "quantity": 3})
    )
    assert status == 201
    assert created["item"] == "widget"
    status, fetched = _call(
        store, "GET /orders/{order_id}", pathParameters={"order_id": created["order_id"]}
    )
    assert (status, fetched) == (200, created)
    assert isinstance(fetched["quantity"], int)


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        (None, "JSON"),
        ("not json", "JSON"),
        ("[1]", "object"),
        ('{"quantity": 1}', "item"),
        ('{"item": "   ", "quantity": 1}', "item"),
        ('{"item": "' + "x" * 101 + '", "quantity": 1}', "item"),
        ('{"item": "a", "quantity": "2"}', "integer"),
        ('{"item": "a", "quantity": true}', "integer"),
        ('{"item": "a", "quantity": 0}', "between"),
        ('{"item": "a", "quantity": 1001}', "between"),
    ],
)
def test_invalid_orders_are_rejected(store: OrderStore, body: str | None, fragment: str) -> None:
    status, payload = _call(store, "POST /orders", body=body)
    assert status == 400
    assert fragment in payload["error"]


def test_missing_order_is_404(store: OrderStore) -> None:
    assert _call(store, "GET /orders/{order_id}", pathParameters={"order_id": "nope"})[0] == 404


def test_unknown_route_is_404(store: OrderStore) -> None:
    assert _call(store, "DELETE /orders")[0] == 404


def test_duplicate_order_id_is_refused(store: OrderStore) -> None:
    order = {"order_id": "fixed", "item": "a", "quantity": 1}
    store.create(order)
    with pytest.raises(OrderExistsError):
        store.create(order)
