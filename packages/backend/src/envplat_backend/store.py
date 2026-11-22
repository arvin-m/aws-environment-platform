"""DynamoDB persistence: environment records, request IDs, audit events, and settings."""

from __future__ import annotations

import contextlib
import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from envplat_backend.errors import ConflictError
from envplat_backend.github import Run
from envplat_contracts.models import Environment
from envplat_contracts.states import EnvironmentState, OperationStatus

if TYPE_CHECKING:
    from types_boto3_dynamodb.client import DynamoDBClient

OWNER_INDEX = "by-owner"
STATE_INDEX = "by-state"
LIST_LIMIT = 100


@dataclass(frozen=True)
class AuditEvent:
    environment_id: str | None
    actor: str
    action: str
    outcome: str
    detail: str
    at: datetime
    version: int | None = None


def _env_key(environment_id: str) -> dict[str, Any]:
    return {"pk": {"S": f"ENV#{environment_id}"}, "sk": {"S": "META"}}


def _dispatch_key(environment_id: str, operation_id: str) -> dict[str, Any]:
    # Kept apart from META so recording a run never re-triggers the dispatch pipe.
    return {"pk": {"S": f"ENV#{environment_id}"}, "sk": {"S": f"DISPATCH#{operation_id}"}}


def _environment_item(environment: Environment) -> dict[str, Any]:
    item: dict[str, Any] = {
        **_env_key(environment.environment_id),
        "environment_id": {"S": environment.environment_id},
        "owner": {"S": environment.request.owner},
        "state": {"S": environment.state.value},
        "updated_at": {"S": environment.updated_at.isoformat()},
        "version": {"N": str(environment.version)},
        "document": {"S": environment.model_dump_json()},
    }
    operation = environment.operation
    # The dispatch pipe forwards an item only while this attribute is present.
    if operation is not None and operation.status is OperationStatus.PENDING:
        item["pending_operation_id"] = {"S": operation.operation_id}
    return item


def _audit_item(event: AuditEvent) -> dict[str, Any]:
    item: dict[str, Any] = {
        # Platform setting changes have no environment and are kept under CONFIG.
        "pk": {"S": f"ENV#{event.environment_id}" if event.environment_id else "CONFIG"},
        "sk": {"S": f"AUDIT#{event.at.isoformat()}#{uuid.uuid4().hex}"},
        "actor": {"S": event.actor},
        "action": {"S": event.action},
        "outcome": {"S": event.outcome},
        "detail": {"S": event.detail},
        "at": {"S": event.at.isoformat()},
    }
    if event.version is not None:
        item["version"] = {"N": str(event.version)}
    return item


def _from_item(item: dict[str, Any]) -> Environment:
    return Environment.model_validate(json.loads(item["document"]["S"]))


class Store:
    def __init__(self, client: DynamoDBClient, table: str) -> None:
        self._client = client
        self._table = table

    def get(self, environment_id: str) -> Environment | None:
        item = self._client.get_item(
            TableName=self._table, Key=_env_key(environment_id), ConsistentRead=True
        ).get("Item")
        return _from_item(item) if item else None

    def create(self, environment: Environment, request_id: str, audit: AuditEvent) -> None:
        """Record a new environment and claim its request ID in one transaction."""
        try:
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table,
                            "Item": _environment_item(environment),
                            "ConditionExpression": "attribute_not_exists(pk)",
                        }
                    },
                    {
                        "Put": {
                            "TableName": self._table,
                            "Item": {
                                "pk": {"S": f"REQUEST#{request_id}"},
                                "sk": {"S": "REQUEST"},
                                "environment_id": {"S": environment.environment_id},
                                "owner": {"S": environment.request.owner},
                            },
                            "ConditionExpression": "attribute_not_exists(pk)",
                        }
                    },
                    {"Put": {"TableName": self._table, "Item": _audit_item(audit)}},
                ]
            )
        except self._client.exceptions.TransactionCanceledException as error:
            raise ConflictError("environment ID or request ID already in use") from error

    def request_owner(self, request_id: str) -> tuple[str, str] | None:
        """Return the environment ID and owner already holding a request ID."""
        item = self._client.get_item(
            TableName=self._table,
            Key={"pk": {"S": f"REQUEST#{request_id}"}, "sk": {"S": "REQUEST"}},
            ConsistentRead=True,
        ).get("Item")
        return (item["environment_id"]["S"], item["owner"]["S"]) if item else None

    def replace(self, environment: Environment, expected_version: int, audit: AuditEvent) -> None:
        """Write the next environment only if nobody changed it since it was read."""
        try:
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table,
                            "Item": _environment_item(environment),
                            "ConditionExpression": "version = :expected",
                            "ExpressionAttributeValues": {
                                ":expected": {"N": str(expected_version)}
                            },
                        }
                    },
                    {"Put": {"TableName": self._table, "Item": _audit_item(audit)}},
                ]
            )
        except self._client.exceptions.TransactionCanceledException as error:
            raise ConflictError("the environment changed; read it again and retry") from error

    def dispatch_record(self, environment_id: str, operation_id: str) -> dict[str, Any] | None:
        item = self._client.get_item(
            TableName=self._table,
            Key=_dispatch_key(environment_id, operation_id),
            ConsistentRead=True,
        ).get("Item")
        return {k: next(iter(v.values())) for k, v in item.items()} if item else None

    def record_dispatch(
        self,
        environment_id: str,
        operation_id: str,
        run: Run | None,
        at: datetime,
        audit: AuditEvent,
    ) -> None:
        """Remember the run started for an operation; a second record for it is ignored."""
        item: dict[str, Any] = {
            **_dispatch_key(environment_id, operation_id),
            "dispatched_at": {"S": at.isoformat()},
        }
        if run is not None:
            item["run_id"] = {"S": run.run_id}
            item["run_url"] = {"S": run.url}
        with contextlib.suppress(self._client.exceptions.TransactionCanceledException):
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table,
                            "Item": item,
                            "ConditionExpression": "attribute_not_exists(pk)",
                        }
                    },
                    {"Put": {"TableName": self._table, "Item": _audit_item(audit)}},
                ]
            )

    def audit(self, event: AuditEvent) -> None:
        self._client.put_item(TableName=self._table, Item=_audit_item(event))

    def audit_events(self, environment_id: str) -> list[dict[str, Any]]:
        items = self._client.query(
            TableName=self._table,
            KeyConditionExpression="pk = :pk AND begins_with(sk, :prefix)",
            ExpressionAttributeValues={
                ":pk": {"S": f"ENV#{environment_id}"},
                ":prefix": {"S": "AUDIT#"},
            },
        )["Items"]
        return [
            {
                key: next(iter(value.values()))
                for key, value in item.items()
                if key not in ("pk", "sk")
            }
            for item in items
        ]

    def by_owner(self, owner: str) -> list[Environment]:
        return list(self._query(OWNER_INDEX, "owner", owner))

    def by_state(self, state: EnvironmentState) -> list[Environment]:
        return list(self._query(STATE_INDEX, "state", state.value))

    def _query(self, index: str, attribute: str, value: str) -> Iterator[Environment]:
        response = self._client.query(
            TableName=self._table,
            IndexName=index,
            KeyConditionExpression="#a = :v",
            ExpressionAttributeNames={"#a": attribute},
            ExpressionAttributeValues={":v": {"S": value}},
            ScanIndexForward=False,
            Limit=LIST_LIMIT,
        )
        for item in response["Items"]:
            yield _from_item(item)

    def all_in_state(self, state: EnvironmentState) -> Iterator[Environment]:
        """Every environment in a state, across result pages, for background sweeps."""
        start: dict[str, Any] | None = None
        while True:
            page: dict[str, Any] = {
                "TableName": self._table,
                "IndexName": STATE_INDEX,
                "KeyConditionExpression": "#a = :v",
                "ExpressionAttributeNames": {"#a": "state"},
                "ExpressionAttributeValues": {":v": {"S": state.value}},
            }
            if start:
                page["ExclusiveStartKey"] = start
            response = self._client.query(**page)
            for item in response["Items"]:
                yield _from_item(item)
            start = response.get("LastEvaluatedKey")
            if not start:
                return

    def provisioning_enabled(self) -> bool:
        item = self._client.get_item(
            TableName=self._table,
            Key={"pk": {"S": "CONFIG"}, "sk": {"S": "provisioning"}},
            ConsistentRead=True,
        ).get("Item")
        return bool(item and item.get("enabled", {}).get("BOOL"))

    def set_provisioning(self, enabled: bool, audit: AuditEvent) -> None:
        self._client.transact_write_items(
            TransactItems=[
                {
                    "Put": {
                        "TableName": self._table,
                        "Item": {
                            "pk": {"S": "CONFIG"},
                            "sk": {"S": "provisioning"},
                            "enabled": {"BOOL": enabled},
                        },
                    }
                },
                {"Put": {"TableName": self._table, "Item": _audit_item(audit)}},
            ]
        )
