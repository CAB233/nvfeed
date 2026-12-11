"""Unit tests for the Atom 1.0 feed generator."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import xml.etree.ElementTree as ET

from nvfeed.feeds import ATOM_MEDIA_TYPE, ATOM_NS, render_atom_feed
from nvfeed.models import ReleaseEvent


def _tag(name: str) -> str:
    return f"{{{ATOM_NS}}}{name}"


def test_render_atom_feed_empty_is_deterministic() -> None:
    assert ATOM_MEDIA_TYPE == "application/atom+xml; charset=utf-8"

    xml1 = render_atom_feed(
        title="nvfeed - All Releases",
        feed_url="http://localhost:8000/feeds/atom.xml",
        site_url="http://localhost:8000",
        events=[],
    )
    xml2 = render_atom_feed(
        title="nvfeed - All Releases",
        feed_url="http://localhost:8000/feeds/atom.xml",
        site_url="http://localhost:8000",
        events=[],
    )

    assert xml1 == xml2
    assert xml1.startswith('<?xml version="1.0" encoding="utf-8"?>')

    root = ET.fromstring(xml1)
    assert root.tag == _tag("feed")
    assert root.findtext(_tag("id")) == "http://localhost:8000/feeds/atom.xml"
    assert root.findtext(_tag("title")) == "nvfeed - All Releases"
    assert root.findtext(_tag("updated")) == "1970-01-01T00:00:00Z"
    assert root.findall(_tag("entry")) == []


def test_render_atom_feed_with_events_and_timezones() -> None:
    tz_plus_8 = timezone(timedelta(hours=8))
    events = [
        ReleaseEvent(
            id=1,
            pkg_id="vscode",
            pkg_name="Visual Studio Code",
            tags=["dev", "editor"],
            old_version="1.95.0",
            new_version="1.96.2",
            url="https://github.com/microsoft/vscode/releases/tag/1.96.2",
            detected_at=datetime(2026, 12, 2, 20, 0, 0, tzinfo=tz_plus_8),
        ),
        ReleaseEvent(
            id=2,
            pkg_id="uv",
            pkg_name="uv",
            tags=[],
            old_version=None,
            new_version="0.5.10",
            url=None,
            detected_at=datetime(2026, 12, 1, 10, 30, 0),
        ),
    ]

    xml_str = render_atom_feed(
        title="nvfeed - Releases",
        feed_url="http://localhost:8000/feeds/atom.xml",
        site_url="http://localhost:8000",
        events=events,
    )
    root = ET.fromstring(xml_str)

    # Latest detected_at is 2026-12-02 20:00+08:00 == 2026-12-02T12:00:00Z
    assert root.findtext(_tag("updated")) == "2026-12-02T12:00:00Z"

    entries = root.findall(_tag("entry"))
    assert len(entries) == 2

    first, second = entries
    assert first.findtext(_tag("id")) == "tag:nvfeed,2026:vscode:1.96.2:1"
    assert first.findtext(_tag("title")) == "Visual Studio Code 1.96.2"
    assert first.findtext(_tag("updated")) == "2026-12-02T12:00:00Z"
    first_link = first.find(_tag("link"))
    assert first_link is not None
    assert first_link.attrib["href"] == "https://github.com/microsoft/vscode/releases/tag/1.96.2"
    first_cats = [el.attrib["term"] for el in first.findall(_tag("category"))]
    assert first_cats == ["dev", "editor"]
    first_summary = first.findtext(_tag("summary")) or ""
    assert "1.95.0 -> 1.96.2" in first_summary

    assert second.findtext(_tag("id")) == "tag:nvfeed,2026:uv:0.5.10:2"
    assert second.findtext(_tag("title")) == "uv 0.5.10"
    assert second.findtext(_tag("updated")) == "2026-12-01T10:30:00Z"
    second_link = second.find(_tag("link"))
    assert second_link is not None
    assert second_link.attrib["href"] == "http://localhost:8000/v1/pkg/uv.json"
    assert second.findall(_tag("category")) == []
    second_summary = second.findtext(_tag("summary")) or ""
    assert "0.5.10" in second_summary
    assert "initial" in second_summary.lower()


def test_render_atom_feed_escapes_xml_characters() -> None:
    events = [
        ReleaseEvent(
            id=9,
            pkg_id="pkg&one",
            pkg_name="Tool <Alpha> & Beta",
            tags=["tools & utils", ""],
            old_version="1.0",
            new_version="2.0+rc1",
            url="https://example.com/release?a=1&b=2",
            detected_at=datetime(2026, 5, 1, 0, 0, 0, tzinfo=timezone.utc),
        )
    ]

    xml_str = render_atom_feed(
        title="Feed <Test> & Co",
        feed_url="/feeds/atom.xml",
        site_url="https://nv.example.com/",
        events=events,
    )
    root = ET.fromstring(xml_str)
    assert root.findtext(_tag("title")) == "Feed <Test> & Co"
    assert root.findtext(_tag("id")) == "tag:nvfeed,2026:feed:feeds/atom.xml"
    entry = root.find(_tag("entry"))
    assert entry is not None
    assert entry.findtext(_tag("title")) == "Tool <Alpha> & Beta 2.0+rc1"
    assert [el.attrib["term"] for el in entry.findall(_tag("category"))] == ["tools & utils"]
