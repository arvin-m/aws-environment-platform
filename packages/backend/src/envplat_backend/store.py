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
from envplat_contracts.errors import PolicyViolationError
from envplat_contracts.models import Environment
from envplat_contracts.states import EnvironmentState, OperationStatus

if TYPE_CHECKING:
    from types_boto3_dynamodb.client import DynamoDBClient
    from types_boto3_dynamodb.type_defs import TransactWriteItemTypeDef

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


def _active_keys(owner: str) -> list[dict[str, Any]]:
    """Keys of the owner's and the platform's sets of active environment IDs."""
    return [
        {"pk": {"S": f"ACTIVE#OWNER#{owner}"}, "sk": {"S": "ACTIVE"}},
        {"pk": {"S": "ACTIVE#PLATFORM"}, "sk": {"S": "ACTIVE"}},
    ]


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

    def create(
        self,
        environment: Environment,
        request_id: str,
        audit: AuditEvent,
        *,
        max_active_per_owner: int,
        max_active: int,
    ) -> None:
        """Record an environment, claim its request ID, and take an active place in one write."""
        owner = environment.request.owner
        limits = (max_active_per_owner, max_active)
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
                    *(
                        self._take_place(key, environment.environment_id, limit)
                        for key, limit in zip(_active_keys(owner), limits, strict=True)
                    ),
                    {"Put": {"TableName": self._table, "Item": _audit_item(audit)}},
                ]
            )
        except self._client.exceptions.TransactionCanceledException as error:
            # One reason per item, in the order written above.
            failed = [
                reason.get("Code") == "ConditionalCheckFailed"
                for reason in error.response["CancellationReasons"]
            ]
            if any(failed[:2]):
                raise ConflictError("environment ID or request ID already in use") from error
            messages = (
                f"limit of {max_active_per_owner} active environments per owner reached",
                f"limit of {max_active} active environments on the platform reached",
            )
            reasons = [m for m, full in zip(messages, failed[2:4], strict=True) if full]
            if reasons:
                raise PolicyViolationError(reasons) from error
            raise ConflictError("another request was being recorded; try again") from error

    def _take_place(
        self, key: dict[str, Any], environment_id: str, limit: int
    ) -> TransactWriteItemTypeDef:
        return {
            "Update": {
                "TableName": self._table,
                "Key": key,
                "UpdateExpression": "ADD environment_ids :id",
                "ConditionExpression": (
                    "attribute_not_exists(environment_ids) OR size(environment_ids) < :limit"
                ),
                "ExpressionAttributeValues": {
                    ":id": {"SS": [environment_id]},
                    ":limit": {"N": str(limit)},
                },
            }
        }

    def _release_place(self, key: dict[str, Any], environment_id: str) -> TransactWriteItemTypeDef:
        return {
            "Update": {
                "TableName": self._table,
                "Key": key,
                "UpdateExpression": "DELETE environment_ids :id",
                "ExpressionAttributeValues": {":id": {"SS": [environment_id]}},
            }
        }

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
        released = (
            _active_keys(environment.request.owner)
            if environment.state is EnvironmentState.DESTROYED
            else []
        )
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
                    *(self._release_place(key, environment.environment_id) for key in released),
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
