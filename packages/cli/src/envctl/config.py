"""Where the platform is: settings saved by `envctl configure`, overridable from the environment."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

import typer

# Environment variables win over the saved file, field by field.
VARIABLES = {
    "api_url": "ENVCTL_API_URL",
    "login_url": "ENVCTL_LOGIN_URL",
    "client_id": "ENVCTL_CLIENT_ID",
}


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    api_url: str
    login_url: str
    client_id: str


def config_dir() -> Path:
    """Directory for settings and tokens; ENVCTL_CONFIG_DIR keeps separate identities apart."""
    return Path(os.environ.get("ENVCTL_CONFIG_DIR") or typer.get_app_dir("envctl"))


def _settings_file() -> Path:
    return config_dir() / "settings.json"


def load() -> Settings:
    path = _settings_file()
    saved = json.loads(path.read_text()) if path.exists() else {}
    values = {field: os.environ.get(var) or saved.get(field) for field, var in VARIABLES.items()}
    missing = [VARIABLES[field] for field, value in values.items() if not value]
    if missing:
        raise ConfigError(
            "not configured: run `envctl configure` or set " + ", ".join(sorted(missing))
        )
    return Settings(**{k: str(v).rstrip("/") for k, v in values.items()})


def save(settings: Settings) -> Path:
    path = _settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(settings), indent=2) + "\n")
    return path
