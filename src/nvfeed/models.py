"""Core Pydantic data models for nvfeed."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

PackageStatus = Literal["pending", "ok", "stale", "error"]


class PackageMeta(BaseModel):
    """Optional per-package metadata overrides from nvfeed.toml."""

    name: str | None = None
    category: str = "uncategorized"
    homepage: str | None = None
    tags: list[str] = Field(default_factory=list)
    interval: str | None = None
    notify: list[str] | None = None


class NvcheckerEntry(BaseModel):
    """A single package section parsed from native nvchecker.toml."""

    id: str
    source: str
    raw_config: dict[str, Any] = Field(default_factory=dict)


class MergedPackageConfig(BaseModel):
    """Resolved package configuration combining nvchecker.toml and nvfeed.toml."""

    id: str
    name: str
    source: str
    category: str
    homepage: str | None = None
    tags: list[str] = Field(default_factory=list)
    interval_seconds: int
    notify_groups: list[str] = Field(default_factory=list)


class CheckResult(BaseModel):
    """Outcome of running nvchecker for a single package."""

    pkg_id: str
    ok: bool
    version: str | None = None
    raw_version: str | None = None
    url: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    checked_at: datetime


class PackageRecord(BaseModel):
    """Persisted package state stored in SQLite."""

    id: str
    name: str
    source: str
    category: str
    homepage: str | None = None
    tags: list[str] = Field(default_factory=list)
    version: str | None = None
    raw_version: str | None = None
    url: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)
    status: PackageStatus = "pending"
    updated_at: datetime | None = None
    checked_at: datetime | None = None
    next_check_at: datetime | None = None
    consecutive_failures: int = 0
    last_error: str | None = None


class ReleaseEvent(BaseModel):
    """Recorded version update event."""

    id: int
    pkg_id: str
    pkg_name: str
    category: str
    old_version: str | None = None
    new_version: str
    url: str | None = None
    detected_at: datetime


class NotificationLog(BaseModel):
    """Queued or dispatched notification record."""

    id: int
    event_id: int | None = None
    pkg_id: str
    channel_group: str
    kind: Literal["release", "health"]
    status: Literal["pending", "sent", "failed"]
    attempts: int
    last_error: str | None = None
    created_at: datetime
    sent_at: datetime | None = None
