"""Pure nvchecker.toml parser, config merger, and subset config writer."""

from __future__ import annotations

import copy
import os
import tomllib
from pathlib import Path
from typing import Any

import tomli_w
from pydantic import BaseModel, Field

from nvfeed.models import MergedPackageConfig, NvcheckerEntry
from nvfeed.settings import AppSettings, parse_duration


class NvcheckerConfig(BaseModel):
    """Parsed representation of a native nvchecker.toml file."""

    global_config: dict[str, Any] = Field(default_factory=dict)
    entries: dict[str, NvcheckerEntry] = Field(default_factory=dict)
    source_path: Path


def load_nvchecker_config(path: str | Path) -> NvcheckerConfig:
    """Parse a native nvchecker.toml file without mutating it."""
    source_path = Path(path)
    with source_path.open("rb") as f:
        raw = tomllib.load(f)

    global_config: dict[str, Any] = {}
    if "__config__" in raw:
        cfg_section = raw["__config__"]
        if not isinstance(cfg_section, dict):
            raise ValueError("[__config__] section in nvchecker.toml must be a table")
        global_config = copy.deepcopy(cfg_section)

    entries: dict[str, NvcheckerEntry] = {}
    for key, section in raw.items():
        if key == "__config__":
            continue
        if not isinstance(section, dict):
            continue
        source = section.get("source")
        if not isinstance(source, str) or not source.strip():
            raise ValueError(
                f"Package '{key}' in {source_path} is missing a valid 'source' field"
            )
        entries[key] = NvcheckerEntry(
            id=key,
            source=source.strip(),
            raw_config=copy.deepcopy(section),
        )

    return NvcheckerConfig(
        global_config=global_config,
        entries=entries,
        source_path=source_path,
    )


def merge_configs(
    nv_cfg: NvcheckerConfig,
    app_settings: AppSettings,
) -> tuple[dict[str, MergedPackageConfig], list[str]]:
    """Merge native nvchecker entries with optional nvfeed metadata overrides."""
    default_interval_sec = parse_duration(app_settings.defaults.interval)
    default_category = app_settings.defaults.category
    default_notify = list(app_settings.defaults.notify)

    merged: dict[str, MergedPackageConfig] = {}
    for pkg_id, entry in nv_cfg.entries.items():
        meta = app_settings.packages.get(pkg_id)

        name = meta.name if (meta is not None and meta.name) else pkg_id
        category = (
            meta.category
            if (meta is not None and "category" in meta.model_fields_set)
            else default_category
        )
        homepage = meta.homepage if meta is not None else None
        tags = list(meta.tags) if meta is not None else []
        interval_seconds = (
            parse_duration(meta.interval)
            if (meta is not None and meta.interval is not None)
            else default_interval_sec
        )
        if meta is not None and meta.notify is not None:
            notify_groups = list(meta.notify)
        else:
            notify_groups = list(default_notify)

        merged[pkg_id] = MergedPackageConfig(
            id=pkg_id,
            name=name,
            source=entry.source,
            category=category,
            homepage=homepage,
            tags=tags,
            interval_seconds=interval_seconds,
            notify_groups=notify_groups,
        )

    warnings = [
        f"Package '{pkg_id}' configured in nvfeed.toml is missing from nvchecker.toml"
        for pkg_id in app_settings.packages
        if pkg_id not in nv_cfg.entries
    ]
    return merged, warnings


def write_subset_nvchecker_config(
    nv_cfg: NvcheckerConfig,
    pkg_ids: list[str],
    temp_dir: Path,
) -> tuple[Path, Path, Path]:
    """Write a temporary native nvchecker config for pkg_ids without touching the original.

    Returns (config_path, oldver_path, newver_path).
    """
    temp_dir.mkdir(parents=True, exist_ok=True)
    config_path = temp_dir / "nvchecker.toml"
    oldver_path = temp_dir / "oldver.json"
    newver_path = temp_dir / "newver.json"

    global_cfg = copy.deepcopy(nv_cfg.global_config)

    raw_keyfile = global_cfg.get("keyfile")
    if isinstance(raw_keyfile, str) and raw_keyfile.strip():
        expanded = os.path.expandvars(os.path.expanduser(raw_keyfile.strip()))
        keyfile_path = Path(expanded)
        if not keyfile_path.is_absolute():
            keyfile_path = (nv_cfg.source_path.parent / keyfile_path).resolve()
        if keyfile_path.exists():
            global_cfg["keyfile"] = str(keyfile_path)
        else:
            global_cfg.pop("keyfile", None)
    elif "keyfile" in global_cfg:
        global_cfg.pop("keyfile", None)

    global_cfg["oldver"] = str(oldver_path)
    global_cfg["newver"] = str(newver_path)

    doc: dict[str, Any] = {"__config__": global_cfg}
    for pkg_id in dict.fromkeys(pkg_ids):
        if pkg_id not in nv_cfg.entries:
            raise KeyError(f"Package '{pkg_id}' not found in nvchecker config")
        doc[pkg_id] = copy.deepcopy(nv_cfg.entries[pkg_id].raw_config)

    config_path.write_text(tomli_w.dumps(doc), encoding="utf-8")
    return config_path, oldver_path, newver_path
