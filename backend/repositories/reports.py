"""Read-only repository queries for persisted AI research reports and immutable evidence."""

import uuid
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.intelligence import AiReport, ReportEvidence


async def list_ai_reports(
    session: AsyncSession,
    *,
    scope_type: str | None = None,
    status: str | None = None,
    asset_id: uuid.UUID | None = None,
    pool_id: uuid.UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[AiReport], int]:
    """Return paginated AI reports ordered newest-first."""
    base = select(AiReport)
    if scope_type is not None:
        base = base.where(AiReport.scope_type == scope_type)
    if status is not None:
        base = base.where(AiReport.status == status)
    if asset_id is not None:
        base = base.where(AiReport.asset_id == asset_id)
    if pool_id is not None:
        base = base.where(AiReport.pool_id == pool_id)

    total = int((await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one())
    items = list(
        (
            await session.execute(
                base.order_by(desc(AiReport.generated_at), desc(AiReport.id)).limit(limit).offset(offset)
            )
        )
        .scalars()
        .all()
    )
    return items, total


async def get_ai_report_with_evidence(
    session: AsyncSession,
    report_id: uuid.UUID,
) -> tuple[AiReport, list[ReportEvidence]] | None:
    """Return an AiReport and its ordered immutable ReportEvidence rows."""
    report = (await session.execute(select(AiReport).where(AiReport.id == report_id))).scalar_one_or_none()
    if report is None:
        return None
    evidence = list(
        (
            await session.execute(
                select(ReportEvidence)
                .where(ReportEvidence.report_id == report.id)
                .order_by(ReportEvidence.id.asc())
            )
        )
        .scalars()
        .all()
    )
    return report, evidence
