"""Security properties of the control-plane Terraform."""

import importlib
import re
from pathlib import Path

import pytest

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


def _variable_default(name: str) -> int:
    match = re.search(rf'variable "{name}" \{{.*?default\s*=\s*(\d+)', SOURCE, re.S)
    assert match, name
    return int(match.group(1))


def test_handlers_named_in_terraform_exist() -> None:
    handlers = re.findall(r'handler\s*=\s*"([\w.]+)"', SOURCE)
    assert len(handlers) == 4
    for handler in handlers:
        module, _, name = handler.rpartition(".")
        assert callable(getattr(importlib.import_module(module), name)), handler


def _queue_visibility(queue: str) -> int:
    block = re.search(rf'resource "aws_sqs_queue" "{queue}" \{{(.*?)\n\}}', SOURCE, re.S)
    assert block, queue
    value = re.search(r"visibility_timeout_seconds\s*=\s*(\S+)", block.group(1))
    assert value, queue
    raw = value.group(1)
    return _variable_default(raw.removeprefix("var.")) if raw.startswith("var.") else int(raw)


@pytest.mark.parametrize(
    ("queue", "timeout"),
    [("work", "worker_timeout_seconds"), ("results", "results_timeout_seconds")],
)
def test_queues_outlast_six_function_timeouts(queue: str, timeout: str) -> None:
    assert _queue_visibility(queue) >= 6 * _variable_default(timeout)


def test_identifying_settings_stay_out_of_plan_output() -> None:
    # The state bucket name includes the account ID; the app settings identify the installation.
    blocks = dict(re.findall(r'variable "(github_\w+|state_bucket)" \{(.*?)\n\}', SOURCE, re.S))
    assert set(blocks) == {
        "github_app_client_id",
        "github_installation_id",
        "github_repository",
        "state_bucket",
    }
    for name, body in blocks.items():
        assert re.search(r"sensitive\s*=\s*true", body), name


def test_every_function_logs_json() -> None:
    functions = _blocks("aws_lambda_function")
    assert functions
    for function in functions:
        assert re.search(r'log_format\s*=\s*"JSON"', function)


def test_every_alarm_notifies_the_alert_topic() -> None:
    alarms = _blocks("aws_cloudwatch_metric_alarm")
    assert alarms
    for alarm in alarms:
        assert re.search(r"alarm_actions\s*=\s*\[aws_sns_topic\.alerts\.arn\]", alarm)


def test_sweep_metrics_read_fields_the_reconciler_logs() -> None:
    block = re.search(r"sweep_metrics = \{(.*?)\}", SOURCE, re.S)
    assert block
    fields = re.findall(r'= "(\w+)"', block.group(1))
    assert fields and set(fields) <= set(
        importlib.import_module("envplat_backend.reconciler").OUTCOMES
    )


def test_alarm_email_stays_out_of_logs() -> None:
    variable = re.search(r'variable "alarm_email" \{(.*?)\n\}', SOURCE, re.S)
    assert variable and re.search(r"sensitive\s*=\s*true", variable.group(1))
    workflow = (PLATFORM.parents[1] / ".github" / "workflows" / "platform.yml").read_text()
    assert "TF_VAR_alarm_email: ${{ secrets." in workflow


@pytest.mark.parametrize("role", ["api", "results_function", "reconciler"])
def test_roles_that_can_end_an_environment_can_release_its_place(role: str) -> None:
    policy = re.search(rf'data "aws_iam_policy_document" "{role}" \{{\n(.*?)\n\}}', SOURCE, re.S)
    assert policy
    assert '"dynamodb:UpdateItem"' in policy.group(1)


def test_deploy_supplies_every_variable_without_a_default() -> None:
    blocks = re.findall(r'variable "(\w+)" \{\n(.*?)\n\}', SOURCE, re.S)
    required = {name for name, body in blocks if not re.search(r"^  default\s*=", body, re.M)}
    github = PLATFORM.parent.parent / ".github"
    deploy = (github / "workflows" / "platform.yml").read_text()
    deploy += (github / "scripts" / "platform-env.sh").read_text()
    assert required
    assert required - set(re.findall(r"TF_VAR_(\w+)", deploy)) == set()
