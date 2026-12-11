from __future__ import annotations

import asyncio
import inspect
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import TypeAlias

from nvfeed.db import Database
from nvfeed.models import NotificationLog, PackageRecord, ReleaseEvent
from nvfeed.settings import AppSettings

SenderFn: TypeAlias = Callable[[list[str], str, str], bool | Awaitable[bool]]


def _default_apprise_sender(urls: list[str], title: str, body: str) -> bool:
    import apprise

    ap = apprise.Apprise()
    added = 0
    for url in urls:
        if url and ap.add(url):
            added += 1
    if added == 0:
        return False
    return bool(ap.notify(title=title, body=body))


class Notifier:
    """Dispatches pending release and health notifications via Apprise."""

    def __init__(self, sender: SenderFn | None = None) -> None:
        self._sender: SenderFn = sender if sender is not None else _default_apprise_sender

    async def _send(self, urls: list[str], title: str, body: str) -> tuple[bool, str | None]:
        if not urls:
            return False, "No notification URLs configured"
        try:
            if inspect.iscoroutinefunction(self._sender):
                result = await self._sender(urls, title, body)
            else:
                result = await asyncio.to_thread(self._sender, urls, title, body)
                if inspect.isawaitable(result):
                    result = await result
        except Exception as exc:
            return False, str(exc)

        if not result:
            return False, "Notification delivery failed"
        return True, None

    @staticmethod
    def _format_single_release(
        site_title: str,
        log: NotificationLog,
        event: ReleaseEvent | None,
        pkg: PackageRecord | None,
    ) -> tuple[str, str]:
        if event is not None:
            ver_change = (
                f"{event.old_version} -> {event.new_version}"
                if event.old_version
                else event.new_version
            )
            title = f"[{site_title}] {event.pkg_name} {ver_change}"
            lines = [
                f"{event.pkg_name}: {event.old_version} -> {event.new_version}"
                if event.old_version
                else f"{event.pkg_name}: initial -> {event.new_version}",
            ]
            if event.tags:
                lines.append(f"Tags: {', '.join(event.tags)}")
            if event.url:
                lines.append(f"URL: {event.url}")
            return title, "\n".join(lines)

        name = pkg.name if pkg is not None else log.pkg_id
        title = f"[{site_title}] {name} updated"
        lines = [f"{name} ({log.pkg_id}) updated"]
        if pkg is not None and pkg.version:
            lines.append(f"Version: {pkg.version}")
        if pkg is not None and pkg.url:
            lines.append(f"URL: {pkg.url}")
        return title, "\n".join(lines)

    @staticmethod
    def _format_aggregated_releases(
        site_title: str,
        items: list[tuple[NotificationLog, ReleaseEvent | None, PackageRecord | None]],
    ) -> tuple[str, str]:
        title = f"[{site_title}] {len(items)} package updates"
        lines: list[str] = []
        for log, event, pkg in items:
            if event is not None:
                change = (
                    f"{event.old_version} -> {event.new_version}"
                    if event.old_version
                    else f"initial -> {event.new_version}"
                )
                line = f"- {event.pkg_name}: {change}"
                if event.url:
                    line += f" ({event.url})"
                lines.append(line)
            else:
                name = pkg.name if pkg is not None else log.pkg_id
                ver = f": {pkg.version}" if pkg is not None and pkg.version else ": updated"
                line = f"- {name}{ver}"
                if pkg is not None and pkg.url:
                    line += f" ({pkg.url})"
                lines.append(line)
        return title, "\n".join(lines)

    @staticmethod
    def _format_health_alert(
        site_title: str,
        log: NotificationLog,
        pkg: PackageRecord | None,
    ) -> tuple[str, str]:
        name = pkg.name if pkg is not None else log.pkg_id
        title = f"[{site_title}] Health alert: {name}"
        lines = [f"Package: {name} ({log.pkg_id})"]
        if pkg is not None:
            lines.append(f"Status: {pkg.status}")
            lines.append(f"Consecutive failures: {pkg.consecutive_failures}")
            lines.append(f"Last error: {pkg.last_error or 'unknown'}")
            if pkg.version:
                lines.append(f"Last known version: {pkg.version}")
        else:
            lines.append("Package reached failure alert threshold.")
        return title, "\n".join(lines)

    async def dispatch_pending(self, db: Database, settings: AppSettings) -> int:
        """Dispatch pending notifications and return count of logs marked sent."""
        pending = await db.list_pending_notifications(
            max_retries=settings.notify.options.max_retries
        )
        if not pending:
            return 0

        release_by_group: dict[str, list[NotificationLog]] = defaultdict(list)
        health_logs: list[NotificationLog] = []
        for log in pending:
            if log.kind == "health":
                health_logs.append(log)
            else:
                release_by_group[log.channel_group].append(log)

        site_title = settings.server.site_title
        sent_count = 0

        for group, logs in release_by_group.items():
            urls = [url for url in settings.notify.groups.get(group, []) if url]
            if not urls:
                err = f"No URLs configured for channel group '{group}'"
                for log in logs:
                    await db.mark_notification_result(log.id, sent=False, error=err)
                continue

            items: list[tuple[NotificationLog, ReleaseEvent | None, PackageRecord | None]] = []
            for log in logs:
                event = (
                    await db.get_release_event(log.event_id)
                    if log.event_id is not None
                    else None
                )
                pkg = await db.get_package(log.pkg_id) if event is None else None
                items.append((log, event, pkg))

            if settings.notify.options.aggregate:
                if len(items) == 1:
                    log, event, pkg = items[0]
                    title, body = self._format_single_release(site_title, log, event, pkg)
                else:
                    title, body = self._format_aggregated_releases(site_title, items)

                ok, err = await self._send(urls, title, body)
                for log, _, _ in items:
                    await db.mark_notification_result(log.id, sent=ok, error=err)
                if ok:
                    sent_count += len(items)
            else:
                for log, event, pkg in items:
                    title, body = self._format_single_release(site_title, log, event, pkg)
                    ok, err = await self._send(urls, title, body)
                    await db.mark_notification_result(log.id, sent=ok, error=err)
                    if ok:
                        sent_count += 1

        for log in health_logs:
            urls = [url for url in settings.notify.groups.get(log.channel_group, []) if url]
            if not urls:
                err = f"No URLs configured for channel group '{log.channel_group}'"
                await db.mark_notification_result(log.id, sent=False, error=err)
                continue

            pkg = await db.get_package(log.pkg_id)
            title, body = self._format_health_alert(site_title, log, pkg)
            ok, err = await self._send(urls, title, body)
            await db.mark_notification_result(log.id, sent=ok, error=err)
            if ok:
                sent_count += 1

        return sent_count
