"""Operational preflight check for SMIP pipeline deployments.

Validates required configuration, watchlist readability, and PostgreSQL
connectivity without exposing any API keys, passwords, or chat IDs.

Usage:
    uv run python -m backend.scripts.preflight
"""

import argparse
import asyncio
from pathlib import Path
import sys
from pydantic import ValidationError

from backend.config import get_settings
from backend.db.health import wait_for_database_ready
from backend.db.session import create_engine_from_settings
from backend.ingestion.watchlist import DEFAULT_WATCHLIST_PATH, load_watchlist


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.scripts.preflight",
        description="Validate SMIP required configuration, watchlist, and PostgreSQL connectivity.",
    )
    parser.add_argument(
        "--watchlist",
        type=Path,
        default=DEFAULT_WATCHLIST_PATH,
        help=f"Path to declarative watchlist JSON (default: {DEFAULT_WATCHLIST_PATH}).",
    )
    parser.add_argument(
        "--db-wait-timeout",
        type=float,
        default=0.0,
        help="Optional bounded seconds to wait for PostgreSQL readiness (default: 0).",
    )
    return parser


def _format_missing_fields(exc: ValidationError) -> list[str]:
    missing: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", ()))
        msg = err.get("msg", "invalid")
        missing.append(f"{loc}: {msg}")
    return missing


async def run_preflight(
    watchlist_path: Path = DEFAULT_WATCHLIST_PATH,
    *,
    db_wait_timeout: float = 0.0,
) -> tuple[bool, list[str]]:
    lines: list[str] = ["SMIP Operational Preflight:"]

    if db_wait_timeout < 0:
        lines.append("  config:                  FAILED (--db-wait-timeout must be >= 0)")
        return False, lines

    try:
        settings = get_settings()
    except ValidationError as exc:
        lines.append("  config:                  FAILED (missing or invalid required environment variables)")
        for item in _format_missing_fields(exc):
            lines.append(f"    - {item}")
        return False, lines

    try:
        settings.require_database_url()
    except ValueError as exc:
        lines.append(f"  config:                  FAILED ({exc})")
        return False, lines

    lines.append("  config:                  OK (required provider and database variables present)")
    lines.append("  ingestion_and_detection: AVAILABLE (required provider and database settings configured)")
    if not settings.gemini_configured:
        lines.append(
            "  automated_reporting:     UNAVAILABLE (GEMINI_API / GEMINI_API_KEY not configured — "
            "automated research report generation will be skipped; ingestion and intelligence detection remain available)"
        )
    elif not settings.auto_reports_enabled:
        lines.append(
            f"  automated_reporting:     DISABLED (AUTO_REPORTS_ENABLED=false; model={settings.gemini_model} — "
            "automated research report generation is disabled while ingestion and intelligence detection remain available)"
        )
    else:
        lines.append(
            f"  automated_reporting:     AVAILABLE (gemini_configured=True model={settings.gemini_model} "
            f"auto_reports_enabled=True)"
        )
    lines.append(
        f"  telegram_publishing:     channel_configured={settings.telegram_channel_configured} "
        f"private_chat_configured={settings.telegram_private_chat_configured}"
    )
    lines.append(
        f"  wallet_auth:             configured={settings.admin_auth_configured} "
        f"trust_proxy_headers={settings.smip_auth_trust_proxy_headers}"
    )
    lines.append(
        f"  rate_limiting:           enabled={settings.smip_rate_limit_enabled} "
        f"public_get_failure_mode={settings.smip_rate_limit_public_get_failure_mode}"
    )
    lines.append(
        f"  shared_gemini_budget:    v2_max_per_cycle={settings.v2_public_reports_max_per_cycle} "
        f"v2_max_per_day={settings.v2_public_reports_max_per_day} "
        f"subscriber_daily_quota={settings.v2_subscriber_daily_research_quota}"
    )

    try:
        watchlist = load_watchlist(watchlist_path)
    except Exception as exc:
        lines.append(f"  watchlist:               FAILED ({type(exc).__name__}: {exc})")
        return False, lines
    lines.append(
        f"  watchlist:               OK (assets={len(watchlist.assets)} pools={len(watchlist.pools)})"
    )

    engine = create_engine_from_settings(settings)
    try:
        health, attempts = await wait_for_database_ready(
            engine,
            timeout_seconds=db_wait_timeout,
            poll_interval_seconds=2.0,
        )
    finally:
        await engine.dispose()

    if not health.ok:
        lines.append(f"  database:                FAILED ({health.detail})")
        return False, lines

    lines.append(f"  database:                OK (latency_ms={health.latency_ms:.1f} attempts={attempts})")
    return True, lines


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    ok, lines = asyncio.run(
        run_preflight(args.watchlist, db_wait_timeout=args.db_wait_timeout)
    )
    for line in lines:
        print(line, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
