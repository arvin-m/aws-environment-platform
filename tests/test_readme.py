"""The README's configuration tables match the code they describe."""

import re
from dataclasses import fields
from datetime import timedelta
from pathlib import Path

from envplat_contracts.policy import Policy

ROOT = Path(__file__).parent.parent
README = (ROOT / "README.md").read_text()


def _table(heading: str) -> dict[str, str]:
    """Return the first two columns of the table under a README heading."""
    section = README.split(f"\n### {heading}\n", 1)[1].split("\n#", 1)[0]
    return dict(re.findall(r"^\| `(\w+)` \| ([^|]+?) \|", section, re.M))


def _code(values: list[str]) -> str:
    return ", ".join(f"`{v}`" for v in values)


def _hcl_default(block: str) -> str:
    match = re.search(r"^  default\s*=\s*(.+)$", block, re.M)
    if match is None:
        return "required"
    value = match.group(1).strip()
    if value == '""':
        return "empty"
    if value.startswith("["):
        return _code(re.findall(r'"([^"]*)"', value))
    if value.startswith('"'):
        return f"`{value.strip('"')}`"
    return value


def _duration(value: timedelta) -> str:
    days, hours = value.days, value.seconds // 3600
    amount, unit = (days, "day") if days else (hours, "hour")
    return f"{amount} {unit}" + ("" if amount == 1 else "s")


def _policy_default(value: object) -> str:
    if isinstance(value, timedelta):
        return _duration(value)
    if isinstance(value, frozenset):
        return _code(sorted(value))
    if isinstance(value, dict):
        return ", ".join(f"`{k}`: {_code(sorted(v))}" for k, v in value.items())
    return str(value)


def test_platform_table_matches_the_terraform_variables() -> None:
    source = (ROOT / "infra" / "platform" / "variables.tf").read_text()
    variables = re.findall(r'^variable "(\w+)" \{\n(.*?)^\}', source, re.M | re.S)
    assert _table("Platform") == {name: _hcl_default(block) for name, block in variables}


def test_policy_table_matches_the_policy_defaults() -> None:
    policy = Policy()
    documented = _table("Policy")
    defaults = {f.name: _policy_default(getattr(policy, f.name)) for f in fields(Policy)}
    assert documented == {name: defaults[name] for name in documented}
    assert set(documented) == set(defaults) - {"clock_allowance"}
