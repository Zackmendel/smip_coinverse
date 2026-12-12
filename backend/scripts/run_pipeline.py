"""One-shot CLI entry point for SMIP Phase 5.1+ PostgreSQL-coordinated pipeline.

Usage:
    uv run python -m backend.scripts.run_pipeline --once

Exit codes:
    0   - Pipeline succeeded, or skipped cleanly because another process holds the advisory lock
    2   - Pipeline completed with partial failures
    1   - Pipeline failed completely (configuration, database readiness, or all jobs failed)
    130 - Interrupted by SIGINT (Ctrl+C)
    143 - Interrupted by SIGTERM (systemd stop / timeout / host shutdown)
"""

import argparse
import asyncio
from pathlib import Path
import signal
import sys
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from backend.config import get_settings
from backend.db.health import wait_for_database_ready
from backend.db.session import create_engine_from_settings, create_session_factory
from backend.ingestion.context import IngestionContext
from backend.ingestion.runner import sanitize_text
from backend.ingestion.watchlist import DEFAULT_WATCHLIST_PATH, load_watchlist
from backend.pipeline.orchestrator import (
    DEFAULT_PIPELINE_NAME,
    PipelineExecutionResult,
    run_pipeline_once,
)
from backend.pipeline.reporting import ReportAutomationPolicy, V2HierarchicalReportingPolicy
from backend.providers.coingecko import CoinGeckoProvider
from backend.providers.onchain import OnchainProvider
from backend.providers.solana_rpc import SolanaRPCProvider
from backend.reporting.gemini_client import GeminiReportClient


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
    parser.add_argument(
        "--db-wait-timeout",
        type=float,
        default=30.0,
        help=(
            "Bounded seconds to wait for PostgreSQL readiness at startup "
            "(default: 30; set 0 to fail immediately on first probe)."
        ),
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

    if result.reporting_summary is not None:
        rep = result.reporting_summary
        lines.append(
            f"  reporting:         discovered={rep.triggers_discovered} "
            f"generated={rep.reports_generated} attempts={rep.attempts_made} "
            f"failures={len(rep.failures)}"
        )
        if rep.skipped_by_reason:
            skipped_str = ", ".join(f"{k}={v}" for k, v in rep.skipped_by_reason)
            lines.append(f"    skipped:         {skipped_str}")
        if rep.deferred_by_reason:
            deferred_str = ", ".join(f"{k}={v}" for k, v in rep.deferred_by_reason)
            lines.append(f"    deferred:        {deferred_str}")

    if result.v2_reporting_summary is not None:
        v2 = result.v2_reporting_summary
        lines.append(
            f"  v2_reporting:      discovered={v2.triggers_discovered} "
            f"published={v2.reports_published} withheld={v2.reports_withheld} "
            f"attempts={v2.attempts_made} failures={len(v2.failures)}"
        )
        if v2.published_slugs:
            lines.append(f"    published_slugs: {', '.join(v2.published_slugs)}")
        if v2.skipped_by_reason:
            skipped_str = ", ".join(f"{k}={v}" for k, v in v2.skipped_by_reason)
            lines.append(f"    skipped:         {skipped_str}")
        if v2.deferred_by_reason:
            deferred_str = ", ".join(f"{k}={v}" for k, v in v2.deferred_by_reason)
            lines.append(f"    deferred:        {deferred_str}")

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
    try:
        settings = get_settings()
        settings.require_database_url()
    except ValidationError as exc:
        missing = ", ".join(".".join(str(p) for p in e.get("loc", ())) for e in exc.errors())
        print(
            f"SMIP Pipeline configuration error: missing or invalid required settings ({missing}). "
            "Verify .env in the working directory.",
            file=sys.stderr,
        )
        return 1
    except ValueError as exc:
        print(f"SMIP Pipeline configuration error: {exc}", file=sys.stderr)
        return 1

    try:
        watchlist = load_watchlist(args.watchlist)
    except Exception as exc:
        print(
            f"SMIP Pipeline watchlist error: {type(exc).__name__}: {sanitize_text(str(exc))}",
            file=sys.stderr,
        )
        return 1

    db_wait_timeout = getattr(args, "db_wait_timeout", 30.0)
    if db_wait_timeout < 0:
        print(
            "SMIP Pipeline configuration error: --db-wait-timeout must be >= 0.",
            file=sys.stderr,
        )
        return 1

    engine = create_engine_from_settings(settings)
    session_factory = create_session_factory(engine)

    # Bounded readiness check with secret-free diagnostics (handles post-boot DB startup lag).
    try:
        health, _attempts = await wait_for_database_ready(
            engine,
            timeout_seconds=db_wait_timeout,
            poll_interval_seconds=2.0,
        )
    except (KeyboardInterrupt, asyncio.CancelledError):
        await engine.dispose()
        raise

    if not health.ok:
        await engine.dispose()
        print(
            f"SMIP Pipeline database error: PostgreSQL is unreachable ({health.detail}).",
            file=sys.stderr,
        )
        return 1

    cg = CoinGeckoProvider(settings)
    onchain = OnchainProvider(settings)
    solana = SolanaRPCProvider(settings)
    policy = ReportAutomationPolicy.from_settings(settings)
    v2_policy = (
        V2HierarchicalReportingPolicy.from_settings(settings)
        if settings.v2_public_reports_enabled
        else None
    )
    reporting_enabled = (v2_policy is not None and v2_policy.enabled) or policy.enabled
    gemini = (
        GeminiReportClient(settings)
        if reporting_enabled and settings.gemini_configured
        else None
    )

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
            gemini_client=gemini,
            report_policy=policy,
            v2_report_policy=v2_policy,
        )
    except (OSError, SQLAlchemyError) as exc:
        print(
            f"SMIP Pipeline database error: {type(exc).__name__}: {sanitize_text(str(exc))}",
            file=sys.stderr,
        )
        return 1
    finally:
        closers = [cg.aclose(), onchain.aclose(), solana.aclose()]
        if gemini is not None:
            closers.append(gemini.aclose())
        await asyncio.gather(*closers)
        await engine.dispose()

    for line in format_pipeline_summary(result):
        print(line)

    return exit_code_for_result(result)


def exit_code_for_signal(signum: int | None) -> int:
    """Return standard POSIX exit code (128 + signum) for SIGINT/SIGTERM."""
    if signum == signal.SIGTERM:
        return 143
    return 130


async def _run_with_signal_handling(args: argparse.Namespace) -> int:
    """Run `_run_cli` with graceful asyncio cancellation on SIGTERM and SIGINT.

    Cancels the active pipeline task once on the first termination signal so
    in-flight cleanup (finalizing active ingestion runs, report claims,
    pipeline_runs, and releasing the PostgreSQL advisory lock) completes cleanly
    before returning a deterministic non-zero POSIX exit code (143 for SIGTERM,
    130 for SIGINT).
    """
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(_run_cli(args))
    received_signal: int | None = None

    def _request_shutdown(sig: int) -> None:
        nonlocal received_signal
        if received_signal is None:
            received_signal = sig
            task.cancel()

    registered: list[int] = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _request_shutdown, sig)
            registered.append(sig)
        except (NotImplementedError, RuntimeError):
            pass

    try:
        return await task
    except asyncio.CancelledError:
        sig_name = "SIGTERM" if received_signal == signal.SIGTERM else "SIGINT"
        print(f"SMIP Pipeline interrupted by {sig_name}.", file=sys.stderr)
        return exit_code_for_signal(received_signal)
    finally:
        for sig in registered:
            loop.remove_signal_handler(sig)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return asyncio.run(_run_with_signal_handling(args))
    except KeyboardInterrupt:
        print("SMIP Pipeline interrupted by SIGINT.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
