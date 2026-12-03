"""Read-only HTTP API and dashboard routes for nvfeed."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
import jinja2

import nvfeed
from nvfeed.db import Database
from nvfeed.feeds import ATOM_MEDIA_TYPE, render_atom_feed
from nvfeed.models import PackageRecord
from nvfeed.settings import AppSettings

CACHE_CONTROL_HEADER = "public, max-age=60"
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

BADGE_COLORS: dict[str, str] = {
    "ok": "brightgreen",
    "stale": "yellow",
    "error": "red",
    "pending": "lightgrey",
}

FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="14" fill="#0969da"/>'
    '<circle cx="19" cy="45" r="5" fill="#ffffff"/>'
    '<path d="M15 30a19 19 0 0 1 19 19" fill="none" stroke="#ffffff" stroke-width="5.5" stroke-linecap="round"/>'
    '<path d="M15 17a32 32 0 0 1 32 32" fill="none" stroke="#ffffff" stroke-width="5.5" stroke-linecap="round"/>'
    '<path d="M39 17h10v10" fill="none" stroke="#79c0ff" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round"/>'
    '<path d="M49 17 37 29" fill="none" stroke="#79c0ff" stroke-width="4.5" stroke-linecap="round"/>'
    "</svg>"
)

DASHBOARD_I18N: dict[str, dict[str, str]] = {
    "en": {
        "html_lang": "en",
        "locale": "en-US",
        "subtitle": "Software release tracker powered by nvchecker",
        "nav_json_all": "JSON All",
        "nav_json_index": "JSON Index",
        "nav_atom": "Atom Feed",
        "docs_toggle_title": "Usage & API Reference",
        "docs_close_title": "Close",
        "theme_to_dark": "Switch to dark mode",
        "theme_to_light": "Switch to light mode",
        "recent_title": "Recent Updates",
        "all_title": "All Packages",
        "col_package": "Package",
        "col_change": "Version",
        "col_version": "Version",
        "col_source": "Source",
        "col_category": "Category",
        "col_cat_tags": "Category / Tags",
        "col_status": "Status",
        "col_detected": "Detected At",
        "col_updated": "Updated At",
        "col_link": "Link",
        "col_endpoints": "Endpoints",
        "initial_tag": "(initial)",
        "release_link": "Release",
        "empty_recent": "No release events recorded yet.",
        "empty_packages": "No packages tracked yet. Add packages to nvchecker.toml and run a check.",
        "no_match": "No packages match the current filters.",
        "search_placeholder": "Search packages by name, id, source, or tag...",
        "all_categories": "All categories",
        "all_statuses": "All statuses",
        "status_ok": "ok",
        "status_stale": "stale",
        "status_error": "error",
        "status_pending": "pending",
        "copy_rss": "Copy RSS",
        "copy_json": "Copy JSON",
        "clear": "Clear",
        "copied": "Copied!",
        "copy_prompt": "Copy URL:",
        "cat_feed_title": "Category Atom feed",
        "docs_title": "Usage & API Reference",
        "docs_web_heading": "Web Buttons",
        "docs_btn_all": "Open the full JSON map of all tracked packages.",
        "docs_btn_index": "Open site metadata, package status stats, categories, and per-package endpoint URLs.",
        "docs_btn_atom": "Subscribe to the latest 50 release events across all packages (Atom 1.0).",
        "docs_btn_row": "Copy the single-package JSON, Shields.io badge, or Atom feed URL.",
        "docs_btn_check_label": "Row Checkboxes",
        "docs_btn_check": "Select multiple packages to generate combined JSON and Atom subscription URLs.",
        "docs_api_heading": "HTTP API",
        "docs_api_note": "All endpoints are read-only GET/HEAD with CORS (*) and ETag / 304 support (Cache-Control: public, max-age=60).",
        "docs_col_endpoint": "Endpoint",
        "docs_col_desc": "Description",
        "docs_api_pkg": "Flat JSON for a single package (top-level version field).",
        "docs_api_all": "All packages keyed by ID.",
        "docs_api_index": "Site info, package status statistics, categories, and directory.",
        "docs_api_sub": "Filtered JSON via ?ids=, ?category=, ?tag=, ?status=.",
        "docs_api_badge": "Shields.io endpoint badge JSON.",
        "docs_api_atom": "Atom 1.0 feed of the latest 50 release events.",
        "docs_api_cat_feed": "Atom 1.0 feed filtered by category.",
        "docs_api_sub_feed": "Atom 1.0 feed for selected package IDs.",
        "footer_prefix": "Powered by",
        "footer_and": "&",
        "footer_suffix": "",
    },
    "zh": {
        "html_lang": "zh-CN",
        "locale": "zh-CN",
        "subtitle": "基于 nvchecker 的软件版本追踪服务",
        "nav_json_all": "全部 JSON",
        "nav_json_index": "索引 JSON",
        "nav_atom": "Atom 订阅",
        "docs_toggle_title": "使用说明与 API 文档",
        "docs_close_title": "关闭",
        "theme_to_dark": "切换到深色模式",
        "theme_to_light": "切换到浅色模式",
        "recent_title": "最近更新",
        "all_title": "全部软件包",
        "col_package": "软件包",
        "col_change": "版本变更",
        "col_version": "当前版本",
        "col_source": "来源",
        "col_category": "分类",
        "col_cat_tags": "分类 / 标签",
        "col_status": "状态",
        "col_detected": "检测时间",
        "col_updated": "更新时间",
        "col_link": "链接",
        "col_endpoints": "订阅接口",
        "initial_tag": "（初始）",
        "release_link": "发布页",
        "empty_recent": "暂无版本更新记录。",
        "empty_packages": "暂未追踪任何软件包，请在 nvchecker.toml 中添加并执行检查。",
        "no_match": "没有符合当前筛选条件的软件包。",
        "search_placeholder": "按名称、ID、来源或标签搜索...",
        "all_categories": "全部分类",
        "all_statuses": "全部状态",
        "status_ok": "正常",
        "status_stale": "陈旧",
        "status_error": "异常",
        "status_pending": "待检查",
        "copy_rss": "复制 RSS",
        "copy_json": "复制 JSON",
        "clear": "清空",
        "copied": "已复制",
        "copy_prompt": "复制链接：",
        "cat_feed_title": "分类 Atom 订阅",
        "docs_title": "使用说明与 API 文档",
        "docs_web_heading": "页面按钮说明",
        "docs_btn_all": "查看所有软件包的完整 JSON 字典。",
        "docs_btn_index": "查看站点信息、软件包状态统计、分类列表及各包接口地址。",
        "docs_btn_atom": "订阅全部软件包最近 50 条版本更新（Atom 1.0）。",
        "docs_btn_row": "一键复制单个软件包的 JSON、Shields.io 徽章或 Atom 订阅地址。",
        "docs_btn_check_label": "表格勾选框",
        "docs_btn_check": "多选软件包后自动生成组合 JSON 与 Atom 订阅链接。",
        "docs_api_heading": "HTTP API 文档",
        "docs_api_note": "所有接口均为只读 GET/HEAD，支持 CORS（*）与 ETag / 304 缓存验证（Cache-Control: public, max-age=60）。",
        "docs_col_endpoint": "路径",
        "docs_col_desc": "说明",
        "docs_api_pkg": "单个软件包的扁平化 JSON（顶层直接含 version 字段）。",
        "docs_api_all": "按包 ID 组织的全部软件包字典。",
        "docs_api_index": "站点信息、包状态统计（stats）、分类与包目录。",
        "docs_api_sub": "按 ?ids=、?category=、?tag=、?status= 条件筛选订阅。",
        "docs_api_badge": "Shields.io Endpoint 动态徽章数据。",
        "docs_api_atom": "全部软件包最近 50 条发布事件的 Atom 1.0 订阅源。",
        "docs_api_cat_feed": "按分类过滤的 Atom 1.0 订阅源。",
        "docs_api_sub_feed": "按指定多个包 ID 过滤的 Atom 1.0 订阅源。",
        "footer_prefix": "由",
        "footer_and": "与",
        "footer_suffix": "驱动",
    },
}


def _negotiate_language(accept_language: str | None) -> str:
    """Pick 'zh' or 'en' from HTTP Accept-Language header based on q-values."""
    if not accept_language:
        return "en"

    best_lang: str | None = None
    best_q = 0.0
    for item in accept_language.split(","):
        parts = [part.strip() for part in item.split(";") if part.strip()]
        if not parts:
            continue
        tag = parts[0].lower()
        q = 1.0
        for param in parts[1:]:
            if param.lower().startswith("q="):
                try:
                    q = float(param[2:].strip())
                except ValueError:
                    q = 0.0
                break
        if q <= 0.0:
            continue

        candidate: str | None = None
        if tag == "zh" or tag.startswith("zh-"):
            candidate = "zh"
        elif tag == "en" or tag.startswith("en-"):
            candidate = "en"

        if candidate is not None and q > best_q:
            best_lang = candidate
            best_q = q

    return best_lang or "en"


def _format_pkg_count(lang: str, count: int) -> str:
    if lang == "zh":
        return f"共 {count} 个软件包"
    return f"{count} package" if count == 1 else f"{count} packages"


def _dt_iso(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            dt = datetime.fromisoformat(stripped.replace("Z", "+00:00"))
        except ValueError:
            return stripped
    else:
        dt = value

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


def _normalize_stats(stats: dict[str, Any]) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for key, value in stats.items():
        if isinstance(value, datetime) or key in ("last_checked_at", "last_updated_at"):
            normalized[key] = _dt_iso(value)
        else:
            normalized[key] = value
    return normalized


def _serialize_package(pkg: PackageRecord) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "id": pkg.id,
        "name": pkg.name,
        "version": pkg.version,
        "raw_version": pkg.raw_version,
        "source": pkg.source,
        "category": pkg.category,
        "tags": list(pkg.tags),
        "homepage": pkg.homepage,
        "url": pkg.url,
        "status": pkg.status,
        "updated_at": _dt_iso(pkg.updated_at),
        "checked_at": _dt_iso(pkg.checked_at),
        "extra": dict(pkg.extra),
    }


def _compute_generated_at(
    stats: dict[str, Any],
    packages: list[PackageRecord],
) -> str:
    candidates: list[datetime] = []
    for key in ("last_checked_at", "last_updated_at"):
        iso = _dt_iso(stats.get(key))
        if iso:
            try:
                candidates.append(datetime.fromisoformat(iso.replace("Z", "+00:00")))
            except ValueError:
                pass
    for pkg in packages:
        for dt_val in (pkg.checked_at, pkg.updated_at):
            iso = _dt_iso(dt_val)
            if iso:
                try:
                    candidates.append(datetime.fromisoformat(iso.replace("Z", "+00:00")))
                except ValueError:
                    pass
    if not candidates:
        return "1970-01-01T00:00:00Z"
    return _dt_iso(max(candidates)) or "1970-01-01T00:00:00Z"


def _parse_ids(ids: str | None) -> list[str] | None:
    if not ids:
        return None
    parsed = [item.strip() for item in ids.split(",") if item.strip()]
    return parsed or None


def _compute_etag(body: bytes) -> str:
    digest = hashlib.sha256(body).hexdigest()[:32]
    return f'"{digest}"'


def _strip_weak(tag: str) -> str:
    cleaned = tag.strip()
    if cleaned.startswith(("W/", "w/")):
        return cleaned[2:].strip()
    return cleaned


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    target = _strip_weak(etag)
    for candidate in if_none_match.split(","):
        cleaned = candidate.strip()
        if cleaned == "*" or _strip_weak(cleaned) == target:
            return True
    return False


def _json_response(request: Request, payload: Any) -> Response:
    body = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    etag = _compute_etag(body)
    headers = {
        "ETag": etag,
        "Cache-Control": CACHE_CONTROL_HEADER,
    }
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return Response(
        content=body,
        status_code=200,
        media_type="application/json",
        headers=headers,
    )


def _atom_response(request: Request, xml_text: str) -> Response:
    body = xml_text.encode("utf-8")
    etag = _compute_etag(body)
    headers = {
        "ETag": etag,
        "Cache-Control": CACHE_CONTROL_HEADER,
    }
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return Response(
        content=body,
        status_code=200,
        media_type=ATOM_MEDIA_TYPE,
        headers=headers,
    )


def create_app(
    db: Database,
    settings: AppSettings,
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
) -> FastAPI:
    """Create the strictly read-only FastAPI application for nvfeed."""
    app = FastAPI(
        title=settings.server.site_title,
        version=getattr(nvfeed, "__version__", "0.1.0"),
        lifespan=lifespan,
    )
    app.state.db = db
    app.state.settings = settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "HEAD", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["ETag", "Cache-Control"],
    )

    jinja_env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=jinja2.select_autoescape(["html", "xml"]),
    )

    @app.api_route("/favicon.ico", methods=["GET", "HEAD"])
    async def favicon() -> Response:
        return Response(
            content=FAVICON_SVG.encode("utf-8"),
            status_code=200,
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
    async def dashboard(request: Request) -> HTMLResponse:
        current_db: Database = request.app.state.db
        current_settings: AppSettings = request.app.state.settings

        packages = await current_db.list_packages()
        categories = await current_db.list_categories()
        events = await current_db.list_release_events(limit=3)

        pkg_views = [
            {
                "id": pkg.id,
                "name": pkg.name,
                "version": pkg.version,
                "raw_version": pkg.raw_version,
                "source": pkg.source,
                "category": pkg.category,
                "tags": list(pkg.tags),
                "homepage": pkg.homepage,
                "url": pkg.url,
                "status": pkg.status,
                "updated_at": _dt_iso(pkg.updated_at),
                "checked_at": _dt_iso(pkg.checked_at),
                "last_error": pkg.last_error,
            }
            for pkg in packages
        ]
        event_views = [
            {
                "id": ev.id,
                "pkg_id": ev.pkg_id,
                "pkg_name": ev.pkg_name,
                "category": ev.category,
                "old_version": ev.old_version,
                "new_version": ev.new_version,
                "url": ev.url,
                "detected_at": _dt_iso(ev.detected_at),
            }
            for ev in events
        ]

        lang = _negotiate_language(request.headers.get("accept-language"))
        texts = DASHBOARD_I18N[lang]

        template = jinja_env.get_template("index.html")
        rendered = template.render(
            site_title=current_settings.server.site_title,
            base_url=current_settings.server.base_url.rstrip("/"),
            app_version=getattr(nvfeed, "__version__", "0.1.0"),
            lang=lang,
            t=texts,
            pkg_count_label=_format_pkg_count(lang, len(pkg_views)),
            packages=pkg_views,
            categories=categories,
            events=event_views,
        )
        return HTMLResponse(content=rendered, headers={"Vary": "Accept-Language"})

    @app.api_route("/v1/pkg/{pkg_id}.json", methods=["GET", "HEAD"])
    async def get_package_json(pkg_id: str, request: Request) -> Response:
        current_db: Database = request.app.state.db
        pkg = await current_db.get_package(pkg_id)
        if pkg is None:
            raise HTTPException(status_code=404, detail=f"Package '{pkg_id}' not found")
        return _json_response(request, _serialize_package(pkg))

    @app.api_route("/v1/all.json", methods=["GET", "HEAD"])
    async def get_all_json(request: Request) -> Response:
        current_db: Database = request.app.state.db
        packages = await current_db.list_packages()
        stats = await current_db.get_stats()
        payload = {
            "schema_version": 1,
            "generated_at": _compute_generated_at(stats, packages),
            "count": len(packages),
            "packages": {pkg.id: _serialize_package(pkg) for pkg in packages},
        }
        return _json_response(request, payload)

    @app.api_route("/v1/index.json", methods=["GET", "HEAD"])
    async def get_index_json(request: Request) -> Response:
        current_db: Database = request.app.state.db
        current_settings: AppSettings = request.app.state.settings
        packages = await current_db.list_packages()
        categories = await current_db.list_categories()
        stats = _normalize_stats(await current_db.get_stats())
        base = current_settings.server.base_url.rstrip("/")

        payload = {
            "schema_version": 1,
            "site_title": current_settings.server.site_title,
            "stats": stats,
            "categories": categories,
            "packages": [
                {
                    "id": pkg.id,
                    "name": pkg.name,
                    "version": pkg.version,
                    "category": pkg.category,
                    "tags": list(pkg.tags),
                    "status": pkg.status,
                    "updated_at": _dt_iso(pkg.updated_at),
                    "checked_at": _dt_iso(pkg.checked_at),
                    "json_url": f"{base}/v1/pkg/{quote(pkg.id, safe='')}.json",
                    "badge_url": f"{base}/v1/badges/{quote(pkg.id, safe='')}.json",
                }
                for pkg in packages
            ],
        }
        return _json_response(request, payload)

    @app.api_route("/v1/sub.json", methods=["GET", "HEAD"])
    async def get_sub_json(
        request: Request,
        ids: str | None = Query(default=None),
        category: str | None = Query(default=None),
        tag: str | None = Query(default=None),
        status: str | None = Query(default=None),
    ) -> Response:
        current_db: Database = request.app.state.db
        packages = await current_db.list_packages(
            ids=_parse_ids(ids),
            category=category or None,
            tag=tag or None,
            status=status or None,
        )
        payload = {
            "schema_version": 1,
            "count": len(packages),
            "packages": {pkg.id: _serialize_package(pkg) for pkg in packages},
        }
        return _json_response(request, payload)

    @app.api_route("/v1/badges/{pkg_id}.json", methods=["GET", "HEAD"])
    async def get_badge_json(pkg_id: str, request: Request) -> Response:
        current_db: Database = request.app.state.db
        pkg = await current_db.get_package(pkg_id)
        if pkg is None:
            raise HTTPException(status_code=404, detail=f"Package '{pkg_id}' not found")
        payload = {
            "schemaVersion": 1,
            "label": pkg.name,
            "message": pkg.version or "unknown",
            "color": BADGE_COLORS.get(pkg.status, "lightgrey"),
        }
        return _json_response(request, payload)

    @app.api_route("/feeds/atom.xml", methods=["GET", "HEAD"])
    async def get_atom_feed(request: Request) -> Response:
        current_db: Database = request.app.state.db
        current_settings: AppSettings = request.app.state.settings
        events = await current_db.list_release_events(limit=50)
        base = current_settings.server.base_url.rstrip("/")
        xml_text = render_atom_feed(
            title=f"{current_settings.server.site_title} - All Releases",
            feed_url=f"{base}/feeds/atom.xml",
            site_url=base or "/",
            events=events,
        )
        return _atom_response(request, xml_text)

    @app.api_route("/feeds/category/{category}.xml", methods=["GET", "HEAD"])
    async def get_category_feed(category: str, request: Request) -> Response:
        current_db: Database = request.app.state.db
        current_settings: AppSettings = request.app.state.settings
        events = await current_db.list_release_events(category=category, limit=50)
        base = current_settings.server.base_url.rstrip("/")
        xml_text = render_atom_feed(
            title=f"{current_settings.server.site_title} - {category}",
            feed_url=f"{base}/feeds/category/{quote(category, safe='')}.xml",
            site_url=base or "/",
            events=events,
        )
        return _atom_response(request, xml_text)

    @app.api_route("/feeds/sub.xml", methods=["GET", "HEAD"])
    async def get_sub_feed(
        request: Request,
        ids: str | None = Query(default=None),
    ) -> Response:
        current_db: Database = request.app.state.db
        current_settings: AppSettings = request.app.state.settings
        pkg_ids = _parse_ids(ids)
        events = await current_db.list_release_events(pkg_ids=pkg_ids, limit=50)
        base = current_settings.server.base_url.rstrip("/")
        suffix = f"?ids={quote(','.join(pkg_ids), safe=',')}" if pkg_ids else ""
        title_suffix = f"Subscription ({', '.join(pkg_ids)})" if pkg_ids else "Subscription"
        xml_text = render_atom_feed(
            title=f"{current_settings.server.site_title} - {title_suffix}",
            feed_url=f"{base}/feeds/sub.xml{suffix}",
            site_url=base or "/",
            events=events,
        )
        return _atom_response(request, xml_text)

    return app
