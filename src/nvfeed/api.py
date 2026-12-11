"""Read-only HTTP API and dashboard routes for nvfeed."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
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
from nvfeed.i18n import DASHBOARD_I18N, format_pkg_count, negotiate_language
from nvfeed.models import PackageRecord
from nvfeed.settings import AppSettings

CACHE_CONTROL_HEADER = "public, max-age=60"
STATIC_CACHE_HEADER = "public, max-age=3600"
STATIC_IMMUTABLE_CACHE_HEADER = "public, max-age=31536000, immutable"
RECENT_EVENTS_WINDOW_DAYS = 31
RECENT_EVENTS_LIMIT = 200
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"

STATIC_ASSET_MEDIA_TYPES: dict[str, str] = {
    "style.css": "text/css; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "favicon.svg": "image/svg+xml",
    "favicon.ico": "image/x-icon",
    "favicon-96x96.png": "image/png",
    "apple-touch-icon.png": "image/png",
    "web-app-manifest-192x192.png": "image/png",
    "web-app-manifest-512x512.png": "image/png",
    "site.webmanifest": "application/manifest+json; charset=utf-8",
}


@dataclass(frozen=True)
class _StaticAsset:
    content: bytes
    media_type: str
    etag: str
    version: str


def _load_static_assets() -> dict[str, _StaticAsset]:
    assets: dict[str, _StaticAsset] = {}
    for name, media_type in STATIC_ASSET_MEDIA_TYPES.items():
        data = (STATIC_DIR / name).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        assets[name] = _StaticAsset(
            content=data,
            media_type=media_type,
            etag=f'"{digest[:32]}"',
            version=digest[:8],
        )
    return assets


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
        version=nvfeed.__version__,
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
    static_assets = _load_static_assets()
    asset_versions = {name: asset.version for name, asset in static_assets.items()}

    def _static_response(
        request: Request,
        asset: _StaticAsset,
        *,
        cache_control: str,
    ) -> Response:
        headers = {
            "ETag": asset.etag,
            "Cache-Control": cache_control,
        }
        if _etag_matches(request.headers.get("if-none-match"), asset.etag):
            return Response(status_code=304, headers=headers)
        return Response(
            content=asset.content,
            status_code=200,
            media_type=asset.media_type,
            headers=headers,
        )

    @app.api_route("/static/{asset_name}", methods=["GET", "HEAD"])
    async def get_static_asset(
        asset_name: str,
        request: Request,
        v: str | None = Query(default=None),
    ) -> Response:
        asset = static_assets.get(asset_name)
        if asset is None:
            raise HTTPException(status_code=404, detail="Static asset not found")
        cache_control = (
            STATIC_IMMUTABLE_CACHE_HEADER
            if v == asset.version
            else STATIC_CACHE_HEADER
        )
        return _static_response(request, asset, cache_control=cache_control)

    @app.api_route("/favicon.ico", methods=["GET", "HEAD"])
    async def favicon(request: Request) -> Response:
        return _static_response(
            request,
            static_assets["favicon.ico"],
            cache_control="public, max-age=86400",
        )

    @app.api_route("/apple-touch-icon.png", methods=["GET", "HEAD"])
    async def apple_touch_icon(request: Request) -> Response:
        return _static_response(
            request,
            static_assets["apple-touch-icon.png"],
            cache_control="public, max-age=86400",
        )

    @app.api_route("/site.webmanifest", methods=["GET", "HEAD"])
    async def site_webmanifest(request: Request) -> Response:
        return _static_response(
            request,
            static_assets["site.webmanifest"],
            cache_control="public, max-age=86400",
        )

    @app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
    async def dashboard(request: Request) -> HTMLResponse:
        current_db: Database = request.app.state.db
        current_settings: AppSettings = request.app.state.settings

        packages = await current_db.list_packages()
        recent_since = datetime.now(timezone.utc) - timedelta(days=RECENT_EVENTS_WINDOW_DAYS)
        events = await current_db.list_release_events(
            since=recent_since,
            limit=RECENT_EVENTS_LIMIT,
        )

        pkg_views = [
            {
                "id": pkg.id,
                "name": pkg.name,
                "version": pkg.version,
                "raw_version": pkg.raw_version,
                "source": pkg.source,
                "tags": list(pkg.tags),
                "homepage": pkg.homepage,
                "url": pkg.url,
                "status": pkg.status,
                "checked_at": _dt_iso(pkg.checked_at),
            }
            for pkg in packages
        ]
        pkg_by_id = {pkg.id: pkg for pkg in packages}
        event_views = [
            {
                "id": ev.id,
                "pkg_id": ev.pkg_id,
                "pkg_name": ev.pkg_name,
                "tags": list(ev.tags)
                if ev.tags
                else (list(pkg_by_id[ev.pkg_id].tags) if ev.pkg_id in pkg_by_id else []),
                "homepage": pkg_by_id[ev.pkg_id].homepage if ev.pkg_id in pkg_by_id else None,
                "old_version": ev.old_version,
                "new_version": ev.new_version,
                "url": ev.url,
                "detected_at": _dt_iso(ev.detected_at),
            }
            for ev in events
        ]

        lang = negotiate_language(request.headers.get("accept-language"))
        texts = DASHBOARD_I18N[lang]

        template = jinja_env.get_template("index.html")
        rendered = template.render(
            site_title=current_settings.server.site_title,
            base_url=current_settings.server.base_url.rstrip("/"),
            lang=lang,
            t=texts,
            pkg_count_label=format_pkg_count(lang, len(pkg_views)),
            asset_versions=asset_versions,
            packages=pkg_views,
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
        tags = await current_db.list_tags()
        stats = _normalize_stats(await current_db.get_stats())
        base = current_settings.server.base_url.rstrip("/")

        payload = {
            "schema_version": 1,
            "site_title": current_settings.server.site_title,
            "stats": stats,
            "tags": tags,
            "packages": [
                {
                    "id": pkg.id,
                    "name": pkg.name,
                    "version": pkg.version,
                    "tags": list(pkg.tags),
                    "status": pkg.status,
                    "updated_at": _dt_iso(pkg.updated_at),
                    "checked_at": _dt_iso(pkg.checked_at),
                    "json_url": f"{base}/v1/pkg/{quote(pkg.id, safe='')}.json",
                }
                for pkg in packages
            ],
        }
        return _json_response(request, payload)

    @app.api_route("/v1/sub.json", methods=["GET", "HEAD"])
    async def get_sub_json(
        request: Request,
        ids: str | None = Query(default=None),
        tag: str | None = Query(default=None),
        status: str | None = Query(default=None),
    ) -> Response:
        current_db: Database = request.app.state.db
        packages = await current_db.list_packages(
            ids=_parse_ids(ids),
            tag=tag or None,
            status=status or None,
        )
        payload = {
            "schema_version": 1,
            "count": len(packages),
            "packages": {pkg.id: _serialize_package(pkg) for pkg in packages},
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

    @app.api_route("/feeds/tag/{tag}.xml", methods=["GET", "HEAD"])
    async def get_tag_feed(tag: str, request: Request) -> Response:
        current_db: Database = request.app.state.db
        current_settings: AppSettings = request.app.state.settings
        events = await current_db.list_release_events(tag=tag, limit=50)
        base = current_settings.server.base_url.rstrip("/")
        xml_text = render_atom_feed(
            title=f"{current_settings.server.site_title} - {tag}",
            feed_url=f"{base}/feeds/tag/{quote(tag, safe='')}.xml",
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
