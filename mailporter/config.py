"""Load the user's OAuth configuration from ~/.mailporter/config.json."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from .state import mailporter_dir

_PLACEHOLDERS = {"", "PASTE_YOUR_AZURE_APP_CLIENT_ID_HERE",
                 "PASTE_YOUR_GOOGLE_OAUTH_CLIENT_ID_HERE",
                 "PASTE_YOUR_GOOGLE_OAUTH_CLIENT_SECRET_HERE"}


class ConfigError(RuntimeError):
    """Raised when the user's config.json is missing or incomplete."""


@dataclass(frozen=True)
class Config:
    ms_client_id: str
    ms_authority: str
    ms_scopes: tuple[str, ...]
    g_client_id: str
    g_client_secret: str
    g_scopes: tuple[str, ...]


def _default_config_path() -> Path:
    return mailporter_dir() / "config.json"


def config_path() -> Path:
    return Path(os.environ.get("MAILPORTER_CONFIG", _default_config_path()))


def load_config(path: Path | None = None) -> Config:
    path = path or config_path()
    if not path.exists():
        raise ConfigError(
            f"Config file not found: {path}\n"
            "Copy config.example.json to ~/.mailporter/config.json and fill in\n"
            "your own Microsoft + Google app credentials (see README.md, ~3 min)."
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Config file is not valid JSON: {path}\n{exc}") from exc

    ms = data.get("microsoft", {})
    g = data.get("google", {})

    ms_client_id = str(ms.get("client_id", ""))
    ms_authority = str(ms.get("authority", "https://login.microsoftonline.com/consumers"))
    ms_scopes = tuple(str(s) for s in ms.get("scopes", []))
    g_client_id = str(g.get("client_id", ""))
    g_client_secret = str(g.get("client_secret", ""))
    g_scopes = tuple(str(s) for s in g.get("scopes", []))

    missing = []
    if ms_client_id in _PLACEHOLDERS:
        missing.append("microsoft.client_id")
    if g_client_id in _PLACEHOLDERS:
        missing.append("google.client_id")
    if g_client_secret in _PLACEHOLDERS:
        missing.append("google.client_secret")
    if missing:
        raise ConfigError(
            "Config is missing real values for: " + ", ".join(missing) + "\n"
            "See README.md -> 'Register your own apps'."
        )

    return Config(
        ms_client_id=ms_client_id,
        ms_authority=ms_authority,
        ms_scopes=ms_scopes,
        g_client_id=g_client_id,
        g_client_secret=g_client_secret,
        g_scopes=g_scopes,
    )