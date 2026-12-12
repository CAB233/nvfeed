from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import textwrap

import pytest

from nvfeed.db import Database
from nvfeed.main import main
from nvfeed.models import CheckResult
from nvfeed.nvconfig import load_nvchecker_config, merge_configs
from nvfeed.settings import load_settings


def _write_cli_configs(
    root: Path,
    *,
    retention_line: str | None = None,
) -> tuple[Path, Path, Path]:
    nv_path = root / "nvchecker.toml"
    feed_path = root / "nvfeed.toml"
    db_path = root / "data" / "nvfeed.db"

    nv_path.write_text(
        textwrap.dedent(
            """\
            [__config__]
            max_concurrency = 2

            [vscode]
            source = "github"
            github = "microsoft/vscode"
            """
        ),
        encoding="utf-8",
    )

    db_section = f'[database]\npath = "{db_path}"\n'
    if retention_line is not None:
        db_section += f"{retention_line}\n"

    feed_path.write_text(
        textwrap.dedent(
            f"""\
            [nvchecker]
            config_path = "{nv_path}"

            {db_section}
            [defaults]
            interval = "1h"
            notify = ["default"]
            notify_on_init = true

            [notify.groups]
            default = ["json://localhost/default"]
            """
        ),
        encoding="utf-8",
    )
    return feed_path, nv_path, db_path


async def _seed_history(
    feed_path: Path,
    nv_path: Path,
    db_path: Path,
    *,
    event_ages_days: list[int],
) -> list[int]:
    settings = load_settings(feed_path)
    nv_cfg = load_nvchecker_config(nv_path)
    merged, _ = merge_configs(nv_cfg, settings)

    db = Database(db_path)
    await db.init()
    try:
        await db.sync_packages(merged)
        pkg_cfg = merged["vscode"]
        now = datetime.now(timezone.utc)
        event_ids: list[int] = []
        for idx, age_days in enumerate(event_ages_days, start=1):
            ts = now - timedelta(days=age_days)
            ev, _ = await db.record_check_result(
                CheckResult(
                    pkg_id="vscode",
                    ok=True,
                    version=f"1.{idx}.0",
                    checked_at=ts,
                ),
                pkg_cfg,
                notify_on_init=True,
                failure_alert_threshold=3,
            )
            assert ev is not None
            event_ids.append(ev.id)

            notif_id = await db.enqueue_notification(
                event_id=ev.id,
                pkg_id="vscode",
                channel_group="default",
                kind="release",
            )
            assert notif_id is not None
            await db.mark_notification_result(notif_id, sent=True)
            ts_str = ts.isoformat(timespec="microseconds")
            assert db._conn is not None
            await db._conn.execute(
                "UPDATE notification_logs SET created_at = ?, sent_at = ? WHERE id = ?",
                (ts_str, ts_str, notif_id),
            )
        assert db._conn is not None
        await db._conn.commit()
        return event_ids
    finally:
        await db.close()


async def _remaining_event_ids(db_path: Path) -> list[int]:
    db = Database(db_path)
    await db.init()
    try:
        return [ev.id for ev in await db.list_release_events(limit=100)]
    finally:
        await db.close()


def test_cli_prune_default_30d_retention(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    feed_path, nv_path, db_path = _write_cli_configs(tmp_path)
    old_id, mid_id, recent_id = asyncio.run(
        _seed_history(feed_path, nv_path, db_path, event_ages_days=[45, 15, 2])
    )

    code = main(["prune", "-c", str(feed_path)])
    assert code == 0
    captured = capsys.readouterr()
    assert "1 release event(s)" in captured.out
    assert "1 notification log(s)" in captured.out
    assert "vacuum: no" in captured.out
    assert "T" in captured.out  # ISO cutoff timestamp

    remaining = asyncio.run(_remaining_event_ids(db_path))
    assert old_id not in remaining
    assert mid_id in remaining
    assert recent_id in remaining


def test_cli_prune_retention_override(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    feed_path, nv_path, db_path = _write_cli_configs(tmp_path)
    old_id, mid_id, recent_id = asyncio.run(
        _seed_history(feed_path, nv_path, db_path, event_ages_days=[45, 10, 2])
    )

    code = main(["prune", "-c", str(feed_path), "--retention", "7d"])
    assert code == 0
    out = capsys.readouterr().out
    assert "2 release event(s)" in out
    assert "2 notification log(s)" in out

    remaining = asyncio.run(_remaining_event_ids(db_path))
    assert old_id not in remaining
    assert mid_id not in remaining
    assert recent_id in remaining


def test_cli_prune_with_vacuum(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    feed_path, nv_path, db_path = _write_cli_configs(tmp_path)
    old_id, recent_id = asyncio.run(
        _seed_history(feed_path, nv_path, db_path, event_ages_days=[40, 1])
    )

    code = main(["prune", "-c", str(feed_path), "--vacuum"])
    assert code == 0
    out = capsys.readouterr().out
    assert "1 release event(s)" in out
    assert "vacuum: yes" in out

    remaining = asyncio.run(_remaining_event_ids(db_path))
    assert old_id not in remaining
    assert recent_id in remaining


def test_cli_prune_disabled_retention_behavior(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    feed_path, nv_path, db_path = _write_cli_configs(
        tmp_path,
        retention_line='retention = ""',
    )
    old_id, recent_id = asyncio.run(
        _seed_history(feed_path, nv_path, db_path, event_ages_days=[60, 1])
    )

    # Without --retention or --vacuum: prints hint and exits 0 without deleting
    code = main(["prune", "-c", str(feed_path)])
    assert code == 0
    out = capsys.readouterr().out
    assert "disabled" in out.lower()
    assert "--retention" in out
    assert "--vacuum" in out
    assert set(asyncio.run(_remaining_event_ids(db_path))) == {old_id, recent_id}

    # With --vacuum only: runs VACUUM, does not delete rows
    code = main(["prune", "-c", str(feed_path), "--vacuum"])
    assert code == 0
    out = capsys.readouterr().out
    assert "disabled" in out.lower()
    assert "vacuum" in out.lower()
    assert set(asyncio.run(_remaining_event_ids(db_path))) == {old_id, recent_id}

    # With --retention override: prunes old row despite disabled config
    code = main(["prune", "-c", str(feed_path), "--retention", "30d"])
    assert code == 0
    out = capsys.readouterr().out
    assert "1 release event(s)" in out
    assert asyncio.run(_remaining_event_ids(db_path)) == [recent_id]


@pytest.mark.parametrize("bad_retention", ["notaduration", "0d", "-5d", ""])
def test_cli_prune_invalid_retention_returns_1(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    bad_retention: str,
) -> None:
    feed_path, _, _ = _write_cli_configs(tmp_path)

    code = main(["prune", "-c", str(feed_path), "--retention", bad_retention])
    assert code == 1
    err = capsys.readouterr().err
    assert err.strip() != ""
    assert "retention" in err.lower() or "duration" in err.lower()


def test_cli_prune_missing_config_returns_1(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(["prune", "-c", str(tmp_path / "nonexistent.toml")])
    assert code == 1
    assert "Configuration error" in capsys.readouterr().err
