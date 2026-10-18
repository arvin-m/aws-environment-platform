"""DynamoDB persistence for orders."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from types_boto3_dynamodb.service_resource import Table


class OrderExistsError(Exception):
    """Raised when an order ID is already taken."""


class OrderStore:
    """Reads and writes orders in one table keyed by `order_id`."""

    def __init__(self, table: Table) -> None:
        self._table = table

    def create(self, order: dict[str, Any]) -> None:
        try:
            self._table.put_item(Item=order, ConditionExpression="attribute_not_exists(order_id)")
        except self._table.meta.client.exceptions.ConditionalCheckFailedException as exc:
            raise OrderExistsError(order["order_id"]) from exc

    def get(self, order_id: str) -> dict[str, Any] | None:
        item = self._table.get_item(Key={"order_id": order_id}).get("Item")
        if item is None:
            return None
        return {k: int(v) if isinstance(v, Decimal) else v for k, v in item.items()}
