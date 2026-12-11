"""Repository queries and transactional review workflows for AI research reports.

Read queries expose persisted reports, immutable evidence snapshots, and
append-only approval history. Mutating review operations acquire a PostgreSQL
row-level lock (`SELECT ... FOR UPDATE`) on `ai_reports`, enforce the explicit
status transition matrix, and append audit records to `report_approvals` without
ever mutating `report_evidence` or triggering publication.
"""

from datetime import datetime, timezone
from typing import Literal
import uuid
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.intelligence import AiReport, ReportApproval, ReportEvidence

ReviewDecision = Literal["approved", "changes_requested", "rejected"]

# Explicit report status transition matrix enforced by the repository layer.
SUBMIT_FOR_REVIEW_ALLOWED_FROM: frozenset[str] = frozenset({"draft"})
REVIEW_DECISION_ALLOWED_FROM: frozenset[str] = frozenset({"in_review"})
REVIEW_DECISION_TARGET_STATUS: dict[str, str] = {
    "approved": "approved",
    "changes_requested": "draft",
    "rejected": "rejected",
}


class ReportNotFoundError(LookupError):
    """Raised when a target AI report does not exist."""

    def __init__(self, report_id: uuid.UUID) -> None:
        self.report_id = report_id
        super().__init__(f"Report {report_id} not found")


class InvalidReportTransitionError(ValueError):
    """Raised when a requested review action is invalid for the report's current status."""

    def __init__(
        self,
        *,
        report_id: uuid.UUID,
        action: str,
        current_status: str,
        allowed_from: frozenset[str],
    ) -> None:
        self.report_id = report_id
        self.action = action
        self.current_status = current_status
        self.allowed_from = allowed_from
        allowed_str = ", ".join(sorted(allowed_from))
        super().__init__(
            f"Cannot perform '{action}' on report {report_id} while status is "
            f"'{current_status}' (allowed from: {allowed_str})"
        )


async def list_ai_reports(
    session: AsyncSession,
    *,
    scope_type: str | None = None,
    status: str | None = None,
    asset_id: uuid.UUID | None = None,
    pool_id: uuid.UUID | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[AiReport], int]:
    """Return paginated AI reports ordered deterministically newest-first."""
    base = select(AiReport)
    if scope_type is not None:
        base = base.where(AiReport.scope_type == scope_type)
    if status is not None:
        base = base.where(AiReport.status == status)
    if asset_id is not None:
        base = base.where(AiReport.asset_id == asset_id)
    if pool_id is not None:
        base = base.where(AiReport.pool_id == pool_id)
    if start is not None:
        base = base.where(AiReport.generated_at >= start)
    if end is not None:
        base = base.where(AiReport.generated_at <= end)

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


async def _load_report_evidence_and_approvals(
    session: AsyncSession,
    report_id: uuid.UUID,
) -> tuple[list[ReportEvidence], list[ReportApproval]]:
    evidence = list(
        (
            await session.execute(
                select(ReportEvidence)
                .where(ReportEvidence.report_id == report_id)
                .order_by(ReportEvidence.id.asc())
            )
        )
        .scalars()
        .all()
    )
    approvals = list(
        (
            await session.execute(
                select(ReportApproval)
                .where(ReportApproval.report_id == report_id)
                .order_by(desc(ReportApproval.decided_at), desc(ReportApproval.id))
            )
        )
        .scalars()
        .all()
    )
    return evidence, approvals


async def get_ai_report_with_evidence(
    session: AsyncSession,
    report_id: uuid.UUID,
) -> tuple[AiReport, list[ReportEvidence]] | None:
    """Return an AiReport and its ordered immutable ReportEvidence rows."""
    report = (await session.execute(select(AiReport).where(AiReport.id == report_id))).scalar_one_or_none()
    if report is None:
        return None
    evidence, _ = await _load_report_evidence_and_approvals(session, report.id)
    return report, evidence


async def get_ai_report_detail(
    session: AsyncSession,
    report_id: uuid.UUID,
) -> tuple[AiReport, list[ReportEvidence], list[ReportApproval]] | None:
    """Return an AiReport, its immutable evidence, and its append-only approval history."""
    report = (await session.execute(select(AiReport).where(AiReport.id == report_id))).scalar_one_or_none()
    if report is None:
        return None
    evidence, approvals = await _load_report_evidence_and_approvals(session, report.id)
    return report, evidence, approvals


async def submit_report_for_review(
    session: AsyncSession,
    report_id: uuid.UUID,
) -> tuple[AiReport, list[ReportEvidence], list[ReportApproval]]:
    """Transition a draft report to `in_review` under a row-level lock.

    Does not write to `report_approvals` (whose schema records review decisions:
    approved, changes_requested, rejected) and never modifies `report_evidence`.
    Caller is responsible for committing the enclosing transaction.
    """
    report = (
        await session.execute(
            select(AiReport).where(AiReport.id == report_id).with_for_update()
        )
    ).scalar_one_or_none()
    if report is None:
        raise ReportNotFoundError(report_id)

    if report.status not in SUBMIT_FOR_REVIEW_ALLOWED_FROM:
        raise InvalidReportTransitionError(
            report_id=report_id,
            action="submit_for_review",
            current_status=report.status,
            allowed_from=SUBMIT_FOR_REVIEW_ALLOWED_FROM,
        )

    report.status = "in_review"
    report.updated_at = datetime.now(timezone.utc)
    await session.flush()

    evidence, approvals = await _load_report_evidence_and_approvals(session, report.id)
    return report, evidence, approvals


async def record_report_review_decision(
    session: AsyncSession,
    *,
    report_id: uuid.UUID,
    decision: ReviewDecision,
    reviewer: str,
    notes: str | None = None,
) -> tuple[AiReport, ReportApproval, list[ReportEvidence], list[ReportApproval]]:
    """Atomically record a human review decision and transition report status.

    Acquires `SELECT ... FOR UPDATE` on `ai_reports` so concurrent or repeated
    decisions on the same report serialize cleanly and only the first valid
    transition succeeds. Inserts a new append-only row into `report_approvals`,
    never mutates historical approvals or `report_evidence`, and never creates
    `report_publications`.
    """
    target_status = REVIEW_DECISION_TARGET_STATUS.get(decision)
    if target_status is None:
        raise ValueError(f"Unsupported review decision: {decision!r}")

    clean_reviewer = reviewer.strip()
    if not clean_reviewer:
        raise ValueError("reviewer must be a non-empty string")
    clean_notes = notes.strip() if notes is not None else None
    if clean_notes == "":
        clean_notes = None

    report = (
        await session.execute(
            select(AiReport).where(AiReport.id == report_id).with_for_update()
        )
    ).scalar_one_or_none()
    if report is None:
        raise ReportNotFoundError(report_id)

    if report.status not in REVIEW_DECISION_ALLOWED_FROM:
        raise InvalidReportTransitionError(
            report_id=report_id,
            action=decision,
            current_status=report.status,
            allowed_from=REVIEW_DECISION_ALLOWED_FROM,
        )

    now = datetime.now(timezone.utc)
    approval = ReportApproval(
        report_id=report.id,
        reviewer=clean_reviewer,
        decision=decision,
        notes=clean_notes,
        decided_at=now,
    )
    session.add(approval)
    report.status = target_status
    report.updated_at = now
    await session.flush()

    evidence, approvals = await _load_report_evidence_and_approvals(session, report.id)
    return report, approval, evidence, approvals
