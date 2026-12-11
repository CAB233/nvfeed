"""Pure stdlib Atom 1.0 (RFC 4287) feed generator for nvfeed release events."""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import quote
import xml.etree.ElementTree as ET

from nvfeed.models import ReleaseEvent

ATOM_NS = "http://www.w3.org/2005/Atom"
ATOM_MEDIA_TYPE = "application/atom+xml; charset=utf-8"
EPOCH = datetime(1970, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

ET.register_namespace("", ATOM_NS)


def _atom_tag(name: str) -> str:
    return f"{{{ATOM_NS}}}{name}"


def _format_rfc3339(dt: datetime) -> str:
    if dt.tzinfo is None:
        utc_dt = dt.replace(tzinfo=timezone.utc)
    else:
        utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.isoformat().replace("+00:00", "Z")


def _feed_id(feed_url: str) -> str:
    if feed_url.startswith(("http://", "https://", "tag:", "urn:")):
        return feed_url
    normalized = quote(feed_url.lstrip("/") or "all", safe="/-_.~:")
    return f"tag:nvfeed,2026:feed:{normalized}"


def _entry_id(event: ReleaseEvent) -> str:
    safe_pkg = quote(event.pkg_id, safe=".-_~")
    safe_ver = quote(event.new_version, safe=".-_~")
    return f"tag:nvfeed,2026:{safe_pkg}:{safe_ver}:{event.id}"


def render_atom_feed(
    *,
    title: str,
    feed_url: str,
    site_url: str,
    events: list[ReleaseEvent],
) -> str:
    """Render release events into a deterministic RFC 4287 Atom 1.0 XML string."""
    ET.register_namespace("", ATOM_NS)
    feed = ET.Element(_atom_tag("feed"))

    ET.SubElement(feed, _atom_tag("id")).text = _feed_id(feed_url)
    ET.SubElement(feed, _atom_tag("title")).text = title

    latest_dt = max(
        (
            e.detected_at.replace(tzinfo=timezone.utc)
            if e.detected_at.tzinfo is None
            else e.detected_at.astimezone(timezone.utc)
            for e in events
        ),
        default=EPOCH,
    )
    ET.SubElement(feed, _atom_tag("updated")).text = _format_rfc3339(latest_dt)

    ET.SubElement(
        feed,
        _atom_tag("link"),
        {"rel": "self", "type": "application/atom+xml", "href": feed_url},
    )
    ET.SubElement(
        feed,
        _atom_tag("link"),
        {"rel": "alternate", "type": "text/html", "href": site_url or "/"},
    )

    author = ET.SubElement(feed, _atom_tag("author"))
    ET.SubElement(author, _atom_tag("name")).text = "nvfeed"
    ET.SubElement(feed, _atom_tag("generator")).text = "nvfeed"

    base_site = site_url.rstrip("/")
    for event in events:
        entry = ET.SubElement(feed, _atom_tag("entry"))
        ET.SubElement(entry, _atom_tag("id")).text = _entry_id(event)
        ET.SubElement(entry, _atom_tag("title")).text = (
            f"{event.pkg_name} {event.new_version}"
        )

        pkg_json_url = f"{base_site}/v1/pkg/{quote(event.pkg_id, safe='')}.json"
        entry_href = event.url or pkg_json_url
        ET.SubElement(
            entry,
            _atom_tag("link"),
            {"rel": "alternate", "href": entry_href},
        )

        ts = _format_rfc3339(event.detected_at)
        ET.SubElement(entry, _atom_tag("published")).text = ts
        ET.SubElement(entry, _atom_tag("updated")).text = ts

        for tag in event.tags:
            if tag:
                ET.SubElement(
                    entry,
                    _atom_tag("category"),
                    {"term": tag},
                )

        if event.old_version:
            summary_text = (
                f"{event.pkg_name}: {event.old_version} -> {event.new_version}"
            )
        else:
            summary_text = (
                f"{event.pkg_name}: {event.new_version} (initial version)"
            )
        ET.SubElement(
            entry,
            _atom_tag("summary"),
            {"type": "text"},
        ).text = summary_text

    ET.indent(feed, space="  ")
    xml_body = ET.tostring(feed, encoding="unicode")
    return f'<?xml version="1.0" encoding="utf-8"?>\n{xml_body}\n'
