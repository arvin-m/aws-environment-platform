"""Dependency rules between workspace packages."""

import importlib
import re
import tomllib
from pathlib import Path

import pytest

PACKAGES = Path(__file__).parent.parent / "packages"


def _dependencies(package: str) -> set[str]:
    project = tomllib.loads((PACKAGES / package / "pyproject.toml").read_text())["project"]
    return {re.split(r"[\s;\[<>=!~]", dep, maxsplit=1)[0] for dep in project["dependencies"]}


@pytest.mark.parametrize("package", ["contracts", "cli"])
def test_package_does_not_depend_on_backend(package: str) -> None:
    assert "envplat-backend" not in _dependencies(package)


def test_contracts_depends_on_no_workspace_package() -> None:
    assert not {d for d in _dependencies("contracts") if d.startswith(("envplat-", "envctl"))}


@pytest.mark.parametrize("module", ["envplat_contracts", "envplat_backend", "envctl", "orders_api"])
def test_package_is_importable(module: str) -> None:
    importlib.import_module(module)


def test_cli_source_never_imports_the_backend() -> None:
    sources = (PACKAGES / "cli" / "src").rglob("*.py")
    assert not [p.name for p in sources if "envplat_backend" in p.read_text()]
