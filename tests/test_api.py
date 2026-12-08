"""Integration tests for the read-only FastAPI HTTP API and Web dashboard."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import xml.etree.ElementTree as ET

import httpx
import pytest
import pytest_asyncio

from nvfeed.api import create_app
from nvfeed.db import Database
from nvfeed.feeds import ATOM_NS
from nvfeed.models import CheckResult, MergedPackageConfig
from nvfeed.settings import AppSettings, ServerSettings


@pytest_asyncio.fixture
async def api_env(tmp_path: Path):
    db = Database(tmp_path / "nvfeed.db")
    await db.init()

    configs = {
        "vscode": MergedPackageConfig(
            id="vscode",
            name="Visual Studio Code",
            source="github",
            category="dev",
            homepage="https://code.visualstudio.com/",
            tags=["editor", "ide"],
            interval_seconds=3600,
            notify_groups=["default"],
        ),
        "uv": MergedPackageConfig(
            id="uv",
            name="uv",
            source="pypi",
            category="python",
            homepage="https://docs.astral.sh/uv/",
            tags=["cli", "packaging"],
            interval_seconds=3600,
            notify_groups=["default"],
        ),
        "caddy": MergedPackageConfig(
            id="caddy",
            name="Caddy",
            source="github",
            category="infra",
            homepage="https://caddyserver.com/",
            tags=["web", "cli"],
            interval_seconds=3600,
            notify_groups=[],
        ),
        "neovim": MergedPackageConfig(
            id="neovim",
            name="Neovim",
            source="github",
            category="dev",
            homepage=None,
            tags=["editor"],
            interval_seconds=3600,
            notify_groups=[],
        ),
    }
    await db.sync_packages(configs)

    t1 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    t2 = t1 + timedelta(hours=2)

    # vscode: 1.95.0 -> 1.96.2 (ok)
    await db.record_check_result(
        CheckResult(
            pkg_id="vscode",
            ok=True,
            version="1.95.0",
            raw_version="v1.95.0",
            url="https://github.com/microsoft/vscode/releases/tag/1.95.0",
            checked_at=t1,
        ),
        configs["vscode"],
        notify_on_init=True,
        failure_alert_threshold=3,
    )
    await db.record_check_result(
        CheckResult(
            pkg_id="vscode",
            ok=True,
            version="1.96.2",
            raw_version="v1.96.2",
            url="https://github.com/microsoft/vscode/releases/tag/1.96.2",
            extra={"gitref": "refs/tags/1.96.2"},
            checked_at=t2,
        ),
        configs["vscode"],
        notify_on_init=False,
        failure_alert_threshold=3,
    )

    # uv: initial 0.5.10 (ok), then 1 failure -> stale (retaining 0.5.10)
    await db.record_check_result(
        CheckResult(
            pkg_id="uv",
            ok=True,
            version="0.5.10",
            raw_version="0.5.10",
            url="https://pypi.org/project/uv/0.5.10/",
            checked_at=t1,
        ),
        configs["uv"],
        notify_on_init=True,
        failure_alert_threshold=3,
    )
    await db.record_check_result(
        CheckResult(
            pkg_id="uv",
            ok=False,
            error="timeout",
            checked_at=t2,
        ),
        configs["uv"],
        notify_on_init=False,
        failure_alert_threshold=3,
    )

    # caddy: 2 consecutive failures with threshold=2 -> error
    for idx in range(2):
        await db.record_check_result(
            CheckResult(
                pkg_id="caddy",
                ok=False,
                error="rate limited",
                checked_at=t1 + timedelta(minutes=idx * 10),
            ),
            configs["caddy"],
            notify_on_init=False,
            failure_alert_threshold=2,
        )

    # neovim remains pending (never checked)

    settings = AppSettings(
        server=ServerSettings(
            site_title="Test nvfeed",
            base_url="http://testserver",
        )
    )
    app = create_app(db=db, settings=settings)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield app, client

    await db.close()


@pytest.mark.asyncio
async def test_index_stats_and_cors(api_env) -> None:
    _app, client = api_env

    missing_health = await client.get("/health")
    assert missing_health.status_code == 404

    resp = await client.get("/v1/index.json")
    assert resp.status_code == 200
    data = resp.json()
    assert data["stats"]["total"] == 4
    assert data["stats"]["ok"] == 1
    assert data["stats"]["stale"] == 1
    assert data["stats"]["error"] == 1
    assert data["stats"]["pending"] == 1

    preflight = await client.options(
        "/v1/all.json",
        headers={
            "Origin": "https://example.org",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers.get("access-control-allow-origin") == "*"
    allowed = preflight.headers.get("access-control-allow-methods", "")
    assert "GET" in allowed
    assert "HEAD" in allowed


@pytest.mark.asyncio
async def test_strictly_readonly_rejects_mutations(api_env) -> None:
    app, client = api_env
    for route in app.routes:
        methods = getattr(route, "methods", None)
        if methods is not None:
            assert methods <= {"GET", "HEAD", "OPTIONS"}

    paths = [
        "/",
        "/favicon.ico",
        "/static/style.css",
        "/static/app.js",
        "/static/favicon.svg",
        "/v1/all.json",
        "/v1/index.json",
        "/v1/pkg/vscode.json",
        "/v1/sub.json",
        "/feeds/atom.xml",
    ]
    for path in paths:
        head_resp = await client.head(path)
        assert head_resp.status_code == 200, f"HEAD {path} returned {head_resp.status_code}"
        assert head_resp.content == b""

        for method in ("POST", "PUT", "PATCH", "DELETE"):
            resp = await client.request(method, path)
            assert resp.status_code == 405, f"{method} {path} returned {resp.status_code}"


@pytest.mark.asyncio
async def test_dashboard_html_is_self_contained_and_readonly(api_env) -> None:
    app, client = api_env

    # Add a 4th release event so we can verify recent updates table caps at 3 rows.
    await app.state.db.record_check_result(
        CheckResult(
            pkg_id="neovim",
            ok=True,
            version="0.11.0",
            raw_version="v0.11.0",
            url="https://github.com/neovim/neovim/releases/tag/v0.11.0",
            checked_at=datetime(2026, 12, 1, 14, 0, 0, tzinfo=timezone.utc),
        ),
        MergedPackageConfig(
            id="neovim",
            name="Neovim",
            source="github",
            category="dev",
            homepage=None,
            tags=["editor"],
            interval_seconds=3600,
            notify_groups=[],
        ),
        notify_on_init=False,
        failure_alert_threshold=3,
    )

    resp = await client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "Accept-Language" in resp.headers.get("vary", "")

    html = resp.text
    assert '<html lang="en">' in html
    assert "Test nvfeed" in html
    assert "Visual Studio Code" in html
    assert "1.96.2" in html
    assert "/v1/all.json" in html
    assert "/v1/index.json" in html
    assert "/feeds/atom.xml" in html
    assert "/feeds/all.xml" not in html
    assert "/v1/badges/" not in html
    assert 'href="/health"' not in html

    # Layout: no Read-Only badge, no overview stats grid, no lang toggle, no duplicate Atom button
    assert "Read-Only" not in html
    assert "stats-grid" not in html
    assert 'id="status-filter"' in html
    assert "js-status-badge" in html
    assert "rate limited" not in html
    assert 'el.setAttribute("title", ts)' not in html
    assert 'id="lang-toggle"' not in html
    assert "subscribe_atom" not in html
    assert html.index('id="recent-releases"') < html.index('id="all-packages"')
    assert 'id="recent-range-tabs"' in html
    assert 'id="recent-range-select"' in html
    assert '<option value="since_yesterday" selected>' in html
    assert 'id="recent-collapse-toggle"' in html
    assert 'id="recent-body"' in html
    assert (
        'class="range-tab active" role="tab" aria-selected="true" data-range="since_yesterday"'
        in html
    )
    for range_key in ("since_yesterday", "today", "yesterday", "3d", "7d", "30d"):
        assert f'data-range="{range_key}"' in html
    assert "Since Yesterday" in html
    assert "Last 30 Days" in html

    # Icon-only controls grouped together on the right (RSS + Docs + Theme), modal, favicon, sticky footer
    assert 'id="atom-link"' in html
    assert 'id="docs-toggle"' in html
    assert 'id="docs-modal"' in html
    assert html.index('class="quick-links"') < html.index('class="controls"')
    assert html.index('class="controls"') < html.index('id="atom-link"') < html.index('id="docs-toggle"') < html.index('id="theme-toggle"')
    assert 'rel="icon"' in html
    assert "/static/favicon.svg?v=" in html
    assert "/static/style.css?v=" in html
    assert "/static/app.js?v=" in html
    assert "Recent Updates" in html
    assert 'href="https://github.com/microsoft/vscode/releases/tag/1.96.2" target="_blank" rel="noopener noreferrer">1.96.2</a>' in html
    recent_section = html[html.index('id="recent-releases"') : html.index('id="all-packages"')]
    assert "<th>Category / Tags</th>" in recent_section
    assert '<span class="tag-pill">#editor</span>' in recent_section
    assert 'href="https://code.visualstudio.com/"' in recent_section
    assert ">Release<" not in html
    assert "Checked At" in html
    assert "Updated At" not in html
    # caddy has never succeeded (updated_at is None) but was checked at 10:10Z
    assert 'data-ts="2026-12-01T10:10:00Z"' in html
    assert "Powered by" in html
    assert "https://github.com/CAB233/nvfeed" in html
    assert "nvchecker" in html
    assert "最近更新" not in html

    # Static assets: versioned immutable cache, ETag/304, and whitelist 404
    import re

    for asset_name, expected_ct in (
        ("style.css", "text/css"),
        ("app.js", "text/javascript"),
        ("favicon.svg", "image/svg+xml"),
    ):
        match = re.search(rf"/static/{re.escape(asset_name)}\?v=([0-9a-f]{{8}})", html)
        assert match is not None, f"Missing versioned URL for {asset_name}"
        ver_url = match.group(0)

        asset_resp = await client.get(ver_url)
        assert asset_resp.status_code == 200
        assert expected_ct in asset_resp.headers["content-type"]
        assert "immutable" in asset_resp.headers["cache-control"]
        etag = asset_resp.headers.get("etag")
        assert etag is not None

        not_mod = await client.get(ver_url, headers={"If-None-Match": etag})
        assert not_mod.status_code == 304
        assert not_mod.content == b""

        unversioned = await client.get(f"/static/{asset_name}")
        assert unversioned.status_code == 200
        assert "immutable" not in unversioned.headers["cache-control"]

        if asset_name == "style.css":
            assert "margin-top: auto;" in asset_resp.text
            assert ".range-tabs" in asset_resp.text
            assert ".range-select" in asset_resp.text
        elif asset_name == "app.js":
            assert 'el.setAttribute("title", ts)' not in asset_resp.text
            assert "applyRecentRange" in asset_resp.text
            assert "recent-range-select" in asset_resp.text
            assert "nvfeed-recent-collapsed" in asset_resp.text

    missing_static = await client.get("/static/missing.css")
    assert missing_static.status_code == 404

    # Server-side i18n via Accept-Language avoids initial language flash
    zh_resp = await client.get("/", headers={"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})
    assert zh_resp.status_code == 200
    assert "Accept-Language" in zh_resp.headers.get("vary", "")
    zh_html = zh_resp.text
    assert '<html lang="zh-CN">' in zh_html
    assert "最近更新" in zh_html
    assert "昨天至今" in zh_html
    assert "今天" in zh_html
    assert "昨天" in zh_html
    assert "近三天" in zh_html
    assert "最近一周" in zh_html
    assert "近30天" in zh_html
    assert "检查时间" in zh_html
    assert "更新时间" not in zh_html
    assert "全部软件包" in zh_html
    assert "共 4 个软件包" in zh_html
    assert "驱动" in zh_html
    assert "Recent Updates" not in zh_html

    en_pref_resp = await client.get("/", headers={"Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8"})
    assert en_pref_resp.status_code == 200
    assert '<html lang="en">' in en_pref_resp.text
    assert "Recent Updates" in en_pref_resp.text

    fav_resp = await client.get("/favicon.ico")
    assert fav_resp.status_code == 200
    assert "image/svg+xml" in fav_resp.headers["content-type"]
    assert "<svg" in fav_resp.text

    # Strictly read-only & zero external CDN dependencies
    lowered = html.lower()
    assert "<form" not in lowered
    assert "cdn." not in lowered
    assert "unpkg.com" not in lowered
    assert "jsdelivr" not in lowered


@pytest.mark.asyncio
async def test_dashboard_recent_events_window(tmp_path: Path) -> None:
    db = Database(tmp_path / "nvfeed.db")
    await db.init()
    try:
        cfg = MergedPackageConfig(
            id="demo",
            name="Demo",
            source="github",
            category="dev",
            homepage=None,
            tags=[],
            interval_seconds=3600,
            notify_groups=[],
        )
        await db.sync_packages({"demo": cfg})

        now = datetime.now(timezone.utc)
        old_ts = now - timedelta(days=45)
        versions = [
            ("0.0.1", old_ts - timedelta(days=1)),
            ("0.1.0", old_ts),
            ("0.2.0", now - timedelta(days=25)),
            ("0.3.0", now - timedelta(days=10)),
            ("0.4.0", now - timedelta(days=2)),
            ("0.5.0", now - timedelta(hours=1)),
        ]
        for ver, ts in versions:
            await db.record_check_result(
                CheckResult(pkg_id="demo", ok=True, version=ver, checked_at=ts),
                cfg,
                notify_on_init=True,
                failure_alert_threshold=3,
            )

        settings = AppSettings(
            server=ServerSettings(site_title="Window Test", base_url="http://testserver")
        )
        app = create_app(db=db, settings=settings)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            resp = await client.get("/")
            assert resp.status_code == 200
            html = resp.text
            # 4 events within 31 days are rendered (not capped at 3); 45-day-old events are excluded
            assert html.count('class="recent-row"') == 4
            assert ">0.5.0<" in html
            assert ">0.4.0<" in html
            assert ">0.3.0<" in html
            assert ">0.2.0<" in html
            assert ">0.0.1<" not in html

            # Atom feed still includes all 6 events regardless of dashboard window
            atom_resp = await client.get("/feeds/atom.xml")
            assert atom_resp.status_code == 200
            root = ET.fromstring(atom_resp.text)
            assert len(root.findall(f"{{{ATOM_NS}}}entry")) == 6
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_pkg_all_and_index_json_schemas(api_env) -> None:
    _app, client = api_env

    pkg_resp = await client.get("/v1/pkg/vscode.json")
    assert pkg_resp.status_code == 200
    pkg_data = pkg_resp.json()
    assert pkg_data == {
        "schema_version": 1,
        "id": "vscode",
        "name": "Visual Studio Code",
        "version": "1.96.2",
        "raw_version": "v1.96.2",
        "source": "github",
        "category": "dev",
        "tags": ["editor", "ide"],
        "homepage": "https://code.visualstudio.com/",
        "url": "https://github.com/microsoft/vscode/releases/tag/1.96.2",
        "status": "ok",
        "updated_at": "2026-12-01T12:00:00Z",
        "checked_at": "2026-12-01T12:00:00Z",
        "extra": {"gitref": "refs/tags/1.96.2"},
    }

    missing_resp = await client.get("/v1/pkg/does-not-exist.json")
    assert missing_resp.status_code == 404

    all_resp = await client.get("/v1/all.json")
    assert all_resp.status_code == 200
    all_data = all_resp.json()
    assert all_data["schema_version"] == 1
    assert all_data["count"] == 4
    assert isinstance(all_data["generated_at"], str)
    assert set(all_data["packages"].keys()) == {"vscode", "uv", "caddy", "neovim"}
    assert all_data["packages"]["vscode"] == pkg_data
    # Stale package keeps last known good version
    assert all_data["packages"]["uv"]["version"] == "0.5.10"
    assert all_data["packages"]["uv"]["status"] == "stale"

    index_resp = await client.get("/v1/index.json")
    assert index_resp.status_code == 200
    index_data = index_resp.json()
    assert index_data["schema_version"] == 1
    assert index_data["site_title"] == "Test nvfeed"
    assert set(index_data["categories"]) == {"dev", "python", "infra"}
    by_id = {item["id"]: item for item in index_data["packages"]}
    assert by_id["vscode"]["json_url"] == "http://testserver/v1/pkg/vscode.json"
    assert "badge_url" not in by_id["vscode"]

    badge_removed = await client.get("/v1/badges/vscode.json")
    assert badge_removed.status_code == 404


@pytest.mark.asyncio
async def test_sub_json_filtering(api_env) -> None:
    _app, client = api_env

    r_ids = await client.get("/v1/sub.json?ids=vscode,uv")
    assert r_ids.status_code == 200
    assert r_ids.json()["count"] == 2
    assert set(r_ids.json()["packages"].keys()) == {"vscode", "uv"}

    r_cat = await client.get("/v1/sub.json?category=dev")
    assert r_cat.status_code == 200
    assert set(r_cat.json()["packages"].keys()) == {"vscode", "neovim"}

    r_tag = await client.get("/v1/sub.json?tag=cli")
    assert r_tag.status_code == 200
    assert set(r_tag.json()["packages"].keys()) == {"uv", "caddy"}

    r_status = await client.get("/v1/sub.json?status=error")
    assert r_status.status_code == 200
    assert set(r_status.json()["packages"].keys()) == {"caddy"}

    r_none = await client.get("/v1/sub.json?ids=unknown")
    assert r_none.status_code == 200
    assert r_none.json()["count"] == 0
    assert r_none.json()["packages"] == {}


@pytest.mark.asyncio
async def test_etag_and_304_not_modified(api_env) -> None:
    _app, client = api_env
    endpoints = [
        "/v1/pkg/vscode.json",
        "/v1/all.json",
        "/v1/index.json",
        "/v1/sub.json?ids=vscode",
    ]
    for endpoint in endpoints:
        first = await client.get(endpoint)
        assert first.status_code == 200
        etag = first.headers.get("etag")
        assert etag is not None
        assert first.headers.get("cache-control") == "public, max-age=60"

        not_modified = await client.get(endpoint, headers={"If-None-Match": etag})
        assert not_modified.status_code == 304
        assert not_modified.headers.get("etag") == etag
        assert not_modified.headers.get("cache-control") == "public, max-age=60"
        assert not_modified.content == b""

        weak_match = await client.get(endpoint, headers={"If-None-Match": f"W/{etag}"})
        assert weak_match.status_code == 304

        mismatch = await client.get(endpoint, headers={"If-None-Match": '"different-etag"'})
        assert mismatch.status_code == 200


@pytest.mark.asyncio
async def test_atom_feeds_endpoints(api_env) -> None:
    _app, client = api_env
    entry_tag = f"{{{ATOM_NS}}}entry"
    title_tag = f"{{{ATOM_NS}}}title"
    updated_tag = f"{{{ATOM_NS}}}updated"

    r_all = await client.get("/feeds/atom.xml")
    assert r_all.status_code == 200
    assert r_all.headers["content-type"] == "application/atom+xml; charset=utf-8"
    root_all = ET.fromstring(r_all.text)
    assert len(root_all.findall(entry_tag)) == 3

    r_cat = await client.get("/feeds/category/python.xml")
    assert r_cat.status_code == 200
    root_cat = ET.fromstring(r_cat.text)
    cat_entries = root_cat.findall(entry_tag)
    assert len(cat_entries) == 1
    assert cat_entries[0].findtext(title_tag) == "uv 0.5.10"

    r_sub = await client.get("/feeds/sub.xml?ids=uv")
    assert r_sub.status_code == 200
    root_sub = ET.fromstring(r_sub.text)
    sub_entries = root_sub.findall(entry_tag)
    assert len(sub_entries) == 1
    assert sub_entries[0].findtext(title_tag) == "uv 0.5.10"

    r_empty = await client.get("/feeds/sub.xml?ids=nonexistent")
    assert r_empty.status_code == 200
    root_empty = ET.fromstring(r_empty.text)
    assert root_empty.findall(entry_tag) == []
    assert root_empty.findtext(updated_tag) == "1970-01-01T00:00:00Z"


@pytest.mark.asyncio
async def test_hot_reloaded_settings_on_app_state(api_env) -> None:
    app, client = api_env

    app.state.settings = AppSettings(
        server=ServerSettings(
            site_title="Reloaded Title",
            base_url="https://feed.example.com",
        )
    )

    idx_resp = await client.get("/v1/index.json")
    assert idx_resp.status_code == 200
    idx_data = idx_resp.json()
    assert idx_data["site_title"] == "Reloaded Title"
    assert any(
        pkg["json_url"] == "https://feed.example.com/v1/pkg/vscode.json"
        for pkg in idx_data["packages"]
    )

    html_resp = await client.get("/")
    assert html_resp.status_code == 200
    assert "Reloaded Title" in html_resp.text
