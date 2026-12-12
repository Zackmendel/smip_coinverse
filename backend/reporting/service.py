"""End-to-end evidence-backed AI report generation and draft persistence service."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
import uuid
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.ingestion.serialization import to_jsonb_safe
from backend.models.intelligence import AiReport
from backend.reporting.evidence_selector import select_evidence_package
from backend.reporting.gemini_client import PROMPT_VERSION
from backend.reporting.schemas import (
    EvidencePackage,
    GeminiUsageMetadata,
    GeneratedReportContent,
    ReportScope,
    validate_report_against_evidence,
)
from backend.repositories.evidence import attach_report_evidence


@dataclass(frozen=True, slots=True)
class PersistedReportResult:
    report_id: uuid.UUID
    scope: ReportScope
    status: str
    title: str
    model_name: str
    prompt_version: str
    evidence_count: int
    cited_evidence_ids: tuple[str, ...]
    report: GeneratedReportContent
    usage_metadata: GeminiUsageMetadata | None = None


async def generate_and_persist_report(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    scope: ReportScope,
    gemini_client: Any,
    mint_address: str | None = None,
    pool_address: str | None = None,
    as_of: datetime | None = None,
    trigger_key: str | None = None,
    preselected_package: EvidencePackage | None = None,
) -> PersistedReportResult:
    """Select evidence, generate & validate report via Gemini, and persist as an immutable-evidence draft.

    Guarantees:
    - Never gives Gemini direct database access.
    - Rejects invalid JSON, schema errors, scope mismatches, or unknown evidence_ids
      BEFORE inserting anything into PostgreSQL.
    - Always persists new reports with `status='draft'` (never auto-approved or
      auto-published, and never overwrites prior reports).
    - Persists every evidence item in the package via `attach_report_evidence()`
      with polymorphic DB reference validation and immutable JSONB snapshots.
    """
    if preselected_package is not None:
        package = preselected_package
    else:
        async with session_factory() as session:
            package = await select_evidence_package(
                session,
                scope=scope,
                mint_address=mint_address,
                pool_address=pool_address,
                as_of=as_of,
            )

    generated: GeneratedReportContent = await gemini_client.generate_report(package)
    raw_usage = getattr(gemini_client, "last_usage_metadata", None)
    usage_metadata = raw_usage if isinstance(raw_usage, GeminiUsageMetadata) else None
    cited_ids = validate_report_against_evidence(generated, package)

    model_name = getattr(gemini_client, "model_name", "unknown")
    prompt_version = getattr(gemini_client, "prompt_version", PROMPT_VERSION)

    # Persist deterministically computed freshness metadata alongside the validated report JSON,
    # and ensure all deterministic data_gaps are preserved in limitations.
    report_payload = to_jsonb_safe(generated)
    report_payload["report_freshness"] = package.report_freshness
    report_payload["as_of"] = package.as_of.isoformat()
    report_payload["earliest_evidence_at"] = (
        package.earliest_evidence_at.isoformat() if package.earliest_evidence_at else None
    )
    report_payload["latest_evidence_at"] = (
        package.latest_evidence_at.isoformat() if package.latest_evidence_at else None
    )
    if usage_metadata is not None:
        report_payload["llm_usage"] = usage_metadata.to_dict()
    existing_lims = list(report_payload.get("limitations", []))
    for gap in package.data_gaps:
        if gap not in existing_lims:
            existing_lims.append(gap)
    report_payload["limitations"] = existing_lims

    async with session_factory() as session:
        report_row = AiReport(
            scope_type=package.scope,
            asset_id=package.asset_id,
            pool_id=package.pool_id,
            status="draft",  # Always draft; never auto-approved or auto-published
            title=generated.title,
            report_json=report_payload,
            model_name=model_name,
            prompt_version=prompt_version,
            trigger_key=trigger_key,
        )
        session.add(report_row)
        await session.flush()

        for item in package.items:
            snapshot_with_ref = {
                "evidence_id": item.evidence_id,
                "cited_in_report": item.evidence_id in cited_ids,
                "raw_api_response_id": item.raw_api_response_id,
                **item.snapshot,
            }
            await attach_report_evidence(
                session,
                report_id=report_row.id,
                evidence_type=item.evidence_type,
                source=item.source,
                record_id=item.record_id,
                observed_at=item.observed_at,
                ingested_at=item.ingested_at,
                ingestion_run_id=item.ingestion_run_id,
                source_url=item.source_url,
                evidence_snapshot=snapshot_with_ref,
                verify_reference=True,
            )

        await session.commit()

        return PersistedReportResult(
            report_id=report_row.id,
            scope=package.scope,
            status=report_row.status,
            title=report_row.title,
            model_name=model_name,
            prompt_version=prompt_version,
            evidence_count=len(package.items),
            cited_evidence_ids=tuple(cited_ids),
            report=generated,
            usage_metadata=usage_metadata,
        )
