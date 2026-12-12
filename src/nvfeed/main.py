from __future__ import annotations

import argparse
import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
import logging
from pathlib import Path
import sys

from fastapi import FastAPI
import uvicorn

from nvfeed.api import create_app
from nvfeed.db import Database
from nvfeed.models import CheckResult, MergedPackageConfig
from nvfeed.notifier import Notifier
from nvfeed.nvconfig import NvcheckerConfig, load_nvchecker_config, merge_configs
from nvfeed.scheduler import FeedScheduler, resolve_nvchecker_path
from nvfeed.settings import AppSettings, load_settings, parse_duration

logger = logging.getLogger(__name__)


def _load_bundle(
    settings_path: Path,
) -> tuple[AppSettings, NvcheckerConfig, dict[str, MergedPackageConfig], list[str]]:
    settings = load_settings(settings_path)
    nv_path = resolve_nvchecker_path(settings, settings_path)
    nv_cfg = load_nvchecker_config(nv_path)
    merged, warnings = merge_configs(nv_cfg, settings)
    return settings, nv_cfg, merged, warnings


def create_serve_app(settings_path: Path) -> tuple[FastAPI, AppSettings]:
    """Build the FastAPI application with scheduler lifespan wired for serving."""
    settings, nv_cfg, merged, warnings = _load_bundle(settings_path)
    for warning in warnings:
        logger.warning("Config warning: %s", warning)

    db = Database(settings.database.path)
    notifier = Notifier()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await db.init()
        await db.sync_packages(merged)
        scheduler = FeedScheduler(
            settings_path=settings_path,
            settings=settings,
            nv_cfg=nv_cfg,
            merged=merged,
            db=db,
            notifier=notifier,
            on_reload=lambda updated: setattr(app.state, "settings", updated),
        )
        app.state.scheduler = scheduler
        await scheduler.start()
        try:
            yield
        finally:
            await scheduler.stop()
            await db.close()

    app = create_app(db=db, settings=settings, lifespan=lifespan)
    return app, settings


def _format_check_table(results: dict[str, CheckResult]) -> str:
    if not results:
        return "No packages due for checking."

    rows: list[tuple[str, str, str, str]] = []
    for pkg_id, res in results.items():
        status = "OK" if res.ok else "FAIL"
        version = res.version or "-"
        detail = (res.url or "") if res.ok else (res.error or "unknown error")
        rows.append((pkg_id, status, version, detail))

    headers = ("PACKAGE", "STATUS", "VERSION", "DETAIL")
    w_pkg = max(len(headers[0]), *(len(r[0]) for r in rows))
    w_status = max(len(headers[1]), *(len(r[1]) for r in rows))
    w_ver = max(len(headers[2]), *(len(r[2]) for r in rows))

    lines = [
        f"{headers[0]:<{w_pkg}}  {headers[1]:<{w_status}}  {headers[2]:<{w_ver}}  {headers[3]}",
        f"{'-' * w_pkg}  {'-' * w_status}  {'-' * w_ver}  {'-' * len(headers[3])}",
    ]
    for pkg_id, status, version, detail in rows:
        lines.append(f"{pkg_id:<{w_pkg}}  {status:<{w_status}}  {version:<{w_ver}}  {detail}")
    return "\n".join(lines)


async def _run_check_cmd(
    settings_path: Path,
    pkg_ids: list[str],
    check_all: bool,
) -> int:
    try:
        settings, nv_cfg, merged, warnings = _load_bundle(settings_path)
    except Exception as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)

    if pkg_ids:
        unknown = [pid for pid in pkg_ids if pid not in merged]
        if unknown:
            print(
                f"Unknown package ID(s): {', '.join(unknown)}",
                file=sys.stderr,
            )
            return 1
        target_ids: list[str] | None = pkg_ids
    elif check_all:
        target_ids = list(merged.keys())
    else:
        target_ids = None

    db = Database(settings.database.path)
    await db.init()
    try:
        await db.sync_packages(merged)
        scheduler = FeedScheduler(
            settings_path=settings_path,
            settings=settings,
            nv_cfg=nv_cfg,
            merged=merged,
            db=db,
            notifier=Notifier(),
        )
        results = await scheduler.run_check(target_ids)
    finally:
        await db.close()

    print(_format_check_table(results))
    return 0


def _cmd_validate(settings_path: Path) -> int:
    try:
        settings, nv_cfg, merged, warnings = _load_bundle(settings_path)
    except Exception as exc:
        print(f"Validation failed: {exc}", file=sys.stderr)
        return 1

    print(
        f"Configuration valid: {len(merged)} package(s) loaded "
        f"(nvfeed: {settings_path}, nvchecker: {nv_cfg.source_path})"
    )
    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    return 0


def _cmd_serve(settings_path: Path, host: str | None, port: int | None) -> int:
    try:
        app, settings = create_serve_app(settings_path)
    except Exception as exc:
        print(f"Failed to start server: {exc}", file=sys.stderr)
        return 1

    uvicorn.run(
        app,
        host=host or settings.server.host,
        port=port if port is not None else settings.server.port,
    )
    return 0


async def _run_prune_cmd(
    settings_path: Path,
    retention_override: str | None,
    vacuum: bool,
) -> int:
    try:
        settings = load_settings(settings_path)
    except Exception as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    effective_retention = (
        retention_override
        if retention_override is not None
        else settings.database.retention
    )
    retention_seconds: int | None = None
    if effective_retention is not None:
        try:
            retention_seconds = parse_duration(effective_retention)
        except ValueError as exc:
            print(f"Invalid --retention value: {exc}", file=sys.stderr)
            return 1

    db = Database(settings.database.path)
    await db.init()
    try:
        if retention_seconds is not None:
            result = await db.prune_history(
                retention_seconds=retention_seconds,
                max_retries=settings.notify.options.max_retries,
                vacuum=vacuum,
            )
            vacuum_status = "yes" if result.vacuumed else "no"
            print(
                f"Pruned {result.release_events_deleted} release event(s) and "
                f"{result.notification_logs_deleted} notification log(s) "
                f"(cutoff: {result.cutoff.isoformat()}, vacuum: {vacuum_status})."
            )
            return 0

        if vacuum:
            await db.vacuum()
            print("Retention pruning is disabled; VACUUM completed.")
            return 0

        print(
            "Retention pruning is disabled "
            "(use --retention <duration> to prune or --vacuum to reclaim space)."
        )
        return 0
    finally:
        await db.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nvfeed",
        description="Self-hosted release monitor powered by nvchecker",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_parser = subparsers.add_parser("serve", help="Start web dashboard, feeds, and scheduler")
    serve_parser.add_argument(
        "-c",
        "--config",
        type=Path,
        required=True,
        help="Path to nvfeed.toml",
    )
    serve_parser.add_argument("--host", default=None, help="Override listen host")
    serve_parser.add_argument("--port", type=int, default=None, help="Override listen port")

    check_parser = subparsers.add_parser("check", help="Run one-shot package checks")
    check_parser.add_argument(
        "-c",
        "--config",
        type=Path,
        required=True,
        help="Path to nvfeed.toml",
    )
    check_parser.add_argument(
        "--all",
        action="store_true",
        dest="check_all",
        help="Check all configured packages regardless of schedule",
    )
    check_parser.add_argument(
        "pkg_ids",
        nargs="*",
        help="Specific package IDs to check (defaults to due packages)",
    )

    validate_parser = subparsers.add_parser(
        "validate",
        help="Validate nvfeed.toml and nvchecker.toml",
    )
    validate_parser.add_argument(
        "-c",
        "--config",
        type=Path,
        required=True,
        help="Path to nvfeed.toml",
    )

    prune_parser = subparsers.add_parser(
        "prune",
        help="Prune expired history rows and reclaim SQLite space",
    )
    prune_parser.add_argument(
        "-c",
        "--config",
        type=Path,
        required=True,
        help="Path to nvfeed.toml",
    )
    prune_parser.add_argument(
        "--retention",
        default=None,
        help="Override database retention duration for this run (e.g. 30d, 12h)",
    )
    prune_parser.add_argument(
        "--vacuum",
        action="store_true",
        help="Run full SQLite VACUUM and WAL truncate",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "serve":
        return _cmd_serve(args.config, args.host, args.port)
    if args.command == "check":
        return asyncio.run(_run_check_cmd(args.config, args.pkg_ids, args.check_all))
    if args.command == "validate":
        return _cmd_validate(args.config)
    if args.command == "prune":
        return asyncio.run(_run_prune_cmd(args.config, args.retention, args.vacuum))

    parser.print_help()
    return 2


def cli(argv: Sequence[str] | None = None) -> None:
    code = main(argv)
    if code != 0:
        raise SystemExit(code)


if __name__ == "__main__":
    cli()
