"""Application settings loader and duration parsing for nvfeed.toml."""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from nvfeed.models import PackageMeta

_DURATION_RE = re.compile(r"^\s*([+-]?\d+)\s*([smhd])\s*$", re.IGNORECASE)
_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_UNIT_SECONDS: dict[str, int] = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
}


def parse_duration(value: str) -> int:
    """Parse a duration string like '30s', '5m', '6h', or '1d' into positive seconds."""
    if not isinstance(value, str):
        raise ValueError(f"Duration must be a string, got {type(value).__name__}")
    match = _DURATION_RE.match(value)
    if match is None:
        raise ValueError(f"Invalid duration string: {value!r}")
    amount = int(match.group(1))
    unit = match.group(2).lower()
    if amount <= 0:
        raise ValueError(f"Duration must be positive, got {value!r}")
    return amount * _UNIT_SECONDS[unit]


def _expand_env_vars(value: Any) -> Any:
    """Recursively expand ${ENV_VAR} placeholders in TOML string values."""
    if isinstance(value, str):
        return _ENV_VAR_RE.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, list):
        return [_expand_env_vars(item) for item in value]
    if isinstance(value, dict):
        return {k: _expand_env_vars(v) for k, v in value.items()}
    return value


class ServerSettings(BaseModel):
    """HTTP server settings."""

    host: str = "0.0.0.0"
    port: int = 8000
    base_url: str = "http://localhost:8000"
    site_title: str = "nvfeed"

    @field_validator("port")
    @classmethod
    def _validate_port(cls, value: int) -> int:
        if not (1 <= value <= 65535):
            raise ValueError(f"Server port must be between 1 and 65535, got {value}")
        return value


class NvcheckerSettings(BaseModel):
    """nvchecker invocation and hot-reload settings."""

    config_path: Path = Path("./config/nvchecker.toml")
    auto_reload: bool = True
    reload_interval: str = "30s"
    command: str = "nvchecker"

    @field_validator("reload_interval")
    @classmethod
    def _validate_reload_interval(cls, value: str) -> str:
        parse_duration(value)
        return value


class DatabaseSettings(BaseModel):
    """SQLite database settings."""

    path: Path = Path("./data/nvfeed.db")
    retention: str | None = "30d"
    cleanup_interval: str = "1d"

    @field_validator("retention")
    @classmethod
    def _validate_retention(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(
                f"Database retention must be a string or None, got {type(value).__name__}"
            )
        stripped = value.strip()
        if stripped == "":
            return None
        parse_duration(stripped)
        return stripped

    @field_validator("cleanup_interval")
    @classmethod
    def _validate_cleanup_interval(cls, value: str) -> str:
        parse_duration(value)
        return value.strip()


class DefaultsSettings(BaseModel):
    """Default package check and notification behavior."""

    interval: str = "6h"
    notify: list[str] = Field(default_factory=lambda: ["default"])
    notify_on_init: bool = False
    failure_alert_threshold: int = 3

    @field_validator("interval")
    @classmethod
    def _validate_interval(cls, value: str) -> str:
        parse_duration(value)
        return value

    @field_validator("failure_alert_threshold")
    @classmethod
    def _validate_threshold(cls, value: int) -> int:
        if value < 1:
            raise ValueError(
                f"failure_alert_threshold must be >= 1, got {value}"
            )
        return value


class NotifyOptions(BaseModel):
    """Notification delivery options."""

    aggregate: bool = True
    max_retries: int = 3

    @field_validator("max_retries")
    @classmethod
    def _validate_max_retries(cls, value: int) -> int:
        if value < 1:
            raise ValueError(f"max_retries must be >= 1, got {value}")
        return value


class NotifySettings(BaseModel):
    """Notification groups and delivery options."""

    groups: dict[str, list[str]] = Field(default_factory=dict)
    options: NotifyOptions = Field(default_factory=NotifyOptions)


class AppSettings(BaseModel):
    """Top-level nvfeed application settings."""

    server: ServerSettings = Field(default_factory=ServerSettings)
    nvchecker: NvcheckerSettings = Field(default_factory=NvcheckerSettings)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    defaults: DefaultsSettings = Field(default_factory=DefaultsSettings)
    notify: NotifySettings = Field(default_factory=NotifySettings)
    packages: dict[str, PackageMeta] = Field(default_factory=dict)
    config_path: Path | None = None

    @model_validator(mode="after")
    def _validate_package_intervals(self) -> AppSettings:
        for pkg_id, meta in self.packages.items():
            if meta.interval is not None:
                try:
                    parse_duration(meta.interval)
                except ValueError as exc:
                    raise ValueError(
                        f"Invalid interval for package '{pkg_id}': {exc}"
                    ) from exc
        return self


def load_settings(path: str | Path) -> AppSettings:
    """Load nvfeed.toml, expand ${ENV_VAR} strings, and sanitize notify groups."""
    settings_path = Path(path)
    with settings_path.open("rb") as f:
        raw = tomllib.load(f)

    expanded = _expand_env_vars(raw)

    notify_raw = expanded.get("notify")
    if isinstance(notify_raw, dict):
        groups_raw = notify_raw.get("groups")
        if isinstance(groups_raw, dict):
            cleaned_groups: dict[str, Any] = {}
            for group_name, urls in groups_raw.items():
                if isinstance(urls, list):
                    cleaned_groups[group_name] = [
                        item.strip() if isinstance(item, str) else item
                        for item in urls
                        if not isinstance(item, str) or item.strip() != ""
                    ]
                else:
                    cleaned_groups[group_name] = urls
            notify_raw["groups"] = cleaned_groups

    expanded["config_path"] = settings_path
    return AppSettings.model_validate(expanded)
