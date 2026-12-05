"""The contracts and the pipeline workflows must agree on result fields and input patterns."""

import re
from pathlib import Path

import pytest

from envplat_contracts import models
from envplat_contracts.models import DriftResult, PipelineResult

SCRIPTS = Path(__file__).parents[2] / ".github" / "scripts"


def test_result_fields_match_what_the_workflows_send() -> None:
    script = (SCRIPTS / "report-result.sh").read_text()
    sent = set(re.findall(r"--arg (\w+) ", script)) | set(re.findall(r"\{(\w+): \$\w+\}", script))
    assert sent == set(PipelineResult.model_fields) == set(DriftResult.model_fields)


def _workflow_patterns() -> dict[str, str]:
    script = (SCRIPTS / "validate-inputs.sh").read_text()
    return dict(re.findall(r"\[(\w+)\]='([^']+)'", script))


@pytest.mark.parametrize(
    ("variable", "pattern"),
    [
        ("ENVIRONMENT_ID", models.ENVIRONMENT_ID_PATTERN),
        ("REQUEST_ID", models.REQUEST_ID_PATTERN),
        ("OPERATION_ID", models.OPERATION_ID_PATTERN),
        ("NONCE", models.NONCE_PATTERN),
    ],
)
def test_input_patterns_match_the_workflows(variable: str, pattern: str) -> None:
    assert _workflow_patterns()[variable] == pattern
