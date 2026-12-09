"""Manual CLI for running the SMIP deterministic intelligence engine.

Usage:
    uv run python -m backend.scripts.detect_intelligence
"""

import asyncio
import sys

from backend.config import get_database_settings
from backend.db.session import create_engine_from_settings, create_session_factory
from backend.intelligence.engine import run_intelligence_detection
from backend.intelligence.types import IntelligenceRunSummary


def format_detection_summary(summary: IntelligenceRunSummary) -> list[str]:
    lines = [
        "SMIP Intelligence Detection Summary:",
        f"  observations_analyzed: {summary.observations_analyzed}",
        f"  events_created:        {summary.events_created}",
        f"  events_deduplicated:   {summary.events_deduplicated}",
        f"  skipped_detectors:     {len(summary.skipped_detectors)}",
    ]
    for name, reason in summary.skipped_detectors:
        lines.append(f"    - {name}: {reason}")
    if summary.errors:
        lines.append(f"  errors:                {len(summary.errors)}")
        for err in summary.errors:
            lines.append(f"    - {err}")
    return lines


async def _run_cli() -> int:
    settings = get_database_settings()
    engine = create_engine_from_settings(settings)
    session_factory = create_session_factory(engine)
    try:
        summary = await run_intelligence_detection(session_factory)
    finally:
        await engine.dispose()

    for line in format_detection_summary(summary):
        print(line)

    return 1 if summary.errors else 0


def main() -> int:
    return asyncio.run(_run_cli())


if __name__ == "__main__":
    sys.exit(main())
