from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import textwrap
from types import SimpleNamespace

import pytest

from nvfeed.db import Database
from nvfeed.main import cli, create_serve_app
from nvfeed.models import CheckResult
from nvfeed.notifier import Notifier
from nvfeed.nvconfig import NvcheckerConfig, load_nvchecker_config, merge_configs
from nvfeed.scheduler import FeedScheduler
from nvfeed.settings import AppSettings, load_settings


def _write_configs(
    root: Path,
    *,
    nvchecker_body: str | None = None,
    nvfeed_body: str | None = None,
) -> tuple[Path, Path, Path]:
    nv_path = root / "nvchecker.toml"
    feed_path = root / "nvfeed.toml"
    db_path = root / "data" / "nvfeed.db"

    nv_text = nvchecker_body or textwrap.dedent(
        """\
        [__config__]
        max_concurrency = 2

        [vscode]
        source = "github"
        github = "microsoft/vscode"

        [neovim]
        source = "github"
        github = "neovim/neovim"
        """
    )
    nv_path.write_text(nv_text, encoding="utf-8")

    feed_text = nvfeed_body or textwrap.dedent(
        f"""\
        [server]
        site_title = "TestFeed"

        [nvchecker]
        config_path = "{nv_path}"
        auto_reload = true
        reload_interval = "1s"

        [database]
        path = "{db_path}"

        [defaults]
        interval = "1h"
        notify = ["default"]
        notify_on_init = true
        failure_alert_threshold = 2

        [notify.groups]
        default = ["json://localhost/default"]
        health = ["json://localhost/health"]

        [packages.vscode]
        name = "VS Code"
        tags = ["editor"]
        """
    )
    feed_path.write_text(feed_text, encoding="utf-8")
    return feed_path, nv_path, db_path


async def _make_scheduler(
    tmp_path: Path,
    *,
    sender=None,
    tick_interval: float = 0.05,
    on_reload=None,
    nvfeed_body: str | None = None,
) -> tuple[FeedScheduler, Database, Path, Path]:
    feed_path, nv_path, db_path = _write_configs(tmp_path, nvfeed_body=nvfeed_body)
    settings = load_settings(feed_path)
    nv_cfg = load_nvchecker_config(nv_path)
    merged, _ = merge_configs(nv_cfg, settings)

    db = Database(db_path)
    await db.init()
    await db.sync_packages(merged)

    scheduler = FeedScheduler(
        settings_path=feed_path,
        settings=settings,
        nv_cfg=nv_cfg,
        merged=merged,
        db=db,
        notifier=Notifier(sender=sender),
        tick_interval=tick_interval,
        on_reload=on_reload,
    )
    return scheduler, db, feed_path, nv_path


async def test_reload_if_changed_handles_updates_and_invalid_toml(tmp_path: Path) -> None:
    reloaded_titles: list[str] = []
    scheduler, db, feed_path, nv_path = await _make_scheduler(
        tmp_path,
        on_reload=lambda s: reloaded_titles.append(s.server.site_title),
    )
    try:
        # Unchanged immediately returns False
        assert await scheduler.reload_if_changed() is False

        # Modify nvchecker.toml to add caddy and remove neovim
        nv_path.write_text(
            textwrap.dedent(
                """\
                [__config__]
                max_concurrency = 2

                [vscode]
                source = "github"
                github = "microsoft/vscode"

                [caddy]
                source = "github"
                github = "caddyserver/caddy"
                """
            ),
            encoding="utf-8",
        )
        assert await scheduler.reload_if_changed() is True
        assert set(scheduler.merged.keys()) == {"vscode", "caddy"}
        db_pkgs = {p.id for p in await db.list_packages()}
        assert db_pkgs == {"vscode", "caddy"}

        # Modify nvfeed.toml metadata
        feed_text = feed_path.read_text(encoding="utf-8").replace(
            'site_title = "TestFeed"',
            'site_title = "ReloadedFeed"',
        )
        feed_path.write_text(feed_text, encoding="utf-8")
        assert await scheduler.reload_if_changed() is True
        assert scheduler.settings.server.site_title == "ReloadedFeed"
        assert reloaded_titles[-1] == "ReloadedFeed"

        # Invalid TOML must keep previous valid config intact
        nv_path.write_text("[broken\nnot valid toml ====", encoding="utf-8")
        assert await scheduler.reload_if_changed() is False
        assert set(scheduler.merged.keys()) == {"vscode", "caddy"}
        assert scheduler.settings.server.site_title == "ReloadedFeed"
    finally:
        await db.close()


async def test_run_check_records_releases_health_alerts_and_preserves_stale(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[list[str], str, str]] = []
    scheduler, db, _, _ = await _make_scheduler(
        tmp_path,
        sender=lambda urls, title, body: sent.append((urls, title, body)) or True,
    )
    try:
        step = 0

        async def fake_run_nvchecker(
            nv_cfg: NvcheckerConfig,
            pkg_ids: list[str],
            *,
            command: str = "nvchecker",
            timeout: float = 120.0,
        ) -> dict[str, CheckResult]:
            nonlocal step
            step += 1
            now = datetime.now(timezone.utc)
            out: dict[str, CheckResult] = {}
            for pkg_id in pkg_ids:
                if pkg_id == "vscode":
                    ver = "1.96.0" if step == 1 else "1.97.0"
                    out[pkg_id] = CheckResult(
                        pkg_id=pkg_id,
                        ok=True,
                        version=ver,
                        raw_version=f"v{ver}",
                        url=f"https://example.com/{ver}",
                        checked_at=now,
                    )
                else:
                    if step == 1:
                        out[pkg_id] = CheckResult(
                            pkg_id=pkg_id,
                            ok=True,
                            version="0.10.2",
                            checked_at=now,
                        )
                    else:
                        out[pkg_id] = CheckResult(
                            pkg_id=pkg_id,
                            ok=False,
                            error="upstream 503",
                            checked_at=now,
                        )
            return out

        monkeypatch.setattr("nvfeed.scheduler.run_nvchecker", fake_run_nvchecker)

        # Step 1: initial checks succeed for both
        res1 = await scheduler.run_check()
        assert set(res1.keys()) == {"vscode", "neovim"}
        assert len(sent) == 1  # aggregated initial notifications (notify_on_init=True)
        assert "VS Code" in sent[0][2]
        assert "neovim" in sent[0][2]

        # Step 2: vscode updates, neovim fails once (stale, below threshold=2)
        sent.clear()
        await scheduler.run_check(["vscode", "neovim"])
        neovim_rec = await db.get_package("neovim")
        assert neovim_rec is not None
        assert neovim_rec.status == "stale"
        assert neovim_rec.version == "0.10.2"  # stale protection preserves good version
        assert neovim_rec.consecutive_failures == 1
        assert len(sent) == 1  # only vscode release, no health alert yet
        assert "1.96.0 -> 1.97.0" in sent[0][2]

        # Step 3: neovim fails second time -> hits threshold=2 -> status='error' + health alert
        sent.clear()
        await scheduler.run_check(["neovim"])
        neovim_rec = await db.get_package("neovim")
        assert neovim_rec is not None
        assert neovim_rec.status == "error"
        assert neovim_rec.version == "0.10.2"
        assert neovim_rec.consecutive_failures == 2
        assert len(sent) == 1
        assert sent[0][0] == ["json://localhost/health"]
        assert "Health alert" in sent[0][1]
        assert "upstream 503" in sent[0][2]
    finally:
        await db.close()


async def test_run_check_lock_serializes_concurrent_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scheduler, db, _, _ = await _make_scheduler(
        tmp_path,
        sender=lambda urls, title, body: True,
    )
    try:
        active = 0
        max_active = 0

        async def slow_runner(
            nv_cfg: NvcheckerConfig,
            pkg_ids: list[str],
            *,
            command: str = "nvchecker",
            timeout: float = 120.0,
        ) -> dict[str, CheckResult]:
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.05)
            active -= 1
            now = datetime.now(timezone.utc)
            return {
                pid: CheckResult(pkg_id=pid, ok=True, version="1.0.0", checked_at=now)
                for pid in pkg_ids
            }

        monkeypatch.setattr("nvfeed.scheduler.run_nvchecker", slow_runner)

        await asyncio.gather(
            scheduler.run_check(["vscode"]),
            scheduler.run_check(["neovim"]),
        )
        assert max_active == 1
    finally:
        await db.close()


async def test_start_and_stop_background_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scheduler, db, _, _ = await _make_scheduler(
        tmp_path,
        sender=lambda urls, title, body: True,
        tick_interval=0.03,
    )
    try:
        checked_batches: list[list[str]] = []

        async def fake_run(
            nv_cfg: NvcheckerConfig,
            pkg_ids: list[str],
            *,
            command: str = "nvchecker",
            timeout: float = 120.0,
        ) -> dict[str, CheckResult]:
            checked_batches.append(list(pkg_ids))
            now = datetime.now(timezone.utc)
            return {
                pid: CheckResult(pkg_id=pid, ok=True, version="1.0.0", checked_at=now)
                for pid in pkg_ids
            }

        monkeypatch.setattr("nvfeed.scheduler.run_nvchecker", fake_run)

        await scheduler.start()
        for _ in range(40):
            if checked_batches:
                break
            await asyncio.sleep(0.02)
        await scheduler.stop()

        assert len(checked_batches) >= 1
        assert set(checked_batches[0]) == {"vscode", "neovim"}
    finally:
        await db.close()


def test_cli_validate_and_check_and_create_serve_app(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    feed_path, nv_path, _ = _write_configs(tmp_path)

    # Validate valid config
    cli(["validate", "-c", str(feed_path)])
    captured = capsys.readouterr()
    assert "2 package(s) loaded" in captured.out

    # Orphan warning reported cleanly
    feed_with_orphan = feed_path.read_text(encoding="utf-8") + "\n[packages.ghost]\nname = 'Ghost'\n"
    feed_path.write_text(feed_with_orphan, encoding="utf-8")
    cli(["validate", "-c", str(feed_path)])
    captured = capsys.readouterr()
    assert "ghost" in captured.err

    # CLI check one-shot
    async def fake_run_nvchecker(
        nv_cfg: NvcheckerConfig,
        pkg_ids: list[str],
        *,
        command: str = "nvchecker",
        timeout: float = 120.0,
    ) -> dict[str, CheckResult]:
        now = datetime.now(timezone.utc)
        return {
            pid: CheckResult(
                pkg_id=pid,
                ok=True,
                version="3.0.0",
                url=f"https://example.com/{pid}",
                checked_at=now,
            )
            for pid in pkg_ids
        }

    monkeypatch.setattr("nvfeed.scheduler.run_nvchecker", fake_run_nvchecker)
    monkeypatch.setattr("nvfeed.notifier._default_apprise_sender", lambda urls, title, body: True)

    cli(["check", "-c", str(feed_path), "vscode"])
    check_out = capsys.readouterr().out
    assert "vscode" in check_out
    assert "3.0.0" in check_out

    # Due check now runs only neovim; second due check finds nothing due
    cli(["check", "-c", str(feed_path)])
    due_out = capsys.readouterr().out
    assert "neovim" in due_out
    assert "vscode" not in due_out

    cli(["check", "-c", str(feed_path)])
    empty_due_out = capsys.readouterr().out
    assert "No packages due" in empty_due_out

    # --all checks every configured package regardless of schedule
    cli(["check", "-c", str(feed_path), "--all"])
    all_out = capsys.readouterr().out
    assert "vscode" in all_out
    assert "neovim" in all_out

    # Unknown explicit package ID exits non-zero
    with pytest.raises(SystemExit) as bad_pkg_exc:
        cli(["check", "-c", str(feed_path), "unknown_pkg"])
    assert bad_pkg_exc.value.code != 0

    # create_serve_app wires FastAPI + lifespan cleanly
    from fastapi.testclient import TestClient

    app, settings = create_serve_app(feed_path)
    assert app.title == settings.server.site_title
    with TestClient(app) as client:
        resp = client.get("/v1/index.json")
        assert resp.status_code == 200
        assert resp.json()["stats"]["total"] == 2

    # Validate invalid nvchecker.toml exits non-zero
    nv_path.write_text("not = [valid toml", encoding="utf-8")
    with pytest.raises(SystemExit) as exc_info:
        cli(["validate", "-c", str(feed_path)])
    assert exc_info.value.code != 0

    # Missing -c/--config exits with error for every subcommand
    for subcmd in ("serve", "check", "validate", "prune"):
        with pytest.raises(SystemExit) as missing_cfg_exc:
            cli([subcmd])
        assert missing_cfg_exc.value.code == 2
        assert "-c/--config" in capsys.readouterr().err


async def _seed_old_and_recent_events(
    db: Database,
    pkg_cfg,
    *,
    old_days: int = 45,
    recent_days: int = 5,
) -> tuple[int, int]:
    """Insert one old release event (with sent notification) and one recent event."""
    now = datetime.now(timezone.utc)
    old_dt = now - timedelta(days=old_days)
    recent_dt = now - timedelta(days=recent_days)

    old_event, _ = await db.record_check_result(
        CheckResult(pkg_id=pkg_cfg.id, ok=True, version="1.0.0", checked_at=old_dt),
        pkg_cfg,
        notify_on_init=True,
        failure_alert_threshold=3,
    )
    assert old_event is not None
    old_notif_id = await db.enqueue_notification(
        event_id=old_event.id,
        pkg_id=pkg_cfg.id,
        channel_group="default",
        kind="release",
    )
    assert old_notif_id is not None
    await db.mark_notification_result(old_notif_id, sent=True)
    old_ts = old_dt.isoformat(timespec="microseconds")
    assert db._conn is not None
    await db._conn.execute(
        "UPDATE notification_logs SET created_at = ?, sent_at = ? WHERE id = ?",
        (old_ts, old_ts, old_notif_id),
    )
    await db._conn.commit()

    recent_event, _ = await db.record_check_result(
        CheckResult(pkg_id=pkg_cfg.id, ok=True, version="2.0.0", checked_at=recent_dt),
        pkg_cfg,
        notify_on_init=True,
        failure_alert_threshold=3,
    )
    assert recent_event is not None
    return old_event.id, recent_event.id


async def test_run_cleanup_prunes_old_data_and_logs(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    scheduler, db, _, _ = await _make_scheduler(tmp_path)
    try:
        old_id, recent_id = await _seed_old_and_recent_events(
            db, scheduler.merged["vscode"]
        )

        with caplog.at_level(logging.DEBUG, logger="nvfeed.scheduler"):
            result = await scheduler.run_cleanup()

        assert result is not None
        assert result.release_events_deleted == 1
        assert result.notification_logs_deleted == 1
        assert result.vacuumed is False
        assert any(
            rec.levelno == logging.INFO and "pruned 1 release event" in rec.message
            for rec in caplog.records
        )

        remaining_ids = [ev.id for ev in await db.list_release_events(limit=50)]
        assert old_id not in remaining_ids
        assert recent_id in remaining_ids

        # Second run finds nothing to delete -> logs at DEBUG, not INFO
        caplog.clear()
        with caplog.at_level(logging.DEBUG, logger="nvfeed.scheduler"):
            result2 = await scheduler.run_cleanup()
        assert result2 is not None
        assert result2.release_events_deleted == 0
        assert result2.notification_logs_deleted == 0
        assert not any(rec.levelno == logging.INFO for rec in caplog.records)
        assert any(rec.levelno == logging.DEBUG for rec in caplog.records)
    finally:
        await db.close()


async def test_run_cleanup_disabled_retention_returns_none(tmp_path: Path) -> None:
    nv_path = tmp_path / "nvchecker.toml"
    db_path = tmp_path / "data" / "nvfeed.db"
    feed_body = textwrap.dedent(
        f"""\
        [nvchecker]
        config_path = "{nv_path}"
        auto_reload = false

        [database]
        path = "{db_path}"
        retention = ""
        """
    )
    scheduler, db, _, _ = await _make_scheduler(tmp_path, nvfeed_body=feed_body)
    try:
        old_id, recent_id = await _seed_old_and_recent_events(
            db, scheduler.merged["vscode"]
        )
        assert scheduler.settings.database.retention is None

        result = await scheduler.run_cleanup()
        assert result is None

        remaining_ids = [ev.id for ev in await db.list_release_events(limit=50)]
        assert old_id in remaining_ids
        assert recent_id in remaining_ids
    finally:
        await db.close()


async def test_loop_triggers_cleanup_on_startup_and_respects_interval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nv_path = tmp_path / "nvchecker.toml"
    db_path = tmp_path / "data" / "nvfeed.db"
    feed_body = textwrap.dedent(
        f"""\
        [nvchecker]
        config_path = "{nv_path}"
        auto_reload = false

        [database]
        path = "{db_path}"
        retention = "30d"
        cleanup_interval = "10s"
        """
    )
    scheduler, db, _, _ = await _make_scheduler(
        tmp_path,
        tick_interval=0.02,
        nvfeed_body=feed_body,
    )
    try:
        fake_now = [1000.0]
        monkeypatch.setattr(
            "nvfeed.scheduler.time",
            SimpleNamespace(monotonic=lambda: fake_now[0]),
        )

        async def noop_check(pkg_ids: list[str] | None = None) -> dict[str, CheckResult]:
            return {}

        cleanup_calls: list[float] = []
        orig_run_cleanup = scheduler.run_cleanup

        async def tracked_cleanup(*, vacuum: bool = False):
            cleanup_calls.append(fake_now[0])
            return await orig_run_cleanup(vacuum=vacuum)

        monkeypatch.setattr(scheduler, "run_check", noop_check)
        monkeypatch.setattr(scheduler, "run_cleanup", tracked_cleanup)

        await scheduler.start()
        # Wait for initial startup cleanup
        for _ in range(50):
            if len(cleanup_calls) >= 1:
                break
            await asyncio.sleep(0.01)
        assert len(cleanup_calls) == 1

        # Advance time by less than cleanup_interval (5s < 10s) -> should NOT re-run
        fake_now[0] = 1005.0
        await asyncio.sleep(0.08)
        assert len(cleanup_calls) == 1

        # Advance time past cleanup_interval (11s >= 10s) -> should re-run once
        fake_now[0] = 1011.0
        for _ in range(50):
            if len(cleanup_calls) >= 2:
                break
            await asyncio.sleep(0.01)
        assert len(cleanup_calls) == 2

        await scheduler.stop()
    finally:
        await db.close()


async def test_loop_cleanup_respects_reloaded_retention_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nv_path = tmp_path / "nvchecker.toml"
    db_path = tmp_path / "data" / "nvfeed.db"
    feed_body = textwrap.dedent(
        f"""\
        [nvchecker]
        config_path = "{nv_path}"
        auto_reload = true
        reload_interval = "1s"

        [database]
        path = "{db_path}"
        retention = ""
        cleanup_interval = "5s"
        """
    )
    scheduler, db, feed_path, _ = await _make_scheduler(
        tmp_path,
        tick_interval=0.02,
        nvfeed_body=feed_body,
    )
    try:
        old_id, recent_id = await _seed_old_and_recent_events(
            db, scheduler.merged["vscode"]
        )
        fake_now = [2000.0]
        monkeypatch.setattr(
            "nvfeed.scheduler.time",
            SimpleNamespace(monotonic=lambda: fake_now[0]),
        )

        async def noop_check(pkg_ids: list[str] | None = None) -> dict[str, CheckResult]:
            return {}

        monkeypatch.setattr(scheduler, "run_check", noop_check)

        await scheduler.start()
        await asyncio.sleep(0.08)
        # Retention initially disabled -> old event still present
        assert old_id in [ev.id for ev in await db.list_release_events(limit=50)]

        # Enable retention via config edit and advance time past reload_interval
        feed_path.write_text(
            feed_body.replace('retention = ""', 'retention = "30d"'),
            encoding="utf-8",
        )
        fake_now[0] = 2002.0

        for _ in range(50):
            ids = [ev.id for ev in await db.list_release_events(limit=50)]
            if old_id not in ids:
                break
            await asyncio.sleep(0.02)

        remaining_ids = [ev.id for ev in await db.list_release_events(limit=50)]
        assert old_id not in remaining_ids
        assert recent_id in remaining_ids

        await scheduler.stop()
    finally:
        await db.close()
