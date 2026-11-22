"""Shared fixtures: a moto table shaped like the Terraform one, a clock, and the service."""

from collections.abc import Iterator
from datetime import UTC, datetime

import boto3
import pytest
from moto import mock_aws
from types_boto3_dynamodb.client import DynamoDBClient

from envplat_backend.service import EnvironmentService
from envplat_backend.store import OWNER_INDEX, STATE_INDEX, Store

TABLE = "envplat-control"
START = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


def _index(name: str, key: str) -> dict[str, object]:
    return {
        "IndexName": name,
        "KeySchema": [
            {"AttributeName": key, "KeyType": "HASH"},
            {"AttributeName": "updated_at", "KeyType": "RANGE"},
        ],
        "Projection": {"ProjectionType": "ALL"},
    }


@pytest.fixture
def dynamodb(monkeypatch: pytest.MonkeyPatch) -> Iterator[DynamoDBClient]:
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        client = boto3.client("dynamodb")
        client.create_table(
            TableName=TABLE,
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": a, "AttributeType": "S"}
                for a in ("pk", "sk", "owner", "state", "updated_at")
            ],
            GlobalSecondaryIndexes=[_index(OWNER_INDEX, "owner"), _index(STATE_INDEX, "state")],  # type: ignore[list-item]
        )
        client.put_item(
            TableName=TABLE,
            Item={"pk": {"S": "CONFIG"}, "sk": {"S": "provisioning"}, "enabled": {"BOOL": True}},
        )
        yield client


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(dynamodb: DynamoDBClient) -> Store:
    return Store(dynamodb, TABLE)


@pytest.fixture
def service(store: Store, clock: Clock) -> EnvironmentService:
    return EnvironmentService(store, clock)
