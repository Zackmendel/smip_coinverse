"""Manual CLI entry point for SMIP Step 2.3 ingestion jobs.

Usage examples:
    uv run python -m backend.scripts.ingest --job seed
    uv run python -m backend.scripts.ingest --job supply
    uv run python -m backend.scripts.ingest --job market
    uv run python -m backend.scripts.ingest --job pools
    uv run python -m backend.scripts.ingest --job pool_details
    uv run python -m backend.scripts.ingest --job news
    uv run python -m backend.scripts.ingest --job holders
    uv run python -m backend.scripts.ingest --job all
"""

import argparse
import asyncio
from pathlib import Path
import sys

from backend.config import get_settings
from backend.db.session import create_engine_from_settings, create_session_factory
from backend.ingestion.context import IngestionContext
from backend.ingestion.jobs import ALL_JOBS_ORDER, JOB_REGISTRY
from backend.ingestion.runner import JobExecutionSummary, run_ingestion_job
from backend.ingestion.watchlist import DEFAULT_WATCHLIST_PATH, load_watchlist
from backend.providers.coingecko import CoinGeckoProvider
from backend.providers.onchain import OnchainProvider
from backend.providers.solana_rpc import SolanaRPCProvider

VALID_JOB_CHOICES: tuple[str, ...] = (*JOB_REGISTRY.keys(), "all")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.scripts.ingest",
        description="Run manual SMIP data ingestion jobs against PostgreSQL.",
    )
    parser.add_argument(
        "--job",
        required=True,
        choices=VALID_JOB_CHOICES,
        help="Ingestion job to execute ('all' runs seed, supply, market, pools, news).",
    )
    parser.add_argument(
        "--watchlist",
        type=Path,
        default=DEFAULT_WATCHLIST_PATH,
        help=f"Path to declarative watchlist JSON (default: {DEFAULT_WATCHLIST_PATH}).",
    )
    return parser


def resolve_job_names(job_arg: str) -> list[str]:
    if job_arg == "all":
        return list(ALL_JOBS_ORDER)
    if job_arg not in JOB_REGISTRY:
        raise ValueError(f"Unknown job: {job_arg!r}")
    return [job_arg]


async def execute_jobs(ctx: IngestionContext, job_names: list[str]) -> list[JobExecutionSummary]:
    summaries: list[JobExecutionSummary] = []
    for name in job_names:
        source, job_fn = JOB_REGISTRY[name]
        summary = await run_ingestion_job(ctx, job_name=name, source=source, job_fn=job_fn)
        summaries.append(summary)
    return summaries


def format_summary_lines(summaries: list[JobExecutionSummary]) -> list[str]:
    lines = ["SMIP Ingestion Summary:"]
    for s in summaries:
        line = (
            f"  - job={s.job_name} source={s.source} status={s.status} "
            f"records_written={s.records_written} requests={s.requests_made} run_id={s.run_id}"
        )
        lines.append(line)
        for err in s.errors:
            lines.append(f"      error: {err}")
    return lines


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
        summaries = await execute_jobs(ctx, resolve_job_names(args.job))
    finally:
        await asyncio.gather(cg.aclose(), onchain.aclose(), solana.aclose())
        await engine.dispose()

    for line in format_summary_lines(summaries):
        print(line)

    if any(s.status == "failed" for s in summaries):
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(_run_cli(args))


if __name__ == "__main__":
    sys.exit(main())
