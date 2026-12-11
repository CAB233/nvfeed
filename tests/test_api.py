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
from nvfeed.i18n import DASHBOARD_I18N, format_pkg_count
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
            homepage="https://code.visualstudio.com/",
            tags=["editor", "ide"],
            interval_seconds=3600,
            notify_groups=["default"],
        ),
        "uv": MergedPackageConfig(
            id="uv",
            name="uv",
            source="pypi",
            homepage="https://docs.astral.sh/uv/",
            tags=["cli", "packaging"],
            interval_seconds=3600,
            notify_groups=["default"],
        ),
        "caddy": MergedPackageConfig(
            id="caddy",
            name="Caddy",
            source="github",
            homepage="https://caddyserver.com/",
            tags=["web", "cli"],
            interval_seconds=3600,
            notify_groups=[],
        ),
        "neovim": MergedPackageConfig(
            id="neovim",
            name="Neovim",
            source="github",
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
        "/apple-touch-icon.png",
        "/site.webmanifest",
        "/static/style.css",
        "/static/app.js",
        "/static/favicon.svg",
        "/static/favicon.ico",
        "/static/favicon-96x96.png",
        "/static/apple-touch-icon.png",
        "/static/web-app-manifest-192x192.png",
        "/static/web-app-manifest-512x512.png",
        "/static/site.webmanifest",
        "/v1/all.json",
        "/v1/index.json",
        "/v1/pkg/vscode.json",
        "/v1/sub.json",
        "/feeds/atom.xml",
        "/feeds/tag/cli.xml",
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
    assert 'id="format-tabs"' in html
    assert 'class="format-tabs" id="format-tabs" role="group" aria-label="Format"' in html
    assert (
        '<button type="button" class="format-tab active" data-format="json" aria-pressed="true">JSON</button>'
        in html
    )
    assert (
        '<button type="button" class="format-tab" data-format="rss" aria-pressed="false">RSS</button>'
        in html
    )
    assert 'id="format-select"' not in html
    assert 'class="format-control"' not in html
    assert 'class="toolbar-label"' not in html
    assert 'id="tag-filter"' not in html
    assert 'id="category-filter"' not in html
    assert 'id="status-filter"' in html
    assert 'class="search-box"' in html
    assert 'id="search-clear"' in html
    assert 'class="search-clear-btn"' in html
    assert 'title="Clear search"' in html
    assert 'aria-label="Clear search"' in html
    assert 'id="sub-format-label"' not in html
    assert 'id="sub-url"' in html
    assert 'class="sub-actions"' in html
    assert 'id="copy-sub-url"' in html
    assert 'id="clear-selection"' in html
    assert 'title="Clear"' in html
    assert 'aria-label="Clear"' in html
    assert "built-in method" not in html
    assert 'id="sub-rss-url"' not in html
    assert 'id="sub-json-url"' not in html
    assert 'id="copy-sub-rss"' not in html
    assert 'id="copy-sub-json"' not in html
    assert 'data-tag-json-title="Tag JSON subscription"' in html
    assert 'data-tag-feed-title="Tag Atom feed"' in html
    assert 'data-copy-endpoint-json="Copy JSON URL"' in html
    assert 'data-copy-endpoint-rss="Copy RSS URL"' in html
    assert "cat-pill" not in html
    assert "/feeds/category/" not in html
    assert "/feeds/tag/{tag}.xml" in html
    assert "<code>/feeds/sub.xml</code>" in html
    assert "data-tags=" not in html
    assert "data-category=" not in html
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
    assert 'id="json-all-link"' in html
    assert 'href="/v1/all.json"' in html
    assert 'class="quick-links"' not in html
    assert "chip-link" not in html
    assert "JSON Index" not in html
    assert html.index('class="controls"') < html.index('id="json-all-link"') < html.index('id="atom-link"') < html.index('id="docs-toggle"') < html.index('id="theme-toggle"')
    assert 'rel="icon" type="image/png" href="/static/favicon-96x96.png?v=' in html
    assert 'sizes="96x96"' in html
    assert 'rel="icon" type="image/svg+xml" href="/static/favicon.svg?v=' in html
    assert 'rel="shortcut icon" href="/favicon.ico?v=' in html
    assert 'rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png?v=' in html
    assert '<meta name="apple-mobile-web-app-title" content="Test nvfeed" />' in html
    assert 'rel="manifest" href="/site.webmanifest?v=' in html
    assert '<meta name="theme-color" content="#f6f8fa" media="(prefers-color-scheme: light)" />' in html
    assert '<meta name="theme-color" content="#0d1117" media="(prefers-color-scheme: dark)" />' in html
    assert "/static/style.css?v=" in html
    assert "/static/app.js?v=" in html
    assert "Recent Updates" in html
    assert 'href="https://github.com/microsoft/vscode/releases/tag/1.96.2" target="_blank" rel="noopener noreferrer">1.96.2</a>' in html
    recent_section = html[html.index('id="recent-releases"') : html.index('id="all-packages"')]
    packages_section = html[html.index('id="all-packages"') : html.index('<footer class="footer">')]
    packages_table = packages_section[packages_section.index('id="packages-table"') :]
    footer_section = html[html.index('<footer class="footer">') : html.index('</footer>')]
    docs_section = html[html.index('id="docs-modal"') :]
    assert "<th>Tags</th>" in recent_section
    assert "Category" not in html
    assert 'id="format-tabs"' in packages_section[: packages_section.index('class="toolbar"')]
    assert 'id="visible-count"' not in html
    assert 'id="tracked-count"' not in packages_section
    assert 'class="footer-credit"' in footer_section
    assert (
        '<span class="count-note footer-count" id="tracked-count">'
        "Tracking releases for 4 projects</span>"
        in footer_section
    )
    assert footer_section.index('id="tracked-count"') < footer_section.index(
        'class="footer-credit"'
    )
    for section in (recent_section, packages_section):
        assert 'class="tag-pill"' in section
        assert 'href="/v1/sub.json?tag=editor"' in section
        assert 'data-json-path="/v1/sub.json?tag=editor"' in section
        assert 'data-rss-path="/feeds/tag/editor.xml"' in section
        assert 'title="Tag JSON subscription"' in section
        assert ">#editor</a>" in section
    assert 'class="icon-btn copy-btn copy-icon-btn"' in packages_table
    assert 'data-json-path="/v1/pkg/vscode.json"' in packages_table
    assert 'data-rss-path="/feeds/sub.xml?ids=vscode"' in packages_table
    assert 'data-path="/v1/pkg/vscode.json"' in packages_table
    assert 'class="copy-icon-default"' in packages_table
    assert 'class="copy-icon-check"' in packages_table
    assert ">JSON</button>" not in packages_table
    assert ">RSS</button>" not in packages_table
    sub_builder_section = packages_section[
        packages_section.index('id="sub-builder"') : packages_section.index('class="table-wrap"')
    ]
    sub_actions_section = sub_builder_section[
        sub_builder_section.index('class="sub-actions"') :
    ]
    assert 'id="sub-format-label"' not in sub_builder_section
    assert '<code id="sub-url"></code>' in sub_actions_section
    assert 'class="icon-btn copy-icon-btn"' in sub_actions_section
    assert 'id="copy-sub-url"' in sub_actions_section
    assert 'class="icon-btn sub-icon-btn"' in sub_actions_section
    assert 'id="clear-selection"' in sub_actions_section
    assert 'title="Clear"' in sub_actions_section
    assert 'aria-label="Clear"' in sub_actions_section
    assert ">Clear</button>" not in sub_actions_section
    assert (
        sub_actions_section.index('id="sub-url"')
        < sub_actions_section.index('id="copy-sub-url"')
        < sub_actions_section.index('id="clear-selection"')
    )
    assert 'class="icon-btn docs-sample copy-icon-btn"' in docs_section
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
        ("favicon-96x96.png", "image/png"),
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
            assert ".range-tabs,\n.format-tabs" in asset_resp.text
            assert ".range-tab,\n.format-tab" in asset_resp.text
            assert ".range-select" in asset_resp.text
            assert ".footer-credit" in asset_resp.text
            assert ".footer-count" in asset_resp.text
            assert ".format-control" not in asset_resp.text
            assert ".toolbar-label" not in asset_resp.text
            assert ".copy-icon-btn" in asset_resp.text
            assert ".sub-icon-btn" in asset_resp.text
            assert ".sub-actions" in asset_resp.text
            assert ".search-box" in asset_resp.text
            assert ".search-clear-btn" in asset_resp.text
            assert "-webkit-search-cancel-button" in asset_resp.text
            assert ".cat-pill" not in asset_resp.text
        elif asset_name == "app.js":
            assert 'el.setAttribute("title", ts)' not in asset_resp.text
            assert "format-tabs" in asset_resp.text
            assert "format-select" not in asset_resp.text
            assert "applySubscriptionFormat" in asset_resp.text
            assert "sub-format-label" not in asset_resp.text
            assert "subFormatLabel" not in asset_resp.text
            assert "search-clear" in asset_resp.text
            assert "updateSearchClear" in asset_resp.text
            assert "copy-icon-btn" in asset_resp.text
            assert "copy-sub-url" in asset_resp.text
            assert "tag-filter" not in asset_resp.text
            assert "category-filter" not in asset_resp.text
            assert "visible-count" not in asset_resp.text
            assert "formatPkgCount" not in asset_resp.text
            assert "visibleCountEl" not in asset_resp.text
            assert "applyRecentRange" in asset_resp.text
            assert "recent-range-select" in asset_resp.text
            assert "nvfeed-recent-collapsed" in asset_resp.text
        elif asset_name == "favicon-96x96.png":
            assert asset_resp.content.startswith(b"\x89PNG\r\n\x1a\n")
            assert int.from_bytes(asset_resp.content[16:20], "big") == 96
            assert int.from_bytes(asset_resp.content[20:24], "big") == 96
            assert asset_resp.content[25] == 6  # RGBA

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
    assert "近 3 天" in zh_html
    assert "近 7 天" in zh_html
    assert "近 30 天" in zh_html
    assert "检查时间" in zh_html
    assert "更新时间" not in zh_html
    assert "全部软件包" in zh_html
    assert "<th>标签</th>" in zh_html
    assert 'class="format-tabs" id="format-tabs" role="group" aria-label="订阅形式"' in zh_html
    assert (
        '<button type="button" class="format-tab active" data-format="json" aria-pressed="true">JSON</button>'
        in zh_html
    )
    assert (
        '<button type="button" class="format-tab" data-format="rss" aria-pressed="false">RSS</button>'
        in zh_html
    )
    assert 'id="format-select"' not in zh_html
    assert "订阅形式：" not in zh_html
    assert "复制 JSON 链接" in zh_html
    assert "标签 JSON 订阅" in zh_html
    assert 'title="清空搜索"' in zh_html
    assert 'aria-label="清空搜索"' in zh_html
    assert 'id="clear-selection"' in zh_html
    assert 'title="清空"' in zh_html
    assert 'aria-label="清空"' in zh_html
    assert ">清空</button>" not in zh_html
    assert "built-in method" not in zh_html
    assert "全部标签" not in zh_html
    assert "分类" not in zh_html
    zh_footer = zh_html[zh_html.index('<footer class="footer">') : zh_html.index('</footer>')]
    assert 'id="visible-count"' not in zh_html
    assert (
        '<span class="count-note footer-count" id="tracked-count">'
        "正在追踪 4 个项目的版本更新</span>"
        in zh_footer
    )
    assert zh_footer.index('id="tracked-count"') < zh_footer.index('class="footer-credit"')
    assert "驱动" in zh_footer
    assert "Recent Updates" not in zh_html

    en_pref_resp = await client.get("/", headers={"Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8"})
    assert en_pref_resp.status_code == 200
    assert '<html lang="en">' in en_pref_resp.text
    assert "Recent Updates" in en_pref_resp.text

    fav_resp = await client.get("/favicon.ico")
    assert fav_resp.status_code == 200
    assert "image/x-icon" in fav_resp.headers["content-type"]
    assert fav_resp.headers.get("cache-control") == "public, max-age=86400"
    assert fav_resp.content[:4] == b"\x00\x00\x01\x00"
    assert int.from_bytes(fav_resp.content[4:6], "little") == 3
    fav_etag = fav_resp.headers.get("etag")
    assert fav_etag is not None
    fav_304 = await client.get("/favicon.ico", headers={"If-None-Match": fav_etag})
    assert fav_304.status_code == 304
    assert fav_304.content == b""

    apple_resp = await client.get("/apple-touch-icon.png")
    assert apple_resp.status_code == 200
    assert "image/png" in apple_resp.headers["content-type"]
    assert apple_resp.headers.get("cache-control") == "public, max-age=86400"
    assert apple_resp.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert int.from_bytes(apple_resp.content[16:20], "big") == 180
    assert int.from_bytes(apple_resp.content[20:24], "big") == 180
    assert apple_resp.content[25] == 2  # opaque RGB (no alpha for iOS)
    apple_etag = apple_resp.headers.get("etag")
    assert apple_etag is not None
    apple_304 = await client.get("/apple-touch-icon.png", headers={"If-None-Match": apple_etag})
    assert apple_304.status_code == 304
    assert apple_304.content == b""

    manifest_resp = await client.get("/site.webmanifest")
    assert manifest_resp.status_code == 200
    assert "application/manifest+json" in manifest_resp.headers["content-type"]
    assert manifest_resp.headers.get("cache-control") == "public, max-age=86400"
    manifest_etag = manifest_resp.headers.get("etag")
    assert manifest_etag is not None
    manifest_304 = await client.get(
        "/site.webmanifest", headers={"If-None-Match": manifest_etag}
    )
    assert manifest_304.status_code == 304
    assert manifest_304.content == b""

    manifest_data = manifest_resp.json()
    assert manifest_data["name"] == "nvfeed"
    assert manifest_data["short_name"] == "nvfeed"
    assert manifest_data["display"] == "standalone"
    icons_by_size = {icon["sizes"]: icon for icon in manifest_data["icons"]}
    assert set(icons_by_size.keys()) == {"192x192", "512x512"}
    for expected_dim in (192, 512):
        icon = icons_by_size[f"{expected_dim}x{expected_dim}"]
        assert icon["src"] == f"/static/web-app-manifest-{expected_dim}x{expected_dim}.png"
        assert icon["type"] == "image/png"
        icon_resp = await client.get(icon["src"])
        assert icon_resp.status_code == 200
        assert "image/png" in icon_resp.headers["content-type"]
        assert icon_resp.content.startswith(b"\x89PNG\r\n\x1a\n")
        assert int.from_bytes(icon_resp.content[16:20], "big") == expected_dim
        assert int.from_bytes(icon_resp.content[20:24], "big") == expected_dim
        icon_etag = icon_resp.headers.get("etag")
        assert icon_etag is not None
        icon_304 = await client.get(icon["src"], headers={"If-None-Match": icon_etag})
        assert icon_304.status_code == 304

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
    assert "category" not in pkg_data
    assert pkg_data == {
        "schema_version": 1,
        "id": "vscode",
        "name": "Visual Studio Code",
        "version": "1.96.2",
        "raw_version": "v1.96.2",
        "source": "github",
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
    assert all("category" not in pkg for pkg in all_data["packages"].values())
    # Stale package keeps last known good version
    assert all_data["packages"]["uv"]["version"] == "0.5.10"
    assert all_data["packages"]["uv"]["status"] == "stale"

    index_resp = await client.get("/v1/index.json")
    assert index_resp.status_code == 200
    index_data = index_resp.json()
    assert index_data["schema_version"] == 1
    assert index_data["site_title"] == "Test nvfeed"
    assert index_data["tags"] == ["cli", "editor", "ide", "packaging", "web"]
    assert "categories" not in index_data
    by_id = {item["id"]: item for item in index_data["packages"]}
    assert by_id["vscode"]["json_url"] == "http://testserver/v1/pkg/vscode.json"
    assert by_id["vscode"]["tags"] == ["editor", "ide"]
    assert all("category" not in item for item in index_data["packages"])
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
    assert all("category" not in pkg for pkg in r_ids.json()["packages"].values())

    r_tag = await client.get("/v1/sub.json?tag=cli")
    assert r_tag.status_code == 200
    tag_pkgs = r_tag.json()["packages"]
    assert set(tag_pkgs.keys()) == {"uv", "caddy"}
    assert tag_pkgs["uv"]["version"] == "0.5.10"
    assert tag_pkgs["uv"]["tags"] == ["cli", "packaging"]
    assert all("category" not in pkg for pkg in tag_pkgs.values())

    r_tag_partial = await client.get("/v1/sub.json?tag=c")
    assert r_tag_partial.status_code == 200
    assert r_tag_partial.json()["count"] == 0
    assert r_tag_partial.json()["packages"] == {}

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
        "/feeds/tag/cli.xml",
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

    category_tag = f"{{{ATOM_NS}}}category"

    r_all = await client.get("/feeds/atom.xml")
    assert r_all.status_code == 200
    assert r_all.headers["content-type"] == "application/atom+xml; charset=utf-8"
    root_all = ET.fromstring(r_all.text)
    assert len(root_all.findall(entry_tag)) == 3

    r_tag = await client.get("/feeds/tag/cli.xml")
    assert r_tag.status_code == 200
    assert r_tag.headers["content-type"] == "application/atom+xml; charset=utf-8"
    root_tag = ET.fromstring(r_tag.text)
    tag_entries = root_tag.findall(entry_tag)
    assert len(tag_entries) == 1
    assert tag_entries[0].findtext(title_tag) == "uv 0.5.10"
    assert [el.attrib["term"] for el in tag_entries[0].findall(category_tag)] == [
        "cli",
        "packaging",
    ]

    r_tag_partial = await client.get("/feeds/tag/c.xml")
    assert r_tag_partial.status_code == 200
    root_tag_partial = ET.fromstring(r_tag_partial.text)
    assert root_tag_partial.findall(entry_tag) == []

    r_removed_cat = await client.get("/feeds/category/python.xml")
    assert r_removed_cat.status_code == 404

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


def test_format_pkg_count_singular_plural_and_zh() -> None:
    assert format_pkg_count("en", 0) == "Tracking releases for 0 projects"
    assert format_pkg_count("en", 1) == "Tracking releases for 1 project"
    assert format_pkg_count("en", 4) == "Tracking releases for 4 projects"
    assert format_pkg_count("zh", 0) == "正在追踪 0 个项目的版本更新"
    assert format_pkg_count("zh", 1) == "正在追踪 1 个项目的版本更新"
    assert format_pkg_count("zh", 4) == "正在追踪 4 个项目的版本更新"


def test_dashboard_i18n_keys_do_not_collide_with_dict_attributes() -> None:
    dict_attrs = set(dir(dict))
    en_keys = set(DASHBOARD_I18N["en"].keys())
    for lang, mapping in DASHBOARD_I18N.items():
        collisions = set(mapping.keys()) & dict_attrs
        assert collisions == set(), f"i18n keys for '{lang}' collide with dict attrs: {collisions}"
        assert set(mapping.keys()) == en_keys
