"""Async SQLite persistence layer for nvfeed."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import aiosqlite

from nvfeed.models import (
    CheckResult,
    MergedPackageConfig,
    NotificationLog,
    PackageRecord,
    ReleaseEvent,
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS packages (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source TEXT NOT NULL,
    homepage TEXT,
    tags_json TEXT NOT NULL DEFAULT '[]',
    interval_seconds INTEGER NOT NULL,
    version TEXT,
    raw_version TEXT,
    url TEXT,
    extra_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'ok', 'stale', 'error')),
    updated_at TEXT,
    checked_at TEXT,
    next_check_at TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);

CREATE INDEX IF NOT EXISTS idx_packages_status
    ON packages(status);
CREATE INDEX IF NOT EXISTS idx_packages_next_check_at
    ON packages(next_check_at);

CREATE TABLE IF NOT EXISTS release_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pkg_id TEXT NOT NULL,
    pkg_name TEXT NOT NULL,
    old_version TEXT,
    new_version TEXT NOT NULL,
    url TEXT,
    detected_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_release_events_pkg_id
    ON release_events(pkg_id);
CREATE INDEX IF NOT EXISTS idx_release_events_detected_at
    ON release_events(detected_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS notification_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER,
    pkg_id TEXT NOT NULL,
    channel_group TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('release', 'health')),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'sent', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL,
    sent_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_notification_event_group_kind
    ON notification_logs(event_id, channel_group, kind)
    WHERE event_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_notification_logs_status
    ON notification_logs(status, attempts, created_at);
"""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_dt(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _dt_to_str(dt: datetime) -> str:
    return _normalize_dt(dt).isoformat(timespec="microseconds")


def _str_to_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    return _normalize_dt(parsed)


def _row_to_package(row: aiosqlite.Row) -> PackageRecord:
    return PackageRecord(
        id=row["id"],
        name=row["name"],
        source=row["source"],
        homepage=row["homepage"],
        tags=json.loads(row["tags_json"]),
        version=row["version"],
        raw_version=row["raw_version"],
        url=row["url"],
        extra=json.loads(row["extra_json"]),
        status=row["status"],
        updated_at=_str_to_dt(row["updated_at"]),
        checked_at=_str_to_dt(row["checked_at"]),
        next_check_at=_str_to_dt(row["next_check_at"]),
        consecutive_failures=int(row["consecutive_failures"]),
        last_error=row["last_error"],
    )


def _row_to_release_event(row: aiosqlite.Row) -> ReleaseEvent:
    detected_at = _str_to_dt(row["detected_at"])
    assert detected_at is not None
    tags_raw = row["tags_json"] if "tags_json" in row.keys() else None
    tags = json.loads(tags_raw) if tags_raw else []
    return ReleaseEvent(
        id=int(row["id"]),
        pkg_id=row["pkg_id"],
        pkg_name=row["pkg_name"],
        tags=tags,
        old_version=row["old_version"],
        new_version=row["new_version"],
        url=row["url"],
        detected_at=detected_at,
    )


def _row_to_notification_log(row: aiosqlite.Row) -> NotificationLog:
    created_at = _str_to_dt(row["created_at"])
    assert created_at is not None
    return NotificationLog(
        id=int(row["id"]),
        event_id=int(row["event_id"]) if row["event_id"] is not None else None,
        pkg_id=row["pkg_id"],
        channel_group=row["channel_group"],
        kind=row["kind"],
        status=row["status"],
        attempts=int(row["attempts"]),
        last_error=row["last_error"],
        created_at=created_at,
        sent_at=_str_to_dt(row["sent_at"]),
    )


@dataclass(frozen=True)
class PruneResult:
    """Summary of a database history pruning run."""

    release_events_deleted: int
    notification_logs_deleted: int
    cutoff: datetime
    vacuumed: bool


class Database:
    """Async SQLite storage backend for packages, release events, and notifications."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not initialized; call await db.init() first")
        return self._conn

    async def init(self) -> None:
        """Open the SQLite database, configure pragmas, and ensure schema exists."""
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA busy_timeout=5000;")
        await self._conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA journal_size_limit=67108864;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._conn.executescript(_SCHEMA_SQL)
        await self._migrate_schema()
        await self._conn.commit()

    async def _migrate_schema(self) -> None:
        """Apply idempotent migrations for existing SQLite databases."""
        conn = self._require_conn()

        cur = await conn.execute("PRAGMA table_info(packages)")
        pkg_columns = {row["name"] for row in await cur.fetchall()}
        if "category" in pkg_columns:
            await conn.execute("DROP INDEX IF EXISTS idx_packages_category")
            await conn.execute("ALTER TABLE packages DROP COLUMN category")

        cur = await conn.execute("PRAGMA table_info(release_events)")
        event_columns = {row["name"] for row in await cur.fetchall()}
        if "category" in event_columns:
            await conn.execute("DROP INDEX IF EXISTS idx_release_events_category")
            await conn.execute("ALTER TABLE release_events DROP COLUMN category")

    async def close(self) -> None:
        """Close the SQLite connection if open."""
        async with self._lock:
            if self._conn is not None:
                await self._conn.close()
                self._conn = None

    async def sync_packages(self, configs: dict[str, MergedPackageConfig]) -> None:
        """Sync package definitions without clobbering versions, status, or schedules."""
        async with self._lock:
            conn = self._require_conn()
            now_str = _dt_to_str(_utcnow())

            cur = await conn.execute("SELECT id FROM packages")
            existing_ids = {row["id"] for row in await cur.fetchall()}
            target_ids = set(configs.keys())

            removed_ids = sorted(existing_ids - target_ids)
            if removed_ids:
                await conn.executemany(
                    "DELETE FROM packages WHERE id = ?",
                    [(pkg_id,) for pkg_id in removed_ids],
                )

            to_insert = []
            to_update = []
            for pkg_id, cfg in configs.items():
                tags_json = json.dumps(cfg.tags)
                if pkg_id not in existing_ids:
                    to_insert.append(
                        (
                            cfg.id,
                            cfg.name,
                            cfg.source,
                            cfg.homepage,
                            tags_json,
                            cfg.interval_seconds,
                            now_str,
                        )
                    )
                else:
                    to_update.append(
                        (
                            cfg.name,
                            cfg.source,
                            cfg.homepage,
                            tags_json,
                            cfg.interval_seconds,
                            cfg.id,
                        )
                    )

            if to_insert:
                await conn.executemany(
                    """
                    INSERT INTO packages (
                        id, name, source, homepage, tags_json,
                        interval_seconds, status, next_check_at, consecutive_failures
                    ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, 0)
                    """,
                    to_insert,
                )

            if to_update:
                await conn.executemany(
                    """
                    UPDATE packages
                    SET name = ?, source = ?, homepage = ?,
                        tags_json = ?, interval_seconds = ?
                    WHERE id = ?
                    """,
                    to_update,
                )

            await conn.commit()

    async def get_due_package_ids(self, now: datetime, limit: int = 100) -> list[str]:
        """Return up to limit package IDs whose next_check_at is due at now."""
        if limit <= 0:
            return []
        async with self._lock:
            conn = self._require_conn()
            now_str = _dt_to_str(now)
            cur = await conn.execute(
                """
                SELECT id
                FROM packages
                WHERE next_check_at IS NULL OR next_check_at <= ?
                ORDER BY COALESCE(next_check_at, '') ASC, id ASC
                LIMIT ?
                """,
                (now_str, limit),
            )
            rows = await cur.fetchall()
            return [str(row["id"]) for row in rows]

    async def record_check_result(
        self,
        result: CheckResult,
        pkg_cfg: MergedPackageConfig,
        *,
        notify_on_init: bool,
        failure_alert_threshold: int,
    ) -> tuple[ReleaseEvent | None, bool]:
        """Persist a check outcome and return (release_event, health_alert_triggered)."""
        async with self._lock:
            conn = self._require_conn()
            cur = await conn.execute(
                "SELECT * FROM packages WHERE id = ?",
                (result.pkg_id,),
            )
            row = await cur.fetchone()
            if row is None:
                raise KeyError(f"Package '{result.pkg_id}' not found in database")

            checked_at_utc = _normalize_dt(result.checked_at)
            checked_at_str = _dt_to_str(checked_at_utc)

            if not result.ok:
                new_failures = int(row["consecutive_failures"]) + 1
                new_status = (
                    "error" if new_failures >= failure_alert_threshold else "stale"
                )
                backoff_seconds = min(
                    pkg_cfg.interval_seconds,
                    300 * (2 ** min(new_failures - 1, 20)),
                )
                next_check_str = _dt_to_str(
                    checked_at_utc + timedelta(seconds=backoff_seconds)
                )
                await conn.execute(
                    """
                    UPDATE packages
                    SET status = ?,
                        checked_at = ?,
                        next_check_at = ?,
                        consecutive_failures = ?,
                        last_error = ?
                    WHERE id = ?
                    """,
                    (
                        new_status,
                        checked_at_str,
                        next_check_str,
                        new_failures,
                        result.error,
                        result.pkg_id,
                    ),
                )
                await conn.commit()
                return None, (new_failures == failure_alert_threshold)

            next_check_str = _dt_to_str(
                checked_at_utc + timedelta(seconds=pkg_cfg.interval_seconds)
            )
            old_version: str | None = row["version"]

            if result.version is not None and result.version != old_version:
                extra_json = json.dumps(result.extra)
                await conn.execute(
                    """
                    UPDATE packages
                    SET version = ?,
                        raw_version = ?,
                        url = ?,
                        extra_json = ?,
                        status = 'ok',
                        updated_at = ?,
                        checked_at = ?,
                        next_check_at = ?,
                        consecutive_failures = 0,
                        last_error = NULL
                    WHERE id = ?
                    """,
                    (
                        result.version,
                        result.raw_version,
                        result.url,
                        extra_json,
                        checked_at_str,
                        checked_at_str,
                        next_check_str,
                        result.pkg_id,
                    ),
                )

                event: ReleaseEvent | None = None
                if old_version is not None or notify_on_init:
                    ev_cur = await conn.execute(
                        """
                        INSERT INTO release_events (
                            pkg_id, pkg_name, old_version,
                            new_version, url, detected_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            pkg_cfg.id,
                            pkg_cfg.name,
                            old_version,
                            result.version,
                            result.url,
                            checked_at_str,
                        ),
                    )
                    assert ev_cur.lastrowid is not None
                    event = ReleaseEvent(
                        id=int(ev_cur.lastrowid),
                        pkg_id=pkg_cfg.id,
                        pkg_name=pkg_cfg.name,
                        tags=list(pkg_cfg.tags),
                        old_version=old_version,
                        new_version=result.version,
                        url=result.url,
                        detected_at=checked_at_utc,
                    )

                await conn.commit()
                return event, False

            await conn.execute(
                """
                UPDATE packages
                SET status = 'ok',
                    checked_at = ?,
                    next_check_at = ?,
                    consecutive_failures = 0,
                    last_error = NULL
                WHERE id = ?
                """,
                (checked_at_str, next_check_str, result.pkg_id),
            )
            await conn.commit()
            return None, False

    async def list_packages(
        self,
        *,
        ids: list[str] | None = None,
        tag: str | None = None,
        status: str | None = None,
    ) -> list[PackageRecord]:
        """List stored package records with optional filters."""
        if ids is not None and len(ids) == 0:
            return []

        clauses: list[str] = []
        params: list[Any] = []
        if ids is not None:
            placeholders = ", ".join("?" for _ in ids)
            clauses.append(f"id IN ({placeholders})")
            params.extend(ids)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM packages {where_sql} ORDER BY id ASC"

        async with self._lock:
            conn = self._require_conn()
            cur = await conn.execute(sql, params)
            rows = await cur.fetchall()

        records = [_row_to_package(row) for row in rows]
        if tag is not None:
            records = [rec for rec in records if tag in rec.tags]
        return records

    async def get_package(self, pkg_id: str) -> PackageRecord | None:
        """Fetch a single package record by ID, or None if not found."""
        async with self._lock:
            conn = self._require_conn()
            cur = await conn.execute(
                "SELECT * FROM packages WHERE id = ?",
                (pkg_id,),
            )
            row = await cur.fetchone()
            return _row_to_package(row) if row is not None else None

    async def list_release_events(
        self,
        *,
        limit: int = 50,
        ids: list[str] | None = None,
        pkg_ids: list[str] | None = None,
        tag: str | None = None,
        since: datetime | None = None,
    ) -> list[ReleaseEvent]:
        """List recent release events ordered newest-first."""
        if limit <= 0:
            return []

        effective_ids: list[str] | None
        if ids is not None and pkg_ids is not None:
            id_set = set(ids)
            effective_ids = [pid for pid in pkg_ids if pid in id_set]
        elif ids is not None:
            effective_ids = ids
        else:
            effective_ids = pkg_ids

        if effective_ids is not None and len(effective_ids) == 0:
            return []

        clauses: list[str] = []
        params: list[Any] = []
        if effective_ids is not None:
            placeholders = ", ".join("?" for _ in effective_ids)
            clauses.append(f"r.pkg_id IN ({placeholders})")
            params.extend(effective_ids)
        if tag is not None:
            clauses.append(
                "EXISTS ("
                "SELECT 1 FROM json_each(COALESCE(p.tags_json, '[]')) "
                "WHERE json_each.type = 'text' AND json_each.value = ?"
                ")"
            )
            params.append(tag)
        if since is not None:
            clauses.append("r.detected_at >= ?")
            params.append(_dt_to_str(since))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            "SELECT r.id, r.pkg_id, r.pkg_name, r.old_version, r.new_version, "
            "r.url, r.detected_at, COALESCE(p.tags_json, '[]') AS tags_json "
            "FROM release_events r "
            "LEFT JOIN packages p ON p.id = r.pkg_id "
            f"{where_sql} "
            "ORDER BY r.detected_at DESC, r.id DESC LIMIT ?"
        )
        params.append(limit)

        async with self._lock:
            conn = self._require_conn()
            cur = await conn.execute(sql, params)
            rows = await cur.fetchall()
            return [_row_to_release_event(row) for row in rows]

    async def list_tags(self) -> list[str]:
        """Return sorted unique tags across all packages."""
        async with self._lock:
            conn = self._require_conn()
            cur = await conn.execute("SELECT tags_json FROM packages")
            rows = await cur.fetchall()

        tags: set[str] = set()
        for row in rows:
            for item in json.loads(row["tags_json"]):
                if isinstance(item, str) and item:
                    tags.add(item)
        return sorted(tags)

    async def get_stats(self) -> dict[str, Any]:
        """Return aggregate status counts and latest check/update timestamps."""
        async with self._lock:
            conn = self._require_conn()
            cur = await conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    COALESCE(SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END), 0) AS ok,
                    COALESCE(SUM(CASE WHEN status = 'stale' THEN 1 ELSE 0 END), 0) AS stale,
                    COALESCE(SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END), 0) AS error,
                    COALESCE(SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END), 0) AS pending,
                    MAX(checked_at) AS last_checked_at,
                    MAX(updated_at) AS last_updated_at
                FROM packages
                """
            )
            row = await cur.fetchone()
            assert row is not None
            return {
                "total": int(row["total"]),
                "ok": int(row["ok"]),
                "stale": int(row["stale"]),
                "error": int(row["error"]),
                "pending": int(row["pending"]),
                "last_checked_at": _str_to_dt(row["last_checked_at"]),
                "last_updated_at": _str_to_dt(row["last_updated_at"]),
            }

    async def enqueue_notification(
        self,
        *,
        event_id: int | None,
        pkg_id: str,
        channel_group: str,
        kind: Literal["release", "health"],
    ) -> int | None:
        """Queue a notification idempotently when event_id is provided."""
        async with self._lock:
            conn = self._require_conn()
            now_str = _dt_to_str(_utcnow())
            cur = await conn.execute(
                """
                INSERT INTO notification_logs (
                    event_id, pkg_id, channel_group, kind,
                    status, attempts, created_at
                ) VALUES (?, ?, ?, ?, 'pending', 0, ?)
                ON CONFLICT(event_id, channel_group, kind)
                    WHERE event_id IS NOT NULL DO NOTHING
                """,
                (event_id, pkg_id, channel_group, kind, now_str),
            )
            await conn.commit()
            if cur.rowcount == 0:
                return None
            assert cur.lastrowid is not None
            return int(cur.lastrowid)

    async def list_pending_notifications(
        self, max_retries: int = 3
    ) -> list[NotificationLog]:
        """List pending or failed notifications eligible for retry."""
        if max_retries <= 0:
            return []
        async with self._lock:
            conn = self._require_conn()
            cur = await conn.execute(
                """
                SELECT * FROM notification_logs
                WHERE status IN ('pending', 'failed') AND attempts < ?
                ORDER BY created_at ASC, id ASC
                """,
                (max_retries,),
            )
            rows = await cur.fetchall()
            return [_row_to_notification_log(row) for row in rows]

    async def get_release_event(self, event_id: int) -> ReleaseEvent | None:
        """Fetch a single release event by ID, or None if not found."""
        async with self._lock:
            conn = self._require_conn()
            cur = await conn.execute(
                """
                SELECT r.id, r.pkg_id, r.pkg_name, r.old_version, r.new_version,
                       r.url, r.detected_at, COALESCE(p.tags_json, '[]') AS tags_json
                FROM release_events r
                LEFT JOIN packages p ON p.id = r.pkg_id
                WHERE r.id = ?
                """,
                (event_id,),
            )
            row = await cur.fetchone()
            return _row_to_release_event(row) if row is not None else None

    async def mark_notification_result(
        self,
        log_id: int,
        *,
        sent: bool,
        error: str | None = None,
    ) -> None:
        """Record the delivery outcome for a queued notification."""
        async with self._lock:
            conn = self._require_conn()
            if sent:
                sent_at_str = _dt_to_str(_utcnow())
                await conn.execute(
                    """
                    UPDATE notification_logs
                    SET status = 'sent',
                        attempts = attempts + 1,
                        last_error = NULL,
                        sent_at = ?
                    WHERE id = ?
                    """,
                    (sent_at_str, log_id),
                )
            else:
                await conn.execute(
                    """
                    UPDATE notification_logs
                    SET status = 'failed',
                        attempts = attempts + 1,
                        last_error = ?
                    WHERE id = ?
                    """,
                    (error, log_id),
                )
            await conn.commit()

    async def vacuum(self) -> None:
        """Rebuild the database with incremental auto-vacuum and truncate WAL."""
        async with self._lock:
            conn = self._require_conn()
            await conn.commit()
            await conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            await conn.execute("VACUUM;")
            async with conn.execute("PRAGMA wal_checkpoint(TRUNCATE);") as cur:
                await cur.fetchall()

    async def prune_history(
        self,
        *,
        retention_seconds: int,
        max_retries: int = 3,
        now: datetime | None = None,
        vacuum: bool = False,
    ) -> PruneResult:
        """Delete expired release events and terminal notification logs and reclaim space."""
        if retention_seconds <= 0:
            raise ValueError(
                f"retention_seconds must be positive, got {retention_seconds}"
            )
        if max_retries < 1:
            raise ValueError(f"max_retries must be >= 1, got {max_retries}")

        reference = _normalize_dt(now if now is not None else _utcnow())
        cutoff = reference - timedelta(seconds=retention_seconds)
        cutoff_str = _dt_to_str(cutoff)

        async with self._lock:
            conn = self._require_conn()
            async with conn.execute(
                """
                DELETE FROM release_events
                WHERE detected_at < ?
                  AND NOT EXISTS (
                      SELECT 1
                      FROM notification_logs nl
                      WHERE nl.event_id = release_events.id
                        AND nl.status IN ('pending', 'failed')
                        AND nl.attempts < ?
                  )
                """,
                (cutoff_str, max_retries),
            ) as cur_events:
                release_events_deleted = max(cur_events.rowcount, 0)

            async with conn.execute(
                """
                DELETE FROM notification_logs
                WHERE (status = 'sent' AND COALESCE(sent_at, created_at) < ?)
                   OR (status = 'failed' AND attempts >= ? AND created_at < ?)
                """,
                (cutoff_str, max_retries, cutoff_str),
            ) as cur_logs:
                notification_logs_deleted = max(cur_logs.rowcount, 0)

            await conn.commit()

            if vacuum:
                await conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
                await conn.execute("VACUUM;")
                async with conn.execute("PRAGMA wal_checkpoint(TRUNCATE);") as cur:
                    await cur.fetchall()
            elif (release_events_deleted + notification_logs_deleted) > 0:
                async with conn.execute("PRAGMA incremental_vacuum;") as cur:
                    await cur.fetchall()
                async with conn.execute("PRAGMA wal_checkpoint(TRUNCATE);") as cur:
                    await cur.fetchall()

            return PruneResult(
                release_events_deleted=release_events_deleted,
                notification_logs_deleted=notification_logs_deleted,
                cutoff=cutoff,
                vacuumed=vacuum,
            )
