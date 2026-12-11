from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from nvfeed.db import Database
from nvfeed.models import CheckResult, MergedPackageConfig, NotificationLog, ReleaseEvent
from nvfeed.notifier import Notifier, _default_apprise_sender
from nvfeed.settings import (
    AppSettings,
    DefaultsSettings,
    NotifyOptions,
    NotifySettings,
    ServerSettings,
)


def _make_settings(
    *,
    groups: dict[str, list[str]] | None = None,
    aggregate: bool = True,
    max_retries: int = 3,
) -> AppSettings:
    return AppSettings(
        server=ServerSettings(site_title="nvfeed-test"),
        defaults=DefaultsSettings(),
        notify=NotifySettings(
            groups=groups if groups is not None else {"default": ["json://localhost/hook"]},
            options=NotifyOptions(aggregate=aggregate, max_retries=max_retries),
        ),
    )


def _pkg_cfg(
    pkg_id: str,
    *,
    name: str | None = None,
    tags: list[str] | None = None,
    notify_groups: list[str] | None = None,
) -> MergedPackageConfig:
    return MergedPackageConfig(
        id=pkg_id,
        name=name or pkg_id,
        source="github",
        tags=tags if tags is not None else [],
        interval_seconds=3600,
        notify_groups=notify_groups if notify_groups is not None else ["default"],
    )


async def _seed_release_event(
    db: Database,
    pkg_cfg: MergedPackageConfig,
    old_version: str,
    new_version: str,
    url: str | None = None,
) -> int:
    t1 = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 1, 1, 1, 0, tzinfo=timezone.utc)
    await db.record_check_result(
        CheckResult(pkg_id=pkg_cfg.id, ok=True, version=old_version, checked_at=t1),
        pkg_cfg,
        notify_on_init=False,
        failure_alert_threshold=3,
    )
    event, _ = await db.record_check_result(
        CheckResult(pkg_id=pkg_cfg.id, ok=True, version=new_version, url=url, checked_at=t2),
        pkg_cfg,
        notify_on_init=False,
        failure_alert_threshold=3,
    )
    assert event is not None
    return event.id


async def test_dispatch_non_aggregated_releases(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    await db.init()
    try:
        cfg_a = _pkg_cfg("vscode", name="VS Code", tags=["editor", "ide"])
        cfg_b = _pkg_cfg("neovim", name="Neovim", tags=[])
        await db.sync_packages({"vscode": cfg_a, "neovim": cfg_b})

        ev_a = await _seed_release_event(
            db, cfg_a, "1.95.0", "1.96.2", "https://example.com/vscode"
        )
        ev_b = await _seed_release_event(db, cfg_b, "0.10.2", "0.10.3")

        await db.enqueue_notification(
            event_id=ev_a, pkg_id="vscode", channel_group="default", kind="release"
        )
        await db.enqueue_notification(
            event_id=ev_b, pkg_id="neovim", channel_group="default", kind="release"
        )

        sent_calls: list[tuple[list[str], str, str]] = []

        def fake_sender(urls: list[str], title: str, body: str) -> bool:
            sent_calls.append((urls, title, body))
            return True

        notifier = Notifier(sender=fake_sender)
        settings = _make_settings(aggregate=False)
        count = await notifier.dispatch_pending(db, settings)

        assert count == 2
        assert len(sent_calls) == 2
        assert "VS Code" in sent_calls[0][1]
        assert "1.95.0 -> 1.96.2" in sent_calls[0][2]
        assert "Tags: editor, ide" in sent_calls[0][2]
        assert "Category:" not in sent_calls[0][2]
        assert "https://example.com/vscode" in sent_calls[0][2]
        assert "Neovim" in sent_calls[1][1]
        assert "0.10.2 -> 0.10.3" in sent_calls[1][2]
        assert "Tags:" not in sent_calls[1][2]
        assert "Category:" not in sent_calls[1][2]
        assert await db.list_pending_notifications() == []
    finally:
        await db.close()


async def test_dispatch_aggregated_releases_single_summary(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    await db.init()
    try:
        cfg_a = _pkg_cfg("vscode", name="VS Code")
        cfg_b = _pkg_cfg("caddy", name="Caddy")
        await db.sync_packages({"vscode": cfg_a, "caddy": cfg_b})

        ev_a = await _seed_release_event(
            db, cfg_a, "1.95.0", "1.96.2", "https://example.com/vscode"
        )
        ev_b = await _seed_release_event(
            db, cfg_b, "2.8.0", "2.9.0", "https://example.com/caddy"
        )

        await db.enqueue_notification(
            event_id=ev_a, pkg_id="vscode", channel_group="default", kind="release"
        )
        await db.enqueue_notification(
            event_id=ev_b, pkg_id="caddy", channel_group="default", kind="release"
        )

        sent_calls: list[tuple[list[str], str, str]] = []

        async def async_sender(urls: list[str], title: str, body: str) -> bool:
            sent_calls.append((urls, title, body))
            return True

        notifier = Notifier(sender=async_sender)
        settings = _make_settings(
            groups={"default": ["ntfy://topic1", "slack://token"]},
            aggregate=True,
        )
        count = await notifier.dispatch_pending(db, settings)

        assert count == 2
        assert len(sent_calls) == 1
        urls, title, body = sent_calls[0]
        assert urls == ["ntfy://topic1", "slack://token"]
        assert "2 package updates" in title
        assert "VS Code: 1.95.0 -> 1.96.2" in body
        assert "https://example.com/vscode" in body
        assert "Caddy: 2.8.0 -> 2.9.0" in body
        assert "https://example.com/caddy" in body
        assert await db.list_pending_notifications() == []
    finally:
        await db.close()


async def test_dispatch_aggregated_failure_and_retry_limit(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    await db.init()
    try:
        cfg_a = _pkg_cfg("a")
        cfg_b = _pkg_cfg("b")
        await db.sync_packages({"a": cfg_a, "b": cfg_b})

        ev_a = await _seed_release_event(db, cfg_a, "1.0", "1.1")
        ev_b = await _seed_release_event(db, cfg_b, "2.0", "2.1")
        await db.enqueue_notification(
            event_id=ev_a, pkg_id="a", channel_group="default", kind="release"
        )
        await db.enqueue_notification(
            event_id=ev_b, pkg_id="b", channel_group="default", kind="release"
        )

        def failing_sender(urls: list[str], title: str, body: str) -> bool:
            raise RuntimeError("webhook 503")

        notifier = Notifier(sender=failing_sender)
        settings = _make_settings(aggregate=True, max_retries=2)

        assert await notifier.dispatch_pending(db, settings) == 0
        pending = await db.list_pending_notifications(max_retries=2)
        assert len(pending) == 2
        assert all(row.attempts == 1 and row.status == "failed" for row in pending)
        assert all("webhook 503" in (row.last_error or "") for row in pending)

        # Second attempt reaches max_retries=2; should no longer appear in pending list
        assert await notifier.dispatch_pending(db, settings) == 0
        assert await db.list_pending_notifications(max_retries=2) == []
    finally:
        await db.close()


async def test_dispatch_multiple_groups_and_health_alerts(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    await db.init()
    try:
        cfg_a = _pkg_cfg("pkg_a", name="Pkg A", notify_groups=["team_a"])
        cfg_b = _pkg_cfg("pkg_b", name="Pkg B", notify_groups=["team_b"])
        await db.sync_packages({"pkg_a": cfg_a, "pkg_b": cfg_b})

        ev_a = await _seed_release_event(db, cfg_a, "1.0", "2.0")
        await db.enqueue_notification(
            event_id=ev_a, pkg_id="pkg_a", channel_group="team_a", kind="release"
        )

        # Trigger health failure on pkg_b
        for i in range(2):
            await db.record_check_result(
                CheckResult(
                    pkg_id="pkg_b",
                    ok=False,
                    error="HTTP 502 Bad Gateway",
                    checked_at=datetime(2026, 1, 2, i, 0, tzinfo=timezone.utc),
                ),
                cfg_b,
                notify_on_init=False,
                failure_alert_threshold=2,
            )
        await db.enqueue_notification(
            event_id=None, pkg_id="pkg_b", channel_group="health", kind="health"
        )

        calls: list[tuple[list[str], str, str]] = []
        notifier = Notifier(sender=lambda urls, title, body: calls.append((urls, title, body)) or True)
        settings = _make_settings(
            groups={
                "team_a": ["discord://a"],
                "health": ["telegram://ops"],
            },
            aggregate=True,
        )

        count = await notifier.dispatch_pending(db, settings)
        assert count == 2
        assert len(calls) == 2

        by_url = {tuple(u): (t, b) for u, t, b in calls}
        assert ("discord://a",) in by_url
        assert ("telegram://ops",) in by_url
        health_title, health_body = by_url[("telegram://ops",)]
        assert "Health alert" in health_title
        assert "Pkg B" in health_body
        assert "Consecutive failures: 2" in health_body
        assert "HTTP 502 Bad Gateway" in health_body
    finally:
        await db.close()


async def test_unconfigured_health_group_is_handled_gracefully(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    await db.init()
    try:
        cfg = _pkg_cfg("broken")
        await db.sync_packages({"broken": cfg})
        await db.enqueue_notification(
            event_id=None, pkg_id="broken", channel_group="health", kind="health"
        )

        called = False

        def sender(urls: list[str], title: str, body: str) -> bool:
            nonlocal called
            called = True
            return True

        notifier = Notifier(sender=sender)
        settings = _make_settings(groups={"default": ["json://hook"]})
        count = await notifier.dispatch_pending(db, settings)
        assert count == 0
        assert called is False
    finally:
        await db.close()


def test_default_apprise_sender_uses_apprise(monkeypatch: pytest.MonkeyPatch) -> None:
    import apprise

    instances: list[object] = []

    class FakeApprise:
        def __init__(self) -> None:
            self.urls: list[str] = []
            self.notified: list[tuple[str, str]] = []
            instances.append(self)

        def add(self, url: str) -> bool:
            self.urls.append(url)
            return True

        def notify(self, *, title: str, body: str) -> bool:
            self.notified.append((title, body))
            return True

        def __len__(self) -> int:
            return len(self.urls)

    monkeypatch.setattr(apprise, "Apprise", FakeApprise)
    ok = _default_apprise_sender(["mailto://test@example.com"], "Title", "Body")
    assert ok is True
    assert len(instances) == 1
    fake = instances[0]
    assert isinstance(fake, FakeApprise)
    assert fake.urls == ["mailto://test@example.com"]
    assert fake.notified == [("Title", "Body")]


def test_format_single_release_tags_and_no_category() -> None:
    now = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    log = NotificationLog(
        id=1,
        event_id=10,
        pkg_id="vscode",
        channel_group="default",
        kind="release",
        status="pending",
        attempts=0,
        created_at=now,
    )

    event_with_tags = ReleaseEvent(
        id=10,
        pkg_id="vscode",
        pkg_name="VS Code",
        tags=["editor", "ide"],
        old_version="1.95.0",
        new_version="1.96.2",
        url="https://example.com/vscode",
        detected_at=now,
    )
    title, body = Notifier._format_single_release("nvfeed", log, event_with_tags, None)
    assert title == "[nvfeed] VS Code 1.95.0 -> 1.96.2"
    assert "Tags: editor, ide" in body
    assert "Category:" not in body
    assert "URL: https://example.com/vscode" in body

    event_without_tags = ReleaseEvent(
        id=11,
        pkg_id="neovim",
        pkg_name="Neovim",
        tags=[],
        old_version=None,
        new_version="0.11.0",
        url=None,
        detected_at=now,
    )
    title_no_tags, body_no_tags = Notifier._format_single_release(
        "nvfeed", log, event_without_tags, None
    )
    assert title_no_tags == "[nvfeed] Neovim 0.11.0"
    assert "Neovim: initial -> 0.11.0" in body_no_tags
    assert "Tags:" not in body_no_tags
    assert "Category:" not in body_no_tags
