"""Security properties of the control-plane Terraform."""

import re
from pathlib import Path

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
