"""Security properties of the control-plane Terraform."""

import re
from pathlib import Path

from envplat_backend import store
from envplat_contracts.models import Environment

PLATFORM = Path(__file__).parent.parent / "infra" / "platform"
SOURCE = "\n".join(p.read_text() for p in sorted(PLATFORM.glob("*.tf")))


def _blocks(resource_type: str) -> list[str]:
    return re.findall(rf'resource "{resource_type}" "\w+" \{{\n(.*?)\n\}}', SOURCE, re.S)


def test_every_route_requires_a_scoped_token() -> None:
    routes = _blocks("aws_apigatewayv2_route")
    assert routes
    for route in routes:
        assert re.search(r'authorization_type\s*=\s*"JWT"', route)
        assert re.search(r"authorization_scopes\s*=\s*\[\S", route)


def test_terraform_never_holds_a_secret_value() -> None:
    assert _blocks("aws_secretsmanager_secret")
    assert not _blocks("aws_secretsmanager_secret_version")


def test_control_plane_names_stay_outside_the_environment_prefix() -> None:
    names = re.findall(r'"(envplat-[\w.-]+)"', SOURCE)
    assert names
    assert [n for n in names if n.startswith("envplat-env-")] == []


def test_control_plane_roles_carry_the_boundary() -> None:
    roles = _blocks("aws_iam_role")
    assert roles
    for role in roles:
        assert re.search(r"permissions_boundary\s*=\s*var\.platform_boundary_arn", role)
        assert re.search(r'path\s*=\s*"/envplat/platform/"', role)


def test_pipe_variables_are_not_json_encoded() -> None:
    template = re.search(r"input_template\s*=\s*(.+)", SOURCE)
    assert template
    assert template.group(1).startswith('"')
    assert "<$.dynamodb.NewImage.environment_id.S>" in template.group(1)


def test_table_indexes_match_what_the_store_queries() -> None:
    # The first key_schema block of each index is its partition key.
    pattern = r'global_secondary_index \{\s*name\s*=\s*"([\w-]+)".*?attribute_name\s*=\s*"(\w+)"'
    indexes = dict(re.findall(pattern, SOURCE, re.S))
    assert indexes == {store.OWNER_INDEX: "owner", store.STATE_INDEX: "state"}


def test_pipe_filter_uses_the_attributes_the_store_writes() -> None:
    environment = Environment.model_validate(
        {
            "environment_id": "demo-0001",
            "request": {
                "environment_id": "demo-0001",
                "request_id": "req-0001",
                "owner": "sub-alice",
                "template": "orders-api",
                "template_version": "1.1.0",
                "size": "small",
                "expires_at": "2026-11-21T12:00:00+00:00",
            },
            "state": "PLANNING",
            "operation": {
                "operation_id": "op-1",
                "kind": "plan",
                "nonce": "n" * 24,
                "started_at": "2026-11-20T12:00:00+00:00",
            },
            "created_at": "2026-11-20T12:00:00+00:00",
            "updated_at": "2026-11-20T12:00:00+00:00",
        }
    )
    item = store._environment_item(environment)
    for attribute in [*re.findall(r"NewImage\.(\w+)\.S", SOURCE), "pending_operation_id"]:
        assert attribute in item, attribute
