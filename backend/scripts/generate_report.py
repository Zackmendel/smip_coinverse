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
from backend.models.intelligence import ALLOWED_REPORT_TYPES
from backend.reporting.gemini_client import GeminiReportClient
from backend.reporting.service import generate_and_persist_report
from backend.reporting.taxonomy import get_report_template


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.scripts.generate_report",
        description="Generate an evidence-backed SMIP AI research report using Gemini.",
    )
    parser.add_argument(
        "--scope",
        default=None,
        choices=("ecosystem", "market", "asset", "pool"),
        help="Report scope (defaults to the report_type's canonical scope; required for legacy_v1).",
    )
    parser.add_argument(
        "--report-type",
        default="legacy_v1",
        choices=ALLOWED_REPORT_TYPES,
        help="Canonical V2 report type (default: legacy_v1).",
    )
    parser.add_argument(
        "--visibility",
        default=None,
        choices=("public", "internal", "private"),
        help="Visibility ('public' auto-publishes validated V2 reports; default 'internal' for legacy_v1, 'public' for V2).",
    )
    parser.add_argument("--mint", default=None, help="Solana mint address (required when --scope asset).")
    parser.add_argument("--pool", default=None, help="Solana pool address (required when --scope pool).")
    parser.add_argument("--model", default=None, help="Optional Gemini model override.")
    parser.add_argument("--print-json", action="store_true", help="Print the full validated report JSON.")
    return parser


async def _run_cli(args: argparse.Namespace) -> int:
    template = get_report_template(args.report_type)
    scope = args.scope or template.default_scope
    visibility = args.visibility or ("internal" if args.report_type == "legacy_v1" else "public")

    if scope == "asset" and not args.mint:
        print("Error: --mint is required when --scope asset", file=sys.stderr)
        return 2
    if scope == "pool" and not args.pool:
        print("Error: --pool is required when --scope pool", file=sys.stderr)
        return 2

    settings = get_database_settings()
    engine = create_engine_from_settings(settings)
    session_factory = create_session_factory(engine)
    gemini = GeminiReportClient(settings, model_name=args.model)

    try:
        result = await generate_and_persist_report(
            session_factory,
            scope=scope,
            gemini_client=gemini,
            mint_address=args.mint,
            pool_address=args.pool,
            report_type=args.report_type,
            visibility=visibility,
            persist_withheld_on_validation_failure=(visibility == "public" and args.report_type != "legacy_v1"),
        )
    finally:
        await gemini.aclose()
        await engine.dispose()

    print("SMIP AI Report Persisted:")
    print(f"  report_id:          {result.report_id}")
    print(f"  report_type:        {result.report_type}")
    print(f"  scope:              {result.scope}")
    print(f"  visibility:         {result.visibility}")
    print(f"  publication_status: {result.publication_status}")
    print(f"  validation_status:  {result.validation_status}")
    print(f"  slug:               {result.slug or 'n/a'}")
    print(f"  status (review):    {result.status}")
    print(f"  title:              {result.title}")
    print(f"  model_name:         {result.model_name}")
    print(f"  prompt_version:     {result.prompt_version}")
    print(f"  evidence_count:     {result.evidence_count} (cited: {len(result.cited_evidence_ids)})")
    print(f"  relations_count:    {result.relations_count}")
    if args.print_json:
        print(json.dumps(result.report.model_dump(mode="json"), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(_run_cli(args))


if __name__ == "__main__":
    sys.exit(main())
