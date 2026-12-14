"""Owner-scoped repositories for V2.6-C3 subscriber research requests and private Review Desk.

Security & tenant-isolation invariants:
- Every query and mutation requires an explicit `owner_user_id: uuid.UUID`.
- Cross-tenant lookups return `None` or raise `ResearchNotFoundError` (mapped to HTTP 404).
- Quota enforcement uses a transaction-scoped PostgreSQL advisory lock
  (`pg_advisory_xact_lock`) keyed by `user_id` so concurrent submissions cannot exceed
  the per-subscriber UTC daily limit.
- Client idempotency keys are checked before quota enforcement so retries never consume
  an extra daily quota slot.
- Private report review reuses the existing append-only `report_approvals` state machine
  and never mutates `report_evidence` or validated report claims.
"""

from datetime import datetime, timezone
from typing import Any
import uuid

from sqlalchemy import desc, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.intelligence import (
    AiReport,
    ReportApproval,
    ReportEvidence,
    ReportPublication,
)
from backend.models.registry import Asset, Pool
from backend.models.workspace import (
    ALLOWED_RESEARCH_REQUEST_TYPES,
    UserResearchRequest,
)
from backend.repositories import reports as reports_repo

MAX_CUSTOM_INSTRUCTIONS_LEN = 1000
MAX_SOCIAL_DRAFT_LEN = 3800


class ResearchNotFoundError(LookupError):
    """Raised when a target asset/pool, research request, or private report is missing or not owned."""


class ResearchValidationError(ValueError):
    """Raised when request type/scope/target, idempotency key, or draft text is invalid."""


class ResearchQuotaExceededError(RuntimeError):
    """Raised when a subscriber has exhausted their UTC daily research request quota."""

    def __init__(self, *, quota: int, used: int) -> None:
        self.quota = quota
        self.used = used
        super().__init__(
            f"Daily research request quota reached ({used}/{quota} requests used for today UTC)."
        )


class ResearchConflictError(RuntimeError):
    """Raised when a private report state transition or draft edit is not permitted."""


def _normalize_idempotency_key(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > 128:
        raise ResearchValidationError(
            "client_idempotency_key must be between 1 and 128 non-whitespace characters."
        )
    return cleaned


def _normalize_custom_instructions(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if len(cleaned) > MAX_CUSTOM_INSTRUCTIONS_LEN:
        raise ResearchValidationError(
            f"custom_instructions must be at most {MAX_CUSTOM_INSTRUCTIONS_LEN} characters."
        )
    return cleaned


def _validate_type_scope_target(
    *,
    report_type: str,
    scope_type: str,
    asset_id: uuid.UUID | None,
    pool_id: uuid.UUID | None,
) -> None:
    if report_type not in ALLOWED_RESEARCH_REQUEST_TYPES:
        raise ResearchValidationError(
            f"Unsupported research report_type '{report_type}'. "
            f"Supported: {list(ALLOWED_RESEARCH_REQUEST_TYPES)}"
        )

    if report_type in ("token_research", "price_movement"):
        if scope_type != "asset" or asset_id is None or pool_id is not None:
            raise ResearchValidationError(
                f"report_type '{report_type}' requires scope_type='asset' with asset_id and no pool_id."
            )
    elif report_type == "onchain_activity":
        valid_ecosystem = scope_type == "ecosystem" and asset_id is None and pool_id is None
        valid_pool = scope_type == "pool" and pool_id is not None and asset_id is None
        if not (valid_ecosystem or valid_pool):
            raise ResearchValidationError(
                "report_type 'onchain_activity' requires either scope_type='ecosystem' "
                "(no asset_id/pool_id) or scope_type='pool' (with pool_id and no asset_id)."
            )


async def _enrich_requests(
    session: AsyncSession,
    rows: list[UserResearchRequest],
) -> list[dict[str, Any]]:
    if not rows:
        return []

    asset_ids = {r.asset_id for r in rows if r.asset_id is not None}
    pool_ids = {r.pool_id for r in rows if r.pool_id is not None}
    report_ids = {r.resulting_report_id for r in rows if r.resulting_report_id is not None}

    assets_map: dict[uuid.UUID, Asset] = {}
    if asset_ids:
        a_rows = (await session.execute(select(Asset).where(Asset.id.in_(asset_ids)))).scalars().all()
        assets_map = {a.id: a for a in a_rows}

    pools_map: dict[uuid.UUID, Pool] = {}
    if pool_ids:
        p_rows = (await session.execute(select(Pool).where(Pool.id.in_(pool_ids)))).scalars().all()
        pools_map = {p.id: p for p in p_rows}

    reports_map: dict[uuid.UUID, AiReport] = {}
    if report_ids:
        r_rows = (
            await session.execute(select(AiReport).where(AiReport.id.in_(report_ids)))
        ).scalars().all()
        reports_map = {rp.id: rp for rp in r_rows}

    enriched: list[dict[str, Any]] = []
    for req in rows:
        asset = assets_map.get(req.asset_id) if req.asset_id else None
        pool = pools_map.get(req.pool_id) if req.pool_id else None
        report = reports_map.get(req.resulting_report_id) if req.resulting_report_id else None
        enriched.append(
            {
                "id": req.id,
                "quota_date_utc": req.quota_date_utc,
                "client_idempotency_key": req.client_idempotency_key,
                "report_type": req.report_type,
                "scope_type": req.scope_type,
                "asset_id": req.asset_id,
                "asset_symbol": asset.symbol if asset else None,
                "asset_name": asset.name if asset else None,
                "asset_mint_address": asset.mint_address if asset else None,
                "pool_id": req.pool_id,
                "pool_name": pool.name if pool else None,
                "pool_address": pool.pool_address if pool else None,
                "custom_instructions": req.custom_instructions,
                "status": req.status,
                "attempts": req.attempts,
                "max_attempts": req.max_attempts,
                "next_retry_after": req.next_retry_after,
                "resulting_report_id": req.resulting_report_id,
                "resulting_report_title": report.title if report else None,
                "resulting_report_status": report.status if report else None,
                "resulting_report_validation_status": report.validation_status if report else None,
                "failure_kind": req.failure_kind,
                "error_message": req.error_message,
                "created_at": req.created_at,
                "completed_at": req.completed_at,
            }
        )
    return enriched


async def count_user_requests_for_utc_day(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    now: datetime | None = None,
) -> int:
    utc_day = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date()
    return int(
        (
            await session.execute(
                select(func.count(UserResearchRequest.id)).where(
                    UserResearchRequest.user_id == owner_user_id,
                    UserResearchRequest.quota_date_utc == utc_day,
                )
            )
        ).scalar_one()
    )


async def submit_research_request(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    client_idempotency_key: str,
    report_type: str,
    scope_type: str,
    asset_id: uuid.UUID | None = None,
    pool_id: uuid.UUID | None = None,
    custom_instructions: str | None = None,
    daily_quota: int = 5,
    max_attempts: int = 2,
    now: datetime | None = None,
) -> tuple[dict[str, Any], bool]:
    """Submit a pending private research request with client idempotency and atomic UTC daily quota."""
    clean_key = _normalize_idempotency_key(client_idempotency_key)
    clean_instructions = _normalize_custom_instructions(custom_instructions)
    _validate_type_scope_target(
        report_type=report_type,
        scope_type=scope_type,
        asset_id=asset_id,
        pool_id=pool_id,
    )

    if asset_id is not None:
        exists = (
            await session.execute(select(Asset.id).where(Asset.id == asset_id).limit(1))
        ).scalar_one_or_none()
        if exists is None:
            raise ResearchNotFoundError("Referenced Solana asset does not exist.")
    if pool_id is not None:
        exists = (
            await session.execute(select(Pool.id).where(Pool.id == pool_id).limit(1))
        ).scalar_one_or_none()
        if exists is None:
            raise ResearchNotFoundError("Referenced Solana pool does not exist.")

    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    utc_day = now_utc.date()

    # Transaction-scoped per-user advisory lock prevents concurrent quota bypass.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('smip_research_quota:' || :uid))"),
        {"uid": str(owner_user_id)},
    )

    # 1. Client idempotency check BEFORE quota check so retries never consume quota.
    existing = (
        await session.execute(
            select(UserResearchRequest).where(
                UserResearchRequest.user_id == owner_user_id,
                UserResearchRequest.client_idempotency_key == clean_key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        enriched = await _enrich_requests(session, [existing])
        return enriched[0], False

    # 2. Atomic UTC daily quota check.
    used_today = await count_user_requests_for_utc_day(
        session, owner_user_id=owner_user_id, now=now_utc
    )
    if used_today >= daily_quota:
        raise ResearchQuotaExceededError(quota=daily_quota, used=used_today)

    req_id = uuid.uuid4()
    req = UserResearchRequest(
        id=req_id,
        user_id=owner_user_id,
        quota_date_utc=utc_day,
        client_idempotency_key=clean_key,
        report_type=report_type,
        scope_type=scope_type,
        asset_id=asset_id,
        pool_id=pool_id,
        custom_instructions=clean_instructions,
        trigger_key=f"sub_req:{req_id}",
        status="pending",
        attempts=0,
        max_attempts=max_attempts,
    )
    session.add(req)
    await session.flush()

    enriched = await _enrich_requests(session, [req])
    return enriched[0], True


async def list_research_requests(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], int, int]:
    bounded_limit = max(1, min(limit, 200))
    bounded_offset = max(0, offset)

    base = select(UserResearchRequest).where(UserResearchRequest.user_id == owner_user_id)
    if status is not None:
        base = base.where(UserResearchRequest.status == status)

    total = int(
        (await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
    )
    rows = list(
        (
            await session.execute(
                base.order_by(desc(UserResearchRequest.created_at), UserResearchRequest.id)
                .limit(bounded_limit)
                .offset(bounded_offset)
            )
        )
        .scalars()
        .all()
    )
    enriched = await _enrich_requests(session, rows)
    used_today = await count_user_requests_for_utc_day(
        session, owner_user_id=owner_user_id, now=now
    )
    return enriched, total, used_today


async def get_research_request(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    request_id: uuid.UUID,
) -> dict[str, Any] | None:
    req = (
        await session.execute(
            select(UserResearchRequest).where(
                UserResearchRequest.id == request_id,
                UserResearchRequest.user_id == owner_user_id,
            )
        )
    ).scalar_one_or_none()
    if req is None:
        return None
    enriched = await _enrich_requests(session, [req])
    return enriched[0]


# ---------------------------------------------------------------------------
# Owner-Scoped Private Reports & Subscriber Review Desk
# ---------------------------------------------------------------------------


async def list_private_reports(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[AiReport], int]:
    bounded_limit = max(1, min(limit, 200))
    bounded_offset = max(0, offset)

    base = select(AiReport).where(
        AiReport.visibility == "private",
        AiReport.owner_user_id == owner_user_id,
    )
    if status is not None:
        base = base.where(AiReport.status == status)

    total = int(
        (await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
    )
    rows = list(
        (
            await session.execute(
                base.order_by(desc(AiReport.generated_at), AiReport.id)
                .limit(bounded_limit)
                .offset(bounded_offset)
            )
        )
        .scalars()
        .all()
    )
    return rows, total


async def _get_owned_private_report(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    report_id: uuid.UUID,
    for_update: bool = False,
) -> AiReport | None:
    stmt = select(AiReport).where(
        AiReport.id == report_id,
        AiReport.visibility == "private",
        AiReport.owner_user_id == owner_user_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_private_report_detail(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    report_id: uuid.UUID,
) -> tuple[
    AiReport,
    list[ReportEvidence],
    list[ReportApproval],
    list[ReportPublication],
    list[dict[str, Any]],
] | None:
    report = await _get_owned_private_report(
        session, owner_user_id=owner_user_id, report_id=report_id
    )
    if report is None:
        return None
    detail = await reports_repo.get_ai_report_detail(session, report.id)
    assert detail is not None
    report_row, evidence, approvals = detail
    publications = await reports_repo.list_report_publications(session, report.id)
    relations = await reports_repo.list_report_relations(session, report.id)
    return report_row, evidence, approvals, publications, relations


async def update_private_report_social_draft(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    report_id: uuid.UUID,
    social_draft_text: str | None,
) -> AiReport:
    """Update only the subscriber-editable social publication draft on an owned private report.

    Preserves validated report content, numeric claims, and immutable evidence untouched.
    """
    report = await _get_owned_private_report(
        session, owner_user_id=owner_user_id, report_id=report_id, for_update=True
    )
    if report is None:
        raise ResearchNotFoundError("Private report not found.")
    if report.validation_status != "passed":
        raise ResearchConflictError(
            "Cannot edit social draft for a report that did not pass evidence validation."
        )
    if report.status == "rejected":
        raise ResearchConflictError("Cannot edit social draft for a rejected report.")

    cleaned = social_draft_text.strip() if social_draft_text is not None else None
    if cleaned is not None and len(cleaned) > MAX_SOCIAL_DRAFT_LEN:
        raise ResearchValidationError(
            f"social_draft_text must be at most {MAX_SOCIAL_DRAFT_LEN} characters."
        )

    payload = dict(report.report_json) if isinstance(report.report_json, dict) else {}
    if cleaned:
        payload["subscriber_social_draft"] = cleaned
    else:
        payload.pop("subscriber_social_draft", None)
    payload["subscriber_social_draft_updated_at"] = datetime.now(timezone.utc).isoformat()
    report.report_json = payload
    report.updated_at = datetime.now(timezone.utc)
    await session.flush()
    return report


async def submit_private_report_for_review(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    report_id: uuid.UUID,
) -> tuple[
    AiReport,
    list[ReportEvidence],
    list[ReportApproval],
    list[ReportPublication],
    list[dict[str, Any]],
]:
    owned = await _get_owned_private_report(
        session, owner_user_id=owner_user_id, report_id=report_id, for_update=True
    )
    if owned is None:
        raise ResearchNotFoundError("Private report not found.")
    if owned.validation_status != "passed":
        raise ResearchConflictError(
            "Only reports that passed evidence validation can be submitted for review."
        )

    try:
        report, evidence, approvals = await reports_repo.submit_report_for_review(
            session, report_id, allow_private=True
        )
    except reports_repo.InvalidReportTransitionError as exc:
        raise ResearchConflictError(str(exc)) from exc

    publications = await reports_repo.list_report_publications(session, report.id)
    relations = await reports_repo.list_report_relations(session, report.id)
    return report, evidence, approvals, publications, relations


async def record_private_report_review_decision(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    report_id: uuid.UUID,
    decision: reports_repo.ReviewDecision,
    reviewer: str,
    notes: str | None = None,
) -> tuple[
    AiReport,
    ReportApproval,
    list[ReportEvidence],
    list[ReportApproval],
    list[ReportPublication],
    list[dict[str, Any]],
]:
    owned = await _get_owned_private_report(
        session, owner_user_id=owner_user_id, report_id=report_id, for_update=True
    )
    if owned is None:
        raise ResearchNotFoundError("Private report not found.")

    try:
        report, approval, evidence, approvals = await reports_repo.record_report_review_decision(
            session,
            report_id=report_id,
            decision=decision,
            reviewer=reviewer,
            notes=notes,
            allow_private=True,
        )
    except reports_repo.InvalidReportTransitionError as exc:
        raise ResearchConflictError(str(exc)) from exc

    publications = await reports_repo.list_report_publications(session, report.id)
    relations = await reports_repo.list_report_relations(session, report.id)
    return report, approval, evidence, approvals, publications, relations
