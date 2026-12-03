from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from nvfeed.models import CheckResult
from nvfeed.nvconfig import NvcheckerConfig, write_subset_nvchecker_config

logger = logging.getLogger(__name__)

_LOG_META_KEYS = frozenset(
    {
        "name",
        "event",
        "level",
        "logger_name",
        "logger",
        "timestamp",
        "version",
        "raw_version",
        "old_version",
        "url",
        "rich_result",
        "exc_info",
        "exception",
        "error",
    }
)


def _resolve_command(command: str) -> str:
    """Resolve bare command name against PATH and current Python bin directory."""
    if "/" in command or os.sep in command:
        return command
    if shutil.which(command) is not None:
        return command
    sibling = Path(sys.executable).parent / command
    if sibling.is_file() and os.access(sibling, os.X_OK):
        return str(sibling)
    return command


@dataclass
class _ParsedOutcome:
    version: str | None = None
    raw_version: str | None = None
    url: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


def _extract_newver_mapping(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    if isinstance(payload.get("data"), dict):
        return payload["data"]
    return payload


def _parse_newver_file(newver_path: Path, valid_ids: set[str]) -> dict[str, _ParsedOutcome]:
    if not newver_path.exists():
        return {}
    try:
        raw_text = newver_path.read_text(encoding="utf-8").strip()
        if not raw_text:
            return {}
        payload = json.loads(raw_text)
    except (OSError, json.JSONDecodeError):
        return {}

    data = _extract_newver_mapping(payload)
    outcomes: dict[str, _ParsedOutcome] = {}
    for pkg_id, entry in data.items():
        if pkg_id not in valid_ids:
            continue
        if isinstance(entry, str):
            outcomes[pkg_id] = _ParsedOutcome(
                version=entry,
                raw_version=entry,
            )
        elif isinstance(entry, dict):
            ver = entry.get("version")
            if ver is None:
                continue
            version_str = str(ver)
            raw_ver = entry.get("raw_version")
            raw_version_str = str(raw_ver) if raw_ver is not None else version_str
            url = entry.get("url") if isinstance(entry.get("url"), str) else None
            extra = {
                k: v
                for k, v in entry.items()
                if k not in {"version", "raw_version", "url"}
            }
            outcomes[pkg_id] = _ParsedOutcome(
                version=version_str,
                raw_version=raw_version_str,
                url=url,
                extra=extra,
            )
    return outcomes


def _format_log_error(obj: dict[str, Any]) -> str:
    parts: list[str] = []
    err = obj.get("error")
    if isinstance(err, str) and err.strip():
        parts.append(err.strip())

    event = obj.get("event")
    if isinstance(event, str) and event.strip() and event.strip() not in parts:
        parts.append(event.strip())

    exc_raw = obj.get("exc_info") or obj.get("exception")
    if isinstance(exc_raw, str) and exc_raw.strip():
        lines = [line.strip() for line in exc_raw.strip().splitlines() if line.strip()]
        tail = lines[-1] if lines else exc_raw.strip()
        if tail not in parts:
            parts.append(tail)

    return "; ".join(parts) if parts else "nvchecker check failed"


def _is_error_event(obj: dict[str, Any]) -> bool:
    level = str(obj.get("level", "")).lower()
    event = obj.get("event")
    if event in ("updated", "up-to-date"):
        return False
    if level in ("error", "critical", "exception"):
        return True
    if obj.get("error") is not None or obj.get("exc_info") is not None or obj.get("exception") is not None:
        return True
    if level not in ("debug", "info", "warning") and isinstance(event, str):
        lowered = event.lower()
        if "error" in lowered or "fail" in lowered or "exception" in lowered:
            return True
    return False


def _summarize_ids(pkg_ids: list[str], limit: int = 10) -> str:
    if len(pkg_ids) <= limit:
        return ", ".join(pkg_ids)
    return f"{', '.join(pkg_ids[:limit])} (+{len(pkg_ids) - limit} more)"


def _parse_log_streams(
    stdout_text: str,
    stderr_text: str,
    valid_ids: set[str],
) -> tuple[dict[str, _ParsedOutcome], dict[str, str], list[str]]:
    successes: dict[str, _ParsedOutcome] = {}
    errors: dict[str, str] = {}
    non_json_stderr: list[str] = []

    for stream_name, text in (("stdout", stdout_text), ("stderr", stderr_text)):
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                if stream_name == "stderr":
                    non_json_stderr.append(line)
                continue

            if not isinstance(obj, dict):
                continue

            name = obj.get("name")
            if not isinstance(name, str) or name not in valid_ids:
                continue

            event = obj.get("event")
            if event in ("updated", "up-to-date") and obj.get("version") is not None:
                rich = obj.get("rich_result") if isinstance(obj.get("rich_result"), dict) else {}
                version_str = str(obj["version"])
                raw_ver = obj.get("raw_version")
                if raw_ver is None:
                    raw_ver = rich.get("raw_version")
                raw_version_str = str(raw_ver) if raw_ver is not None else None
                url = obj.get("url") if isinstance(obj.get("url"), str) else None
                if url is None and isinstance(rich.get("url"), str):
                    url = rich.get("url")
                extra: dict[str, Any] = {
                    k: v
                    for k, v in rich.items()
                    if k not in {"version", "raw_version", "url"} and v is not None
                }
                for k, v in obj.items():
                    if k not in _LOG_META_KEYS and v is not None:
                        extra.setdefault(k, v)
                successes[name] = _ParsedOutcome(
                    version=version_str,
                    raw_version=raw_version_str,
                    url=url,
                    extra=extra,
                )
            elif _is_error_event(obj):
                formatted = _format_log_error(obj)
                if name not in errors or (event != "no-result" and errors[name].startswith("GetVersionError")):
                    errors[name] = formatted

    return successes, errors, non_json_stderr


async def run_nvchecker(
    nv_cfg: NvcheckerConfig,
    pkg_ids: list[str],
    *,
    command: str = "nvchecker",
    timeout: float = 120.0,
) -> dict[str, CheckResult]:
    """Execute nvchecker for a subset of packages in an isolated temporary directory."""
    unique_ids = list(dict.fromkeys(pkg_ids))
    if not unique_ids:
        return {}

    now = datetime.now(timezone.utc)
    valid_ids = [pkg_id for pkg_id in unique_ids if pkg_id in nv_cfg.entries]
    missing_from_cfg = {pkg_id for pkg_id in unique_ids if pkg_id not in nv_cfg.entries}

    if not valid_ids:
        return {
            pkg_id: CheckResult(
                pkg_id=pkg_id,
                ok=False,
                error="Package not found in nvchecker config",
                checked_at=now,
            )
            for pkg_id in unique_ids
        }

    valid_id_set = set(valid_ids)
    with tempfile.TemporaryDirectory(prefix="nvfeed_") as tmpdir:
        temp_dir = Path(tmpdir)
        temp_cfg, _oldver_path, newver_path = write_subset_nvchecker_config(
            nv_cfg,
            valid_ids,
            temp_dir,
        )

        resolved_cmd = _resolve_command(command)
        cmd = [resolved_cmd, "-c", str(temp_cfg), "--logger", "json"]
        logger.info(
            "Running nvchecker for %d package(s): %s",
            len(valid_ids),
            _summarize_ids(valid_ids),
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            err_msg = f"nvchecker command not found: {command}"
            logger.error("%s", err_msg)
            return {
                pkg_id: CheckResult(
                    pkg_id=pkg_id,
                    ok=False,
                    error=(
                        "Package not found in nvchecker config"
                        if pkg_id in missing_from_cfg
                        else err_msg
                    ),
                    checked_at=now,
                )
                for pkg_id in unique_ids
            }
        except OSError as exc:
            err_msg = f"Failed to execute nvchecker: {exc}"
            logger.error("%s", err_msg)
            return {
                pkg_id: CheckResult(
                    pkg_id=pkg_id,
                    ok=False,
                    error=(
                        "Package not found in nvchecker config"
                        if pkg_id in missing_from_cfg
                        else err_msg
                    ),
                    checked_at=now,
                )
                for pkg_id in unique_ids
            }

        timed_out = False
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            timed_out = True
            logger.error("nvchecker timed out after %.1fs", timeout)
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    proc.communicate(),
                    timeout=5.0,
                )
            except Exception:
                stdout_bytes, stderr_bytes = b"", b""

        stdout_text = stdout_bytes.decode("utf-8", errors="replace")
        stderr_text = stderr_bytes.decode("utf-8", errors="replace")

        if logger.isEnabledFor(logging.DEBUG):
            for stream_name, text in (("stdout", stdout_text), ("stderr", stderr_text)):
                for raw_line in text.splitlines():
                    if raw_line.strip():
                        logger.debug("nvchecker %s: %s", stream_name, raw_line)

        newver_outcomes = _parse_newver_file(newver_path, valid_id_set)
        log_successes, log_errors, non_json_stderr = _parse_log_streams(
            stdout_text,
            stderr_text,
            valid_id_set,
        )

        for line in non_json_stderr:
            logger.warning("nvchecker stderr: %s", line)

    checked_at = datetime.now(timezone.utc)
    parsed_any = bool(newver_outcomes or log_successes or log_errors)
    results: dict[str, CheckResult] = {}

    for pkg_id in unique_ids:
        if pkg_id in missing_from_cfg:
            results[pkg_id] = CheckResult(
                pkg_id=pkg_id,
                ok=False,
                error="Package not found in nvchecker config",
                checked_at=checked_at,
            )
            continue

        newver_entry = newver_outcomes.get(pkg_id)
        log_entry = log_successes.get(pkg_id)
        err_entry = log_errors.get(pkg_id)

        if err_entry is not None and newver_entry is None and log_entry is None:
            results[pkg_id] = CheckResult(
                pkg_id=pkg_id,
                ok=False,
                error=err_entry,
                checked_at=checked_at,
            )
            continue

        if newver_entry is not None or log_entry is not None:
            if err_entry is not None and newver_entry is None:
                results[pkg_id] = CheckResult(
                    pkg_id=pkg_id,
                    ok=False,
                    error=err_entry,
                    checked_at=checked_at,
                )
                continue

            version = (newver_entry.version if newver_entry else None) or (
                log_entry.version if log_entry else None
            )
            raw_version = (
                (log_entry.raw_version if log_entry and log_entry.raw_version else None)
                or (newver_entry.raw_version if newver_entry else None)
                or version
            )
            url = (newver_entry.url if newver_entry and newver_entry.url else None) or (
                log_entry.url if log_entry else None
            )
            extra: dict[str, Any] = {}
            if log_entry:
                extra.update(log_entry.extra)
            if newver_entry:
                extra.update(newver_entry.extra)

            results[pkg_id] = CheckResult(
                pkg_id=pkg_id,
                ok=True,
                version=version,
                raw_version=raw_version,
                url=url,
                extra=extra,
                checked_at=checked_at,
            )
            continue

        if timed_out:
            error_msg = f"nvchecker timed out after {timeout}s"
        elif proc.returncode not in (0, None) and not parsed_any and non_json_stderr:
            stderr_summary = " | ".join(non_json_stderr[-5:])
            error_msg = f"nvchecker exited with code {proc.returncode}: {stderr_summary}"
        else:
            error_msg = "No result returned by nvchecker"

        results[pkg_id] = CheckResult(
            pkg_id=pkg_id,
            ok=False,
            error=error_msg,
            checked_at=checked_at,
        )

    ok_count = sum(1 for res in results.values() if res.ok)
    fail_count = len(results) - ok_count
    for pkg_id, res in results.items():
        if not res.ok:
            logger.warning("nvchecker failed for '%s': %s", pkg_id, res.error)
    logger.info(
        "nvchecker finished (exit=%s): %d ok, %d failed",
        proc.returncode,
        ok_count,
        fail_count,
    )

    return results
