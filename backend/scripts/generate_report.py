"""Manual CLI to generate and persist an evidence-backed AI research report draft.

Usage examples:
    uv run python -m backend.scripts.generate_report --scope market
    uv run python -m backend.scripts.generate_report --scope asset --mint So11111111111111111111111111111111111111112
    uv run python -m backend.scripts.generate_report --scope pool --pool 58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2
"""

import argparse
import asyncio
import json
import sys

from backend.config import get_database_settings
from backend.db.session import create_engine_from_settings, create_session_factory
from backend.reporting.gemini_client import GeminiReportClient
from backend.reporting.service import generate_and_persist_report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.scripts.generate_report",
        description="Generate an evidence-backed SMIP AI research report draft using Gemini.",
    )
    parser.add_argument("--scope", required=True, choices=("market", "asset", "pool"))
    parser.add_argument("--mint", default=None, help="Solana mint address (required when --scope asset).")
    parser.add_argument("--pool", default=None, help="Solana pool address (required when --scope pool).")
    parser.add_argument("--model", default=None, help="Optional Gemini model override.")
    parser.add_argument("--print-json", action="store_true", help="Print the full validated report JSON.")
    return parser


async def _run_cli(args: argparse.Namespace) -> int:
    if args.scope == "asset" and not args.mint:
        print("Error: --mint is required when --scope asset", file=sys.stderr)
        return 2
    if args.scope == "pool" and not args.pool:
        print("Error: --pool is required when --scope pool", file=sys.stderr)
        return 2

    settings = get_database_settings()
    engine = create_engine_from_settings(settings)
    session_factory = create_session_factory(engine)
    gemini = GeminiReportClient(settings, model_name=args.model)

    try:
        result = await generate_and_persist_report(
            session_factory,
            scope=args.scope,
            gemini_client=gemini,
            mint_address=args.mint,
            pool_address=args.pool,
        )
    finally:
        await gemini.aclose()
        await engine.dispose()

    print("SMIP AI Report Draft Created:")
    print(f"  report_id:      {result.report_id}")
    print(f"  scope:          {result.scope}")
    print(f"  status:         {result.status}")
    print(f"  title:          {result.title}")
    print(f"  model_name:     {result.model_name}")
    print(f"  prompt_version: {result.prompt_version}")
    print(f"  evidence_count: {result.evidence_count} (cited: {len(result.cited_evidence_ids)})")
    if args.print_json:
        print(json.dumps(result.report.model_dump(mode="json"), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(_run_cli(args))


if __name__ == "__main__":
    sys.exit(main())
