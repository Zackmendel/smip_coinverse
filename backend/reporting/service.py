"""End-to-end evidence-backed AI report generation, validation, and persistence service.

Strictly separates two workflows:
- Workflow A (V2.3 Public Editorial, `visibility='public'`): validated reports auto-publish
  with `publication_status='published'`, `validation_status='passed'`, permanent `slug`, and
  `published_at`, without entering human review (`report_approvals`) or Telegram publishing.
  Failed validation withholds the report (`publication_status='withheld'`, `validation_status='failed'`).
- Workflow B (V1 / Internal / Private drafts): persisted with `status='draft'` and
  `publication_status='unpublished'` for human review and controlled distribution.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any
import uuid
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.ingestion.serialization import to_jsonb_safe
from backend.ingestion.timestamps import require_utc_datetime
from backend.models.intelligence import AiReport, ReportRelation
from backend.reporting.evidence_selector import select_evidence_package, select_v2_evidence_package
from backend.reporting.gemini_client import PROMPT_VERSION
from backend.reporting.schemas import (
    EvidencePackage,
    GeminiUsageMetadata,
    GeneratedReportContent,
    ReportRelationCandidate,
    ReportScope,
    ReportValidationError,
    validate_report_against_evidence,
)
from backend.reporting.taxonomy import (
    PublicationStatus,
    ReportType,
    ReportVisibility,
    ValidationStatus,
    build_report_slug,
    get_report_template,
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
    report_type: ReportType = "legacy_v1"
    visibility: ReportVisibility = "internal"
    publication_status: PublicationStatus = "unpublished"
    validation_status: ValidationStatus = "passed"
    slug: str | None = None
    version: int = 1
    published_at: datetime | None = None
    coverage_start_at: datetime | None = None
    coverage_end_at: datetime | None = None
    relations_count: int = 0
    validation_errors: tuple[str, ...] = ()


async def _resolve_unique_slug(
    session: AsyncSession,
    *,
    report_type: ReportType,
    coverage_end_at: datetime,
    subject_label: str | None = None,
    report_id: uuid.UUID | None = None,
) -> tuple[str, int]:
    """Generate a deterministic permanent slug, bumping `-v{N}` if an earlier revision exists."""
    version = 1
    while True:
        candidate = build_report_slug(
            report_type,
            coverage_end_at=coverage_end_at,
            subject_label=subject_label,
            report_id=report_id,
            version=version,
        )
        exists = (
            await session.execute(select(AiReport.id).where(AiReport.slug == candidate).limit(1))
        ).scalar_one_or_none()
        if exists is None:
            return candidate, version
        version += 1


async def _persist_report_relations(
    session: AsyncSession,
    *,
    report_id: uuid.UUID,
    relations: tuple[ReportRelationCandidate, ...],
) -> int:
    """Persist deduplicated typed-FK report_relations rows for a report."""
    seen: set[tuple[str, Any]] = set()
    inserted = 0
    for rel in relations:
        if rel.related_report_id == report_id:
            continue
        target = (
            rel.related_report_id
            or rel.intelligence_event_id
            or rel.asset_id
            or rel.pool_id
            or rel.news_item_id
        )
        if target is None:
            continue
        key = (rel.relation_type, target)
        if key in seen:
            continue
        seen.add(key)
        session.add(
            ReportRelation(
                report_id=report_id,
                relation_type=rel.relation_type,
                related_report_id=rel.related_report_id,
                intelligence_event_id=rel.intelligence_event_id,
                asset_id=rel.asset_id,
                pool_id=rel.pool_id,
                news_item_id=rel.news_item_id,
            )
        )
        inserted += 1
    if inserted > 0:
        await session.flush()
    return inserted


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
    report_type: ReportType = "legacy_v1",
    visibility: ReportVisibility = "internal",
    coverage_start_at: datetime | None = None,
    coverage_end_at: datetime | None = None,
    event_id: uuid.UUID | None = None,
    persist_withheld_on_validation_failure: bool = False,
    slug_subject: str | None = None,
    owner_user_id: uuid.UUID | None = None,
    custom_instructions: str | None = None,
) -> PersistedReportResult:
    """Select evidence, generate & validate report via Gemini, and persist with immutable evidence.

    Guarantees:
    - Never gives Gemini direct database access.
    - Enforces deterministic numeric, unit, temporal, freshness, and evidence-ID validation.
    - V1 / internal drafts remain `status='draft'`, `publication_status='unpublished'`.
    - V2 public reports (`visibility='public'`, `report_type != 'legacy_v1'`) auto-publish
      only when validation passes (`publication_status='published'`, `validation_status='passed'`,
      permanent `slug`, `published_at`), and are withheld (`publication_status='withheld'`,
      `validation_status='failed'`) if validation fails when `persist_withheld_on_validation_failure=True`.
    - Never invokes Telegram publishing or human `report_approvals`.
    """
    if visibility == "private" and owner_user_id is None:
        raise ValueError("Private reports must specify owner_user_id.")

    if preselected_package is not None:
        package = preselected_package
    else:
        async with session_factory() as session:
            if report_type != "legacy_v1":
                package = await select_v2_evidence_package(
                    session,
                    report_type=report_type,
                    scope=scope,
                    mint_address=mint_address,
                    pool_address=pool_address,
                    event_id=event_id,
                    coverage_start_at=coverage_start_at,
                    coverage_end_at=coverage_end_at,
                    as_of=as_of,
                )
            else:
                package = await select_evidence_package(
                    session,
                    scope=scope,
                    mint_address=mint_address,
                    pool_address=pool_address,
                    as_of=as_of,
                )

    effective_report_type: ReportType = package.report_type if report_type == "legacy_v1" else report_type
    if custom_instructions and custom_instructions.strip():
        package = replace(package, custom_instructions=custom_instructions.strip())
    effective_cov_start = coverage_start_at or package.coverage_start_at
    effective_cov_end = coverage_end_at or package.coverage_end_at

    generated: GeneratedReportContent = await gemini_client.generate_report(package)
    raw_usage = getattr(gemini_client, "last_usage_metadata", None)
    usage_metadata = raw_usage if isinstance(raw_usage, GeminiUsageMetadata) else None

    validation_errors: list[str] = []
    cited_ids: list[str] = []
    try:
        cited_ids = validate_report_against_evidence(generated, package)
    except ReportValidationError as exc:
        if not persist_withheld_on_validation_failure:
            raise
        validation_errors.append(str(exc))

    template = get_report_template(effective_report_type)
    model_name = getattr(gemini_client, "model_name", "unknown")
    default_prompt_ver = template.prompt_version if effective_report_type != "legacy_v1" else PROMPT_VERSION
    prompt_version = getattr(gemini_client, "prompt_version", default_prompt_ver)

    report_payload = to_jsonb_safe(generated)
    report_payload["report_type"] = effective_report_type
    report_payload["report_freshness"] = package.report_freshness
    report_payload["as_of"] = package.as_of.isoformat()
    report_payload["earliest_evidence_at"] = (
        package.earliest_evidence_at.isoformat() if package.earliest_evidence_at else None
    )
    report_payload["latest_evidence_at"] = (
        package.latest_evidence_at.isoformat() if package.latest_evidence_at else None
    )
    if effective_cov_start is not None:
        report_payload["coverage_start_at"] = effective_cov_start.isoformat()
    if effective_cov_end is not None:
        report_payload["coverage_end_at"] = effective_cov_end.isoformat()
    if usage_metadata is not None:
        report_payload["llm_usage"] = usage_metadata.to_dict()
    if package.custom_instructions:
        report_payload["custom_instructions"] = package.custom_instructions
    existing_lims = list(report_payload.get("limitations", []))
    for gap in package.data_gaps:
        if gap not in existing_lims:
            existing_lims.append(gap)
    report_payload["limitations"] = existing_lims

    now_utc = (
        require_utc_datetime(as_of, field_name="as_of")
        if as_of is not None
        else datetime.now(timezone.utc)
    )
    validation_passed = len(validation_errors) == 0

    if not validation_passed:
        validation_status: ValidationStatus = "failed"
        publication_status: PublicationStatus = "withheld"
        published_at: datetime | None = None
        slug: str | None = None
        version = 1
    elif visibility == "public" and effective_report_type != "legacy_v1":
        validation_status = "passed"
        publication_status = "published"
        published_at = now_utc
        slug = None  # resolved atomically inside session below
        version = 1
    else:
        validation_status = "passed"
        publication_status = "unpublished"
        published_at = None
        slug = None
        version = 1

    async with session_factory() as session:
        pre_report_id = uuid.uuid4()
        if publication_status == "published":
            slug, version = await _resolve_unique_slug(
                session,
                report_type=effective_report_type,
                coverage_end_at=effective_cov_end or package.as_of,
                subject_label=slug_subject or mint_address or pool_address,
                report_id=pre_report_id,
            )

        report_row = AiReport(
            id=pre_report_id,
            scope_type=package.scope,
            asset_id=package.asset_id,
            pool_id=package.pool_id,
            owner_user_id=owner_user_id,
            status="draft",  # V1 review status stays draft; public workflow uses publication_status
            report_type=effective_report_type,
            visibility=visibility,
            publication_status=publication_status,
            validation_status=validation_status,
            slug=slug,
            version=version,
            coverage_start_at=effective_cov_start,
            coverage_end_at=effective_cov_end,
            published_at=published_at,
            validation_errors_json=validation_errors,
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

        relations_count = await _persist_report_relations(
            session,
            report_id=report_row.id,
            relations=package.relations,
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
            report_type=effective_report_type,
            visibility=visibility,
            publication_status=publication_status,
            validation_status=validation_status,
            slug=slug,
            version=version,
            published_at=published_at,
            coverage_start_at=effective_cov_start,
            coverage_end_at=effective_cov_end,
            relations_count=relations_count,
            validation_errors=tuple(validation_errors),
        )
