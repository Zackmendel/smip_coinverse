"""CLI for SMIP operational monitoring (freshness, API request counts, traceability, run health).

Usage:
    uv run python -m backend.scripts.monitor
"""

import asyncio
import sys

from backend.config import get_database_settings
from backend.db.session import create_engine_from_settings, create_session_factory
from backend.ingestion.monitoring import (
    collect_operational_status,
    format_operational_report,
)


async def _run() -> int:
    settings = get_database_settings()
    engine = create_engine_from_settings(settings)
    session_factory = create_session_factory(engine)
    try:
        report = await collect_operational_status(
            session_factory,
            gemini_configured=settings.gemini_configured,
            gemini_model=settings.gemini_model,
            auto_reports_enabled=settings.auto_reports_enabled,
        )
    finally:
        await engine.dispose()

    for line in format_operational_report(report):
        print(line)

    # Return non-zero if any normalized row lost raw_api_response_id traceability
    # or any ingestion run is stuck in 'running'.
    stuck = sum(r.running_runs for r in report.run_health)
    if report.unlinked_normalized_rows > 0 or stuck > 0:
        return 1
    return 0


def main() -> int:
    return asyncio.run(_run())


if __name__ == "__main__":
    sys.exit(main())
