"""Hardening rules for GitHub Actions workflows."""

import os
import re
from pathlib import Path

import pytest

GITHUB = Path(__file__).parent.parent / ".github"
WORKFLOWS = sorted((GITHUB / "workflows").glob("*.yml"))


def _run_blocks(text: str) -> list[str]:
    """Return the body of every `run:` step."""
    blocks: list[str] = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        match = re.match(r"^(\s*)(?:- )?run:(.*)$", line)
        if not match:
            continue
        indent = len(match.group(1))
        body = [match.group(2)]
        for following in lines[i + 1 :]:
            if following.strip() and len(following) - len(following.lstrip()) <= indent:
                break
            body.append(following)
        blocks.append("\n".join(body))
    return blocks


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_run_steps_take_inputs_only_through_env(workflow: Path) -> None:
    assert not [b for b in _run_blocks(workflow.read_text()) if "${{" in b]


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_actions_are_pinned_to_a_commit(workflow: Path) -> None:
    uses = re.findall(r"uses:\s*(\S+)", workflow.read_text())
    assert uses
    assert [u for u in uses if not re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u)] == []


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_referenced_scripts_exist_and_are_executable(workflow: Path) -> None:
    for script in re.findall(r"\.github/scripts/[\w.-]+", workflow.read_text()):
        path = GITHUB.parent / script
        assert path.is_file() and os.access(path, os.X_OK), script


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_nonce_never_reaches_a_printed_environment(workflow: Path) -> None:
    text = workflow.read_text()
    assert "inputs.nonce" not in text
    if re.search(r"^\s+nonce:\s*$", text, re.M):
        assert ".github/scripts/load-nonce.sh" in text


def test_job_environment_takes_no_settings_from_plain_variables() -> None:
    # Step logs print the job environment; only secrets are masked there.
    for workflow in WORKFLOWS:
        assert not re.findall(r"^\s+\w+: \$\{\{ vars\.(?!AWS_REGION\b)", workflow.read_text(), re.M)


def test_deploy_masks_identifiers_before_terraform_prints_them() -> None:
    steps = _run_blocks((GITHUB / "workflows" / "platform.yml").read_text())
    mask = next(i for i, step in enumerate(steps) if "mask-identifiers.sh" in step)
    plan = next(i for i, step in enumerate(steps) if " plan " in step)
    assert mask < plan

    script = (GITHUB / "scripts" / "mask-identifiers.sh").read_text()
    masked = set(re.findall(r"\.(\w+)\.value", script))
    outputs = (GITHUB.parent / "infra" / "platform" / "outputs.tf").read_text()
    assert masked == {"api_url", "user_pool_id", "cli_client_id"}
    assert masked <= set(re.findall(r'^output "(\w+)"', outputs, re.M))


def test_apply_fetches_the_bundle_the_plan_stored() -> None:
    # The apply has its own operation ID, so only the approved hash can name the plan's bundle.
    workflows = GITHUB / "workflows"
    stored = re.findall(
        r"plans/\$ENVIRONMENT_ID/\$(\w+)\.tar\.gz", (workflows / "plan.yml").read_text()
    )
    fetched = re.findall(
        r"plans/\$ENVIRONMENT_ID/\$(\w+)\.tar\.gz", (workflows / "apply.yml").read_text()
    )
    assert stored == ["sha"]
    assert fetched == ["BUNDLE_SHA256"]
    assert re.search(r"sha=\$\(sha256sum \"\$bundle\"", (workflows / "plan.yml").read_text())


def test_results_are_stored_before_they_are_sent() -> None:
    # The reconciler can only restore a lost message from a copy written first.
    script = (GITHUB / "scripts" / "report-result.sh").read_text()
    stored = script.find('"s3://$STATE_BUCKET/results/$ENVIRONMENT_ID/$OPERATION_ID.json"')
    sent = script.find("aws sqs send-message")
    assert 0 <= stored < sent


def _trusted_workflows() -> dict[str, set[str]]:
    variables = (GITHUB.parent / "infra" / "bootstrap" / "variables.tf").read_text()
    block = variables.split('variable "role_workflows"', 1)[1].split("\n}\n", 1)[0]
    return {
        role: set(re.findall(r'"([\w.-]+\.yml)"', files))
        for role, files in re.findall(r"^\s+([\w-]+)\s+=\s+\[(.*?)\]", block, re.M)
    }


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_every_role_a_workflow_assumes_trusts_it(workflow: Path) -> None:
    trusted = _trusted_workflows()
    for secret in re.findall(r"secrets\.ENVPLAT_(\w+)_ROLE_ARN", workflow.read_text()):
        role = secret.lower().replace("_", "-")
        assert workflow.name in trusted[role], (role, workflow.name)


def test_drift_check_is_read_only_and_never_waits_for_a_deployment() -> None:
    text = (GITHUB / "workflows" / "drift.yml").read_text()
    assert re.findall(r"secrets\.(ENVPLAT_\w+_ROLE_ARN)", text) == ["ENVPLAT_PLAN_ROLE_ARN"]
    commands = re.findall(r"terraform -chdir=\"\$TEMPLATE_DIR\" (\w+)", text)
    assert commands == ["init", "plan", "show"]
    assert "plan -refresh-only -lock=false" in text
    [group] = re.findall(r"^\s+group: (.+)$", text, re.M)
    assert group == "drift-${{ inputs.environment_id }}"
    deployments = ["plan.yml", "apply.yml", "destroy.yml"]
    assert all(group not in (GITHUB / "workflows" / w).read_text() for w in deployments)


def test_apply_records_refreshed_state_before_reporting_success() -> None:
    # Drift checks compare against state; state from the create calls alone reports false drift.
    text = (GITHUB / "workflows" / "apply.yml").read_text()
    refreshed = text.find("apply -refresh-only -auto-approve")
    reported = text.find("report-result.sh apply succeeded")
    assert 0 <= text.find("apply tfplan") < refreshed < reported


def test_setup_guide_lists_every_repository_setting() -> None:
    guide = (GITHUB.parent / "docs" / "setup.md").read_text()
    documented = set(re.findall(r"^\| `(\w+)` \| (secret|variable)", guide, re.M))
    kinds = {"secrets": "secret", "vars": "variable"}
    used = {
        (name, kinds[kind])
        for workflow in WORKFLOWS
        for kind, name in re.findall(r"\b(secrets|vars)\.(\w+)", workflow.read_text())
    }
    assert documented == used
