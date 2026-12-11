"""One-shot CLI entry point for SMIP Phase 5.1 PostgreSQL-coordinated pipeline.

Usage:
    uv run python -m backend.scripts.run_pipeline --once

Exit codes:
    0   - Pipeline succeeded, or skipped cleanly because another process holds the advisory lock
    2   - Pipeline completed with partial failures
    1   - Pipeline failed completely
    130 - Interrupted by operator (Ctrl+C / SIGINT)
"""

import argparse
import asyncio
from pathlib import Path
import sys

from backend.config import get_settings
from backend.db.session import create_engine_from_settings, create_session_factory
from backend.ingestion.context import IngestionContext
from backend.ingestion.watchlist import DEFAULT_WATCHLIST_PATH, load_watchlist
from backend.pipeline.orchestrator import (
    DEFAULT_PIPELINE_NAME,
    PipelineExecutionResult,
    run_pipeline_once,
)
from backend.providers.coingecko import CoinGeckoProvider
from backend.providers.onchain import OnchainProvider
from backend.providers.solana_rpc import SolanaRPCProvider


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.scripts.run_pipeline",
        description="Execute one PostgreSQL-locked SMIP ingestion + intelligence pipeline cycle.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        required=True,
        help="Run a single due pipeline cycle and exit (for manual runs, cron, or systemd timers).",
    )
    parser.add_argument(
        "--watchlist",
        type=Path,
        default=DEFAULT_WATCHLIST_PATH,
        help=f"Path to declarative watchlist JSON (default: {DEFAULT_WATCHLIST_PATH}).",
    )
    parser.add_argument(
        "--pipeline-name",
        default=DEFAULT_PIPELINE_NAME,
        help=f"Pipeline identifier recorded in pipeline_runs (default: {DEFAULT_PIPELINE_NAME}).",
    )
    return parser


def format_pipeline_summary(result: PipelineExecutionResult) -> list[str]:
    if not result.lock_acquired:
        return [
            f"SMIP Pipeline ({result.pipeline_name}): skipped — advisory lock is held by another running execution.",
        ]

    lines = [
        f"SMIP Pipeline Summary ({result.pipeline_name}):",
        f"  pipeline_run_id:   {result.pipeline_run_id}",
        f"  status:            {result.status}",
        f"  started_at:        {result.started_at.isoformat() if result.started_at else 'n/a'}",
        f"  completed_at:      {result.completed_at.isoformat() if result.completed_at else 'n/a'}",
    ]
    if result.recovered_pipeline_runs or result.recovered_ingestion_runs:
        lines.append(
            f"  stale_recovered:   pipeline_runs={result.recovered_pipeline_runs} "
            f"ingestion_runs={result.recovered_ingestion_runs}"
        )

    lines.append(
        f"  due_jobs:          {', '.join(result.due_jobs) if result.due_jobs else 'none'}"
    )
    if result.skipped_jobs:
        lines.append("  skipped_jobs:")
        for name, reason in result.skipped_jobs:
            lines.append(f"    - {name}: {reason}")

    if result.job_summaries:
        lines.append("  ingestion_results:")
        for s in result.job_summaries:
            lines.append(
                f"    - {s.job_name} ({s.source}): status={s.status} "
                f"records_written={s.records_written} requests={s.requests_made}"
            )

    det_line = f"  detection_status:  {result.detection_status}"
    if result.detection_skip_reason:
        det_line += f" ({result.detection_skip_reason})"
    elif result.detection_summary is not None:
        det_line += (
            f" (analyzed={result.detection_summary.observations_analyzed} "
            f"created={result.detection_summary.events_created} "
            f"deduped={result.detection_summary.events_deduplicated})"
        )
    lines.append(det_line)

    if result.error_summary:
        lines.append(f"  error_summary:     {result.error_summary}")

    return lines


def exit_code_for_result(result: PipelineExecutionResult) -> int:
    if result.status in ("success", "skipped_locked"):
        return 0
    if result.status == "partial":
        return 2
    return 1


async def _run_cli(args: argparse.Namespace) -> int:
    settings = get_settings()
    watchlist = load_watchlist(args.watchlist)
    engine = create_engine_from_settings(settings)
    session_factory = create_session_factory(engine)

    cg = CoinGeckoProvider(settings)
    onchain = OnchainProvider(settings)
    solana = SolanaRPCProvider(settings)

    try:
        ctx = IngestionContext(
            session_factory=session_factory,
            watchlist=watchlist,
            coingecko=cg,
            onchain=onchain,
            solana=solana,
        )
        result = await run_pipeline_once(
            engine,
            session_factory,
            ctx,
            pipeline_name=args.pipeline_name,
        )
    finally:
        await asyncio.gather(cg.aclose(), onchain.aclose(), solana.aclose())
        await engine.dispose()

    for line in format_pipeline_summary(result):
        print(line)

    return exit_code_for_result(result)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return asyncio.run(_run_cli(args))
    except KeyboardInterrupt:
        print("SMIP Pipeline interrupted by user (SIGINT).", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
