from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timezone
import logging
from pathlib import Path
import time

from nvfeed.db import Database, PruneResult
from nvfeed.models import CheckResult, MergedPackageConfig
from nvfeed.notifier import Notifier
from nvfeed.nvconfig import NvcheckerConfig, load_nvchecker_config, merge_configs
from nvfeed.runner import run_nvchecker
from nvfeed.settings import AppSettings, load_settings, parse_duration

logger = logging.getLogger(__name__)


def resolve_nvchecker_path(settings: AppSettings, settings_path: Path) -> Path:
    """Resolve the nvchecker config path without mutating user config."""
    cfg_path = settings.nvchecker.config_path
    if cfg_path.is_absolute():
        return cfg_path
    relative_to_settings = settings_path.parent / cfg_path
    if relative_to_settings.exists():
        return relative_to_settings
    return cfg_path


def _file_signature(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


class FeedScheduler:
    """Manages periodic nvchecker checks, hot-reloads, and notification dispatch."""

    def __init__(
        self,
        settings_path: Path,
        settings: AppSettings,
        nv_cfg: NvcheckerConfig,
        merged: dict[str, MergedPackageConfig],
        db: Database,
        notifier: Notifier | None = None,
        *,
        tick_interval: float = 15.0,
        on_reload: Callable[[AppSettings], None] | None = None,
    ) -> None:
        self.settings_path = Path(settings_path)
        self.settings = settings
        self.nv_cfg = nv_cfg
        self.merged = merged
        self.db = db
        self.notifier = notifier if notifier is not None else Notifier()
        self._tick_interval = tick_interval
        self._on_reload = on_reload

        self._lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._last_cleanup: float | None = None

        self._settings_sig = _file_signature(self.settings_path)
        self._nv_sig = _file_signature(self.nv_cfg.source_path)

    async def reload_if_changed(self, force: bool = False) -> bool:
        """Reload configuration if nvfeed.toml or nvchecker.toml changed on disk."""
        async with self._lock:
            current_settings_sig = _file_signature(self.settings_path)
            current_nv_path = self.nv_cfg.source_path
            current_nv_sig = _file_signature(current_nv_path)

            changed = (
                force
                or current_settings_sig != self._settings_sig
                or current_nv_sig != self._nv_sig
            )
            if not changed:
                return False

            try:
                new_settings = load_settings(self.settings_path)
                new_nv_path = resolve_nvchecker_path(new_settings, self.settings_path)
                new_nv_cfg = load_nvchecker_config(new_nv_path)
                new_merged, warnings = merge_configs(new_nv_cfg, new_settings)
            except Exception:
                logger.exception("Failed to reload configuration; keeping previous valid config")
                return False

            for warning in warnings:
                logger.warning("Config warning: %s", warning)

            await self.db.sync_packages(new_merged)

            self.settings = new_settings
            self.nv_cfg = new_nv_cfg
            self.merged = new_merged
            self._settings_sig = _file_signature(self.settings_path)
            self._nv_sig = _file_signature(new_nv_cfg.source_path)

            if self._on_reload is not None:
                try:
                    self._on_reload(new_settings)
                except Exception:
                    logger.exception("on_reload callback failed")

            logger.info("Configuration reloaded (%d packages)", len(new_merged))
            return True

    async def run_check(self, pkg_ids: list[str] | None = None) -> dict[str, CheckResult]:
        """Run nvchecker for specified or due packages, persist results, and notify."""
        async with self._lock:
            if pkg_ids is None:
                now = datetime.now(timezone.utc)
                target_ids = await self.db.get_due_package_ids(now)
            else:
                target_ids = list(dict.fromkeys(pkg_ids))

            if not target_ids:
                return {}

            results = await run_nvchecker(
                self.nv_cfg,
                target_ids,
                command=self.settings.nvchecker.command,
            )

            for pkg_id, result in results.items():
                pkg_cfg = self.merged.get(pkg_id)
                if pkg_cfg is None:
                    logger.warning("Skipping DB record for unknown package '%s'", pkg_id)
                    continue

                event, health_alert = await self.db.record_check_result(
                    result,
                    pkg_cfg,
                    notify_on_init=self.settings.defaults.notify_on_init,
                    failure_alert_threshold=self.settings.defaults.failure_alert_threshold,
                )

                if event is not None:
                    logger.info(
                        "Release detected for '%s': %s -> %s",
                        pkg_id,
                        event.old_version or "<none>",
                        event.new_version,
                    )
                    for group in pkg_cfg.notify_groups:
                        await self.db.enqueue_notification(
                            event_id=event.id,
                            pkg_id=pkg_id,
                            channel_group=group,
                            kind="release",
                        )

                if health_alert:
                    logger.error(
                        "Health alert triggered for '%s' (consecutive failures reached %d): %s",
                        pkg_id,
                        self.settings.defaults.failure_alert_threshold,
                        result.error,
                    )
                    await self.db.enqueue_notification(
                        event_id=None,
                        pkg_id=pkg_id,
                        channel_group="health",
                        kind="health",
                    )

            await self.notifier.dispatch_pending(self.db, self.settings)
            return results

    async def run_cleanup(self, *, vacuum: bool = False) -> PruneResult | None:
        """Prune expired historical rows according to database retention settings."""
        async with self._lock:
            retention = self.settings.database.retention
            if retention is None:
                return None

            retention_seconds = parse_duration(retention)
            result = await self.db.prune_history(
                retention_seconds=retention_seconds,
                max_retries=self.settings.notify.options.max_retries,
                vacuum=vacuum,
            )

            total_deleted = result.release_events_deleted + result.notification_logs_deleted
            if total_deleted > 0 or result.vacuumed:
                logger.info(
                    "Database cleanup pruned %d release event(s) and %d notification log(s) "
                    "(cutoff=%s, vacuumed=%s)",
                    result.release_events_deleted,
                    result.notification_logs_deleted,
                    result.cutoff.isoformat(),
                    result.vacuumed,
                )
            else:
                logger.debug(
                    "Database cleanup found no expired rows (cutoff=%s)",
                    result.cutoff.isoformat(),
                )
            return result

    async def _loop(self) -> None:
        last_reload_check = time.monotonic()
        while not self._stop_event.is_set():
            try:
                if self.settings.nvchecker.auto_reload:
                    try:
                        reload_every = parse_duration(self.settings.nvchecker.reload_interval)
                    except ValueError:
                        reload_every = 30
                    now_mono = time.monotonic()
                    if now_mono - last_reload_check >= reload_every:
                        last_reload_check = now_mono
                        await self.reload_if_changed()

                results = await self.run_check(None)
                if not results:
                    await self.notifier.dispatch_pending(self.db, self.settings)

                if self.settings.database.retention is not None:
                    try:
                        cleanup_every = parse_duration(self.settings.database.cleanup_interval)
                    except ValueError:
                        cleanup_every = 86400
                    now_mono = time.monotonic()
                    if (
                        self._last_cleanup is None
                        or now_mono - self._last_cleanup >= cleanup_every
                    ):
                        self._last_cleanup = now_mono
                        await self.run_cleanup()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unhandled error in FeedScheduler loop")

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._tick_interval)
            except asyncio.TimeoutError:
                pass

    async def start(self) -> None:
        """Start the background scheduler loop."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="nvfeed-scheduler")

    async def stop(self) -> None:
        """Stop the background scheduler loop and wait for clean exit."""
        self._stop_event.set()
        if self._task is not None:
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            finally:
                self._task = None
