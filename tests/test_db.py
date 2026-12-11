"""Unit tests for nvfeed async SQLite database storage layer."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import aiosqlite
import pytest

from nvfeed.db import Database
from nvfeed.models import CheckResult, MergedPackageConfig


def _pkg_cfg(
    pkg_id: str = "vscode",
    *,
    name: str = "Visual Studio Code",
    source: str = "github",
    homepage: str | None = "https://code.visualstudio.com/",
    tags: list[str] | None = None,
    interval_seconds: int = 3600,
    notify_groups: list[str] | None = None,
) -> MergedPackageConfig:
    return MergedPackageConfig(
        id=pkg_id,
        name=name,
        source=source,
        homepage=homepage,
        tags=tags if tags is not None else ["editor"],
        interval_seconds=interval_seconds,
        notify_groups=notify_groups if notify_groups is not None else ["default"],
    )


async def test_init_creates_parent_dirs_wal_and_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "nested" / "dir" / "nvfeed.db"
    db = Database(db_path)
    await db.init()
    try:
        assert db_path.exists()
        assert db._conn is not None
        cur = await db._conn.execute("PRAGMA journal_mode;")
        row = await cur.fetchone()
        assert row is not None and str(row[0]).lower() == "wal"

        cur_timeout = await db._conn.execute("PRAGMA busy_timeout;")
        timeout_row = await cur_timeout.fetchone()
        assert timeout_row is not None and int(timeout_row[0]) == 5000

        cur_tables = await db._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
        tables = {r[0] for r in await cur_tables.fetchall()}
        assert {"packages", "release_events", "notification_logs"}.issubset(tables)
    finally:
        await db.close()


async def test_sync_packages_preserves_state_and_removes_deleted(tmp_path: Path) -> None:
    db = Database(tmp_path / "nvfeed.db")
    await db.init()
    try:
        cfg_vsc = _pkg_cfg("vscode")
        cfg_uv = _pkg_cfg("uv", name="uv", source="pypi", tags=["python"])
        await db.sync_packages({"vscode": cfg_vsc, "uv": cfg_uv})

        t0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        await db.record_check_result(
            CheckResult(
                pkg_id="vscode",
                ok=True,
                version="1.96.2",
                raw_version="1.96.2",
                url="https://example.com/1.96.2",
                checked_at=t0,
            ),
            cfg_vsc,
            notify_on_init=False,
            failure_alert_threshold=3,
        )

        # Update metadata on vscode and delete uv, add caddy
        cfg_vsc_updated = _pkg_cfg(
            "vscode",
            name="VS Code",
            tags=["editor", "ide"],
            interval_seconds=7200,
        )
        cfg_caddy = _pkg_cfg("caddy", name="Caddy", tags=["web"])
        await db.sync_packages({"vscode": cfg_vsc_updated, "caddy": cfg_caddy})

        vsc = await db.get_package("vscode")
        assert vsc is not None
        assert vsc.name == "VS Code"
        assert vsc.tags == ["editor", "ide"]
        # Version, status, and schedule must NOT be clobbered
        assert vsc.version == "1.96.2"
        assert vsc.status == "ok"
        assert vsc.checked_at == t0
        assert vsc.next_check_at == t0 + timedelta(seconds=3600)

        assert await db.get_package("uv") is None
        caddy = await db.get_package("caddy")
        assert caddy is not None
        assert caddy.status == "pending"
        assert caddy.next_check_at is not None
    finally:
        await db.close()


async def test_get_due_package_ids_ordering_and_limit(tmp_path: Path) -> None:
    db = Database(tmp_path / "nvfeed.db")
    await db.init()
    try:
        cfgs = {
            "a": _pkg_cfg("a", interval_seconds=600),
            "b": _pkg_cfg("b", interval_seconds=600),
            "c": _pkg_cfg("c", interval_seconds=600),
        }
        await db.sync_packages(cfgs)

        t0 = datetime.now(timezone.utc)
        # Check 'a' and 'b' at different times so 'b' is due earlier than 'a', while 'c' stays pending (next_check_at ~= t0)
        await db.record_check_result(
            CheckResult(pkg_id="a", ok=True, version="1.0", checked_at=t0 + timedelta(seconds=100)),
            cfgs["a"],
            notify_on_init=False,
            failure_alert_threshold=3,
        )
        await db.record_check_result(
            CheckResult(pkg_id="b", ok=True, version="1.0", checked_at=t0 + timedelta(seconds=10)),
            cfgs["b"],
            notify_on_init=False,
            failure_alert_threshold=3,
        )

        # At t0 + 620, 'c' and 'b' are due; 'a' is due at t0 + 700
        due = await db.get_due_package_ids(t0 + timedelta(seconds=620), limit=10)
        assert due == ["c", "b"]

        due_limited = await db.get_due_package_ids(t0 + timedelta(seconds=800), limit=2)
        assert due_limited == ["c", "b"]

        due_all = await db.get_due_package_ids(t0 + timedelta(seconds=800), limit=10)
        assert due_all == ["c", "b", "a"]
    finally:
        await db.close()


async def test_record_check_result_release_events_and_stale_protection(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "nvfeed.db")
    await db.init()
    try:
        cfg_silent_init = _pkg_cfg("pkg1", interval_seconds=3600)
        cfg_notify_init = _pkg_cfg("pkg2", interval_seconds=3600)
        await db.sync_packages({"pkg1": cfg_silent_init, "pkg2": cfg_notify_init})

        t0 = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)

        # Initial check: notify_on_init=False emits no ReleaseEvent
        ev1, alert1 = await db.record_check_result(
            CheckResult(
                pkg_id="pkg1",
                ok=True,
                version="1.0.0",
                raw_version="v1.0.0",
                url="https://example.com/v1.0.0",
                extra={"gitref": "refs/tags/v1.0.0"},
                checked_at=t0,
            ),
            cfg_silent_init,
            notify_on_init=False,
            failure_alert_threshold=3,
        )
        assert ev1 is None and alert1 is False

        # Initial check: notify_on_init=True emits ReleaseEvent with old_version=None
        ev2, alert2 = await db.record_check_result(
            CheckResult(
                pkg_id="pkg2",
                ok=True,
                version="2.0.0",
                raw_version="2.0.0",
                checked_at=t0,
            ),
            cfg_notify_init,
            notify_on_init=True,
            failure_alert_threshold=3,
        )
        assert ev2 is not None and alert2 is False
        assert ev2.old_version is None
        assert ev2.new_version == "2.0.0"

        # Same version check -> no release event, updated_at preserved
        t1 = t0 + timedelta(hours=1)
        ev_same, alert_same = await db.record_check_result(
            CheckResult(pkg_id="pkg1", ok=True, version="1.0.0", checked_at=t1),
            cfg_silent_init,
            notify_on_init=False,
            failure_alert_threshold=3,
        )
        assert ev_same is None and alert_same is False
        rec1 = await db.get_package("pkg1")
        assert rec1 is not None
        assert rec1.updated_at == t0
        assert rec1.checked_at == t1

        # Failures: stale -> stale -> error (alert on exact threshold=3), version NEVER overwritten
        t_f1 = t1 + timedelta(hours=1)
        ev_f1, alert_f1 = await db.record_check_result(
            CheckResult(pkg_id="pkg1", ok=False, error="timeout", checked_at=t_f1),
            cfg_silent_init,
            notify_on_init=False,
            failure_alert_threshold=3,
        )
        assert ev_f1 is None and alert_f1 is False
        rec_f1 = await db.get_package("pkg1")
        assert rec_f1 is not None
        assert rec_f1.status == "stale"
        assert rec_f1.consecutive_failures == 1
        assert rec_f1.version == "1.0.0"
        assert rec_f1.raw_version == "v1.0.0"
        assert rec_f1.url == "https://example.com/v1.0.0"
        assert rec_f1.next_check_at == t_f1 + timedelta(seconds=300)  # 5m

        t_f2 = t_f1 + timedelta(minutes=5)
        _, alert_f2 = await db.record_check_result(
            CheckResult(pkg_id="pkg1", ok=False, error="502", checked_at=t_f2),
            cfg_silent_init,
            notify_on_init=False,
            failure_alert_threshold=3,
        )
        assert alert_f2 is False
        rec_f2 = await db.get_package("pkg1")
        assert rec_f2 is not None
        assert rec_f2.status == "stale"
        assert rec_f2.consecutive_failures == 2
        assert rec_f2.next_check_at == t_f2 + timedelta(seconds=600)  # 10m

        t_f3 = t_f2 + timedelta(minutes=10)
        _, alert_f3 = await db.record_check_result(
            CheckResult(pkg_id="pkg1", ok=False, error="503", checked_at=t_f3),
            cfg_silent_init,
            notify_on_init=False,
            failure_alert_threshold=3,
        )
        assert alert_f3 is True
        rec_f3 = await db.get_package("pkg1")
        assert rec_f3 is not None
        assert rec_f3.status == "error"
        assert rec_f3.consecutive_failures == 3
        assert rec_f3.next_check_at == t_f3 + timedelta(seconds=1200)  # 20m

        # 4th failure does NOT re-trigger alert, and backoff caps at interval_seconds (3600)
        t_f4 = t_f3 + timedelta(minutes=20)
        _, alert_f4 = await db.record_check_result(
            CheckResult(pkg_id="pkg1", ok=False, error="503", checked_at=t_f4),
            cfg_silent_init,
            notify_on_init=False,
            failure_alert_threshold=3,
        )
        assert alert_f4 is False
        rec_f4 = await db.get_package("pkg1")
        assert rec_f4 is not None
        assert rec_f4.consecutive_failures == 4
        assert rec_f4.next_check_at == t_f4 + timedelta(seconds=2400)  # 40m

        t_f5 = t_f4 + timedelta(minutes=40)
        await db.record_check_result(
            CheckResult(pkg_id="pkg1", ok=False, error="503", checked_at=t_f5),
            cfg_silent_init,
            notify_on_init=False,
            failure_alert_threshold=3,
        )
        rec_f5 = await db.get_package("pkg1")
        assert rec_f5 is not None
        assert rec_f5.next_check_at == t_f5 + timedelta(seconds=3600)  # capped at 1h

        # Upgrade from 1.0.0 -> 1.1.0 resets failures and emits release event
        t_up = t_f5 + timedelta(hours=1)
        ev_up, alert_up = await db.record_check_result(
            CheckResult(
                pkg_id="pkg1",
                ok=True,
                version="1.1.0",
                raw_version="v1.1.0",
                url="https://example.com/v1.1.0",
                checked_at=t_up,
            ),
            cfg_silent_init,
            notify_on_init=False,
            failure_alert_threshold=3,
        )
        assert ev_up is not None and alert_up is False
        assert ev_up.old_version == "1.0.0"
        assert ev_up.new_version == "1.1.0"
        rec_up = await db.get_package("pkg1")
        assert rec_up is not None
        assert rec_up.status == "ok"
        assert rec_up.consecutive_failures == 0
        assert rec_up.last_error is None
        assert rec_up.updated_at == t_up
    finally:
        await db.close()


async def test_queries_stats_and_notifications_idempotency(tmp_path: Path) -> None:
    db = Database(tmp_path / "nvfeed.db")
    await db.init()
    try:
        empty_stats = await db.get_stats()
        assert empty_stats == {
            "total": 0,
            "ok": 0,
            "stale": 0,
            "error": 0,
            "pending": 0,
            "last_checked_at": None,
            "last_updated_at": None,
        }

        cfgs = {
            "a": _pkg_cfg("a", tags=["python", "cli"]),
            "b": _pkg_cfg("b", tags=["py"]),
            "c": _pkg_cfg("c", tags=["c", "editor"]),
        }
        await db.sync_packages(cfgs)

        t0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
        ev_a, _ = await db.record_check_result(
            CheckResult(pkg_id="a", ok=True, version="1.0", checked_at=t0),
            cfgs["a"],
            notify_on_init=True,
            failure_alert_threshold=2,
        )
        assert ev_a is not None
        assert ev_a.tags == ["python", "cli"]
        ev_c, _ = await db.record_check_result(
            CheckResult(pkg_id="c", ok=True, version="2.0", checked_at=t0 + timedelta(seconds=30)),
            cfgs["c"],
            notify_on_init=True,
            failure_alert_threshold=2,
        )
        assert ev_c is not None
        assert ev_c.tags == ["c", "editor"]
        await db.record_check_result(
            CheckResult(pkg_id="b", ok=False, error="err", checked_at=t0 + timedelta(minutes=1)),
            cfgs["b"],
            notify_on_init=True,
            failure_alert_threshold=2,
        )

        # Package filtering
        assert [p.id for p in await db.list_packages(ids=[])] == []
        assert [p.id for p in await db.list_packages(ids=["c", "a"])] == ["a", "c"]
        assert [p.id for p in await db.list_packages(tag="py")] == ["b"]  # no false match on "python"
        assert [p.id for p in await db.list_packages(tag="c")] == ["c"]  # no false match on "cli"
        assert [p.id for p in await db.list_packages(status="stale")] == ["b"]
        assert await db.list_tags() == ["c", "cli", "editor", "py", "python"]

        stats = await db.get_stats()
        assert stats["total"] == 3
        assert stats["ok"] == 2
        assert stats["stale"] == 1
        assert stats["error"] == 0
        assert stats["pending"] == 0
        assert stats["last_checked_at"] == t0 + timedelta(minutes=1)
        assert stats["last_updated_at"] == t0 + timedelta(seconds=30)

        # Release events query with exact tag matching
        fetched_ev = await db.get_release_event(ev_a.id)
        assert fetched_ev == ev_a
        assert await db.get_release_event(99999) is None
        assert await db.list_release_events(pkg_ids=[]) == []
        assert [e.id for e in await db.list_release_events(tag="cli")] == [ev_a.id]
        assert [e.id for e in await db.list_release_events(tag="c")] == [ev_c.id]  # does not match "cli"
        assert await db.list_release_events(tag="py") == []  # does not match "python"
        assert [e.id for e in await db.list_release_events(since=t0)] == [ev_c.id, ev_a.id]
        assert await db.list_release_events(since=t0 + timedelta(seconds=31)) == []

        # Notification idempotency & retry lifecycle
        log_id_1 = await db.enqueue_notification(
            event_id=ev_a.id,
            pkg_id="a",
            channel_group="default",
            kind="release",
        )
        assert log_id_1 is not None
        dup_id = await db.enqueue_notification(
            event_id=ev_a.id,
            pkg_id="a",
            channel_group="default",
            kind="release",
        )
        assert dup_id is None

        log_id_2 = await db.enqueue_notification(
            event_id=ev_a.id,
            pkg_id="a",
            channel_group="ops",
            kind="release",
        )
        assert log_id_2 is not None and log_id_2 != log_id_1

        health_1 = await db.enqueue_notification(
            event_id=None, pkg_id="b", channel_group="health", kind="health"
        )
        health_2 = await db.enqueue_notification(
            event_id=None, pkg_id="b", channel_group="health", kind="health"
        )
        assert health_1 is not None and health_2 is not None and health_1 != health_2

        pending = await db.list_pending_notifications(max_retries=3)
        assert [n.id for n in pending] == [log_id_1, log_id_2, health_1, health_2]

        # Fail twice, then succeed on log_id_1; exceed max_retries on log_id_2
        await db.mark_notification_result(log_id_1, sent=False, error="network")
        await db.mark_notification_result(log_id_1, sent=False, error="network 2")
        pending_mid = await db.list_pending_notifications(max_retries=3)
        item_1 = next(n for n in pending_mid if n.id == log_id_1)
        assert item_1.status == "failed"
        assert item_1.attempts == 2
        assert item_1.last_error == "network 2"

        await db.mark_notification_result(log_id_1, sent=True)
        await db.mark_notification_result(log_id_2, sent=False, error="err1")
        await db.mark_notification_result(log_id_2, sent=False, error="err2")
        await db.mark_notification_result(log_id_2, sent=False, error="err3")

        remaining = await db.list_pending_notifications(max_retries=3)
        assert [n.id for n in remaining] == [health_1, health_2]
    finally:
        await db.close()


async def test_init_migrates_legacy_category_schema_idempotently(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    async with aiosqlite.connect(db_path) as conn:
        await conn.executescript(
            """
            CREATE TABLE packages (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                source TEXT NOT NULL,
                category TEXT NOT NULL,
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
            CREATE INDEX idx_packages_category ON packages(category);

            CREATE TABLE release_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pkg_id TEXT NOT NULL,
                pkg_name TEXT NOT NULL,
                category TEXT NOT NULL,
                old_version TEXT,
                new_version TEXT NOT NULL,
                url TEXT,
                detected_at TEXT NOT NULL
            );
            CREATE INDEX idx_release_events_category ON release_events(category);
            """
        )
        await conn.execute(
            """
            INSERT INTO packages (
                id, name, source, category, tags_json, interval_seconds, version, status
            ) VALUES ('vscode', 'VS Code', 'github', 'editors', '["editor", "ide"]', 3600, '1.95.0', 'ok')
            """
        )
        await conn.execute(
            """
            INSERT INTO release_events (
                pkg_id, pkg_name, category, old_version, new_version, detected_at
            ) VALUES ('vscode', 'VS Code', 'editors', '1.94.0', '1.95.0', '2026-12-01T00:00:00.000000+00:00')
            """
        )
        await conn.commit()

    db = Database(db_path)
    await db.init()
    try:
        assert db._conn is not None
        pkg_cols = {
            row["name"]
            for row in await (await db._conn.execute("PRAGMA table_info(packages)")).fetchall()
        }
        ev_cols = {
            row["name"]
            for row in await (await db._conn.execute("PRAGMA table_info(release_events)")).fetchall()
        }
        assert "category" not in pkg_cols
        assert "category" not in ev_cols

        indexes = {
            row["name"]
            for row in await (
                await db._conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
            ).fetchall()
        }
        assert "idx_packages_category" not in indexes
        assert "idx_release_events_category" not in indexes

        existing_pkg = await db.get_package("vscode")
        assert existing_pkg is not None
        assert existing_pkg.version == "1.95.0"
        assert existing_pkg.tags == ["editor", "ide"]

        existing_events = await db.list_release_events(tag="editor")
        assert len(existing_events) == 1
        assert existing_events[0].new_version == "1.95.0"
        assert existing_events[0].tags == ["editor", "ide"]

        # Subsequent inserts and updates work without NOT NULL errors
        cfg_vscode = _pkg_cfg("vscode", name="VS Code", tags=["editor", "ide"])
        cfg_uv = _pkg_cfg("uv", name="uv", source="pypi", tags=["cli"])
        await db.sync_packages({"vscode": cfg_vscode, "uv": cfg_uv})
        new_ev, _ = await db.record_check_result(
            CheckResult(
                pkg_id="uv",
                ok=True,
                version="0.5.0",
                checked_at=datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc),
            ),
            cfg_uv,
            notify_on_init=True,
            failure_alert_threshold=3,
        )
        assert new_ev is not None
        assert await db.list_tags() == ["cli", "editor", "ide"]
        assert [e.pkg_id for e in await db.list_release_events(tag="cli")] == ["uv"]
    finally:
        await db.close()

    # Re-running init() on an already-migrated DB is idempotent
    db_again = Database(db_path)
    await db_again.init()
    try:
        assert await db_again.list_tags() == ["cli", "editor", "ide"]
        assert len(await db_again.list_release_events()) == 2
    finally:
        await db_again.close()
