"""Phase 5.2 automated AI research report triggers, PostgreSQL claim ledger, and cost controls.

Strict invariants:
- All automatically generated reports remain `status='draft'` (never auto-approved or published).
- Reuses `select_evidence_package()`, `generate_and_persist_report()`, and all numeric/temporal
  validation without weakening any guardrails.
- Uses the configured Gemini model (`GEMINI_MODEL`, default `gemini-3.8-flash`) with no fallback.
- Serializes claim acquisition, daily limits, and event cooldowns via PostgreSQL transaction
  advisory lock (`pg_advisory_xact_lock`) so concurrent workers cannot double-generate or
  exceed configured Gemini budgets.
"""

import asyncio
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal
import uuid
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.config import DatabaseSettings
from backend.ingestion.runner import sanitize_text
from backend.ingestion.timestamps import require_utc_datetime
from backend.ingestion.watchlist import WatchlistConfig
from backend.models.intelligence import AiReport, IntelligenceEvent
from backend.models.provenance import ReportTriggerClaim
from backend.models.registry import Asset, Pool
from backend.reporting.evidence_selector import select_evidence_package, select_v2_evidence_package
from backend.reporting.schemas import EvidencePackage, GeminiUsageMetadata, ReportScope
from backend.reporting.service import generate_and_persist_report
from backend.reporting.taxonomy import (
    ReportType,
    ReportVisibility,
    build_v2_trigger_key,
    compute_reporting_window,
)

# Stable 64-bit PostgreSQL transaction advisory lock key for atomic report-claim checks.
REPORT_CLAIM_LOCK_KEY: int = 0x534D4950_00050002

TriggerType = Literal[
    "scheduled_market",
    "scheduled_asset",
    "critical_event",
    "daily_brief",
    "market_update_6h",
    "weekly_review",
    "volume_anomalies",
    "liquidity_watch",
    "market_movers",
    "emerging_tokens",
    "price_movement",
    "onchain_activity",
    "token_research",
]


@dataclass(frozen=True, slots=True)
class ReportAutomationPolicy:
    """Configurable cost, volume, cooldown, and evidence-quality controls."""

    enabled: bool = True
    max_per_cycle: int = 2
    max_per_day: int = 6
    event_cooldown_hours: int = 4
    max_attempts: int = 2
    retry_backoff_minutes: int = 60
    min_evidence_items: int = 2

    @classmethod
    def from_settings(cls, settings: DatabaseSettings) -> "ReportAutomationPolicy":
        return cls(
            enabled=settings.auto_reports_enabled,
            max_per_cycle=settings.auto_reports_max_per_cycle,
            max_per_day=settings.auto_reports_max_per_day,
            event_cooldown_hours=settings.auto_reports_event_cooldown_hours,
            max_attempts=settings.auto_reports_max_attempts,
            retry_backoff_minutes=settings.auto_reports_retry_backoff_minutes,
            min_evidence_items=settings.auto_reports_min_evidence_items,
        )


@dataclass(frozen=True, slots=True)
class ReportTriggerCandidate:
    trigger_key: str
    trigger_type: TriggerType
    scope: ReportScope
    scope_identifier: str
    mint_address: str | None = None
    pool_address: str | None = None
    event_id: uuid.UUID | None = None
    report_type: ReportType = "legacy_v1"
    visibility: ReportVisibility = "internal"
    coverage_start_at: datetime | None = None
    coverage_end_at: datetime | None = None
    slug_subject: str | None = None


@dataclass(frozen=True, slots=True)
class ClaimDecision:
    outcome: Literal["claimed", "skipped", "deferred"]
    reason: str
    claim_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class AutomatedReportingSummary:
    triggers_discovered: int = 0
    reports_generated: int = 0
    attempts_made: int = 0
    generated_report_ids: tuple[uuid.UUID, ...] = ()
    skipped_by_reason: tuple[tuple[str, int], ...] = ()
    deferred_by_reason: tuple[tuple[str, int], ...] = ()
    failures: tuple[str, ...] = ()
    llm_usage: tuple[dict[str, Any], ...] = ()
    reports_published: int = 0
    reports_withheld: int = 0
    published_slugs: tuple[str, ...] = ()


def build_scheduled_triggers(
    *,
    now: datetime,
    watchlist: WatchlistConfig,
) -> list[ReportTriggerCandidate]:
    """Build deterministic daily UTC scheduled triggers: market + verified SOL asset."""
    now_utc = require_utc_datetime(now, field_name="now")
    date_str = now_utc.strftime("%Y-%m-%d")

    triggers: list[ReportTriggerCandidate] = [
        ReportTriggerCandidate(
            trigger_key=f"scheduled:market:{date_str}",
            trigger_type="scheduled_market",
            scope="market",
            scope_identifier="market",
        )
    ]

    sol_asset = next((a for a in watchlist.assets if a.symbol.upper() == "SOL"), None)
    if sol_asset is not None:
        triggers.append(
            ReportTriggerCandidate(
                trigger_key=f"scheduled:asset:SOL:{date_str}",
                trigger_type="scheduled_asset",
                scope="asset",
                scope_identifier=f"asset:{sol_asset.mint_address}",
                mint_address=sol_asset.mint_address,
            )
        )

    return triggers


async def build_critical_event_triggers(
    session: AsyncSession,
    *,
    created_event_ids: Sequence[uuid.UUID],
) -> list[ReportTriggerCandidate]:
    """Build triggers ONLY for newly created `critical` intelligence events from this cycle.

    Historical critical events already present in the database are never queried.
    Warning and info events are excluded.
    """
    if not created_event_ids:
        return []

    events = list(
        (
            await session.execute(
                select(IntelligenceEvent)
                .where(
                    IntelligenceEvent.id.in_(list(created_event_ids)),
                    IntelligenceEvent.severity == "critical",
                )
                .order_by(IntelligenceEvent.detected_at.asc(), IntelligenceEvent.id.asc())
            )
        )
        .scalars()
        .all()
    )
    if not events:
        return []

    asset_ids = {ev.asset_id for ev in events if ev.asset_id is not None}
    pool_ids = {ev.pool_id for ev in events if ev.pool_id is not None}

    assets_by_id: dict[uuid.UUID, Asset] = {}
    if asset_ids:
        rows = (await session.execute(select(Asset).where(Asset.id.in_(asset_ids)))).scalars().all()
        assets_by_id = {a.id: a for a in rows}

    pools_by_id: dict[uuid.UUID, Pool] = {}
    if pool_ids:
        rows = (await session.execute(select(Pool).where(Pool.id.in_(pool_ids)))).scalars().all()
        pools_by_id = {p.id: p for p in rows}

    triggers: list[ReportTriggerCandidate] = []
    for ev in events:
        if ev.pool_id is not None and ev.pool_id in pools_by_id:
            pool = pools_by_id[ev.pool_id]
            triggers.append(
                ReportTriggerCandidate(
                    trigger_key=f"event:{ev.id}",
                    trigger_type="critical_event",
                    scope="pool",
                    scope_identifier=f"pool:{pool.pool_address}",
                    pool_address=pool.pool_address,
                    event_id=ev.id,
                )
            )
        elif ev.asset_id is not None and ev.asset_id in assets_by_id:
            asset = assets_by_id[ev.asset_id]
            triggers.append(
                ReportTriggerCandidate(
                    trigger_key=f"event:{ev.id}",
                    trigger_type="critical_event",
                    scope="asset",
                    scope_identifier=f"asset:{asset.mint_address}",
                    mint_address=asset.mint_address,
                    event_id=ev.id,
                )
            )
        else:
            triggers.append(
                ReportTriggerCandidate(
                    trigger_key=f"event:{ev.id}",
                    trigger_type="critical_event",
                    scope="market",
                    scope_identifier="market",
                    event_id=ev.id,
                )
            )

    return triggers


async def _check_claim_eligibility_locked(
    session: AsyncSession,
    candidate: ReportTriggerCandidate,
    *,
    policy: ReportAutomationPolicy,
    now_utc: datetime,
) -> tuple[ClaimDecision | None, ReportTriggerClaim | None]:
    """Check idempotency, retry backoff, daily attempt limit, and event cooldown under lock."""
    existing_claim = (
        await session.execute(
            select(ReportTriggerClaim).where(
                ReportTriggerClaim.trigger_key == candidate.trigger_key
            )
        )
    ).scalar_one_or_none()

    if existing_claim is not None:
        if existing_claim.status == "completed":
            return ClaimDecision("skipped", "already_generated"), existing_claim
        if existing_claim.status == "claimed":
            return ClaimDecision("skipped", "already_claimed"), existing_claim
        if existing_claim.status == "failed":
            if existing_claim.attempts >= existing_claim.max_attempts:
                return ClaimDecision("skipped", "max_retries_exhausted"), existing_claim
            if (
                existing_claim.next_retry_after is not None
                and now_utc < existing_claim.next_retry_after
            ):
                return ClaimDecision("deferred", "retry_backoff_active"), existing_claim

    # Belt-and-suspenders check against ai_reports.trigger_key directly
    existing_report_id = (
        await session.execute(
            select(AiReport.id).where(AiReport.trigger_key == candidate.trigger_key).limit(1)
        )
    ).scalar_one_or_none()
    if existing_report_id is not None:
        return ClaimDecision("skipped", "already_generated"), existing_claim

    # Daily UTC attempt cap (actual Gemini attempts recorded today)
    utc_day_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    daily_attempts = int(
        (
            await session.execute(
                select(func.coalesce(func.sum(ReportTriggerClaim.attempts), 0)).where(
                    ReportTriggerClaim.last_attempt_at >= utc_day_start
                )
            )
        ).scalar_one()
    )
    if daily_attempts >= policy.max_per_day:
        return ClaimDecision("deferred", "daily_limit_reached"), existing_claim

    # Event cooldown (applies ONLY to event-driven triggers; never blocks scheduled reports)
    if candidate.trigger_type in ("critical_event", "price_movement") and policy.event_cooldown_hours > 0:
        cooldown_cutoff = now_utc - timedelta(hours=policy.event_cooldown_hours)
        recent_event_claim = (
            await session.execute(
                select(ReportTriggerClaim.id)
                .where(
                    ReportTriggerClaim.trigger_type == candidate.trigger_type,
                    ReportTriggerClaim.scope_identifier == candidate.scope_identifier,
                    ReportTriggerClaim.status.in_(("claimed", "completed")),
                    ReportTriggerClaim.last_attempt_at >= cooldown_cutoff,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if recent_event_claim is not None:
            return ClaimDecision("deferred", "event_cooldown_active"), existing_claim

    return None, existing_claim


async def claim_report_trigger(
    session: AsyncSession,
    candidate: ReportTriggerCandidate,
    *,
    pipeline_run_id: uuid.UUID | None,
    policy: ReportAutomationPolicy,
    now_utc: datetime,
) -> ClaimDecision:
    """Atomically claim a report trigger under a PostgreSQL transaction advisory lock.

    Prevents concurrent workers from claiming the same trigger, bypassing the daily
    attempt limit, or violating the event cooldown window.
    """
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": REPORT_CLAIM_LOCK_KEY},
    )

    blocked, existing_claim = await _check_claim_eligibility_locked(
        session,
        candidate,
        policy=policy,
        now_utc=now_utc,
    )
    if blocked is not None:
        return blocked

    if existing_claim is not None:
        existing_claim.status = "claimed"
        existing_claim.attempts += 1
        existing_claim.pipeline_run_id = pipeline_run_id
        existing_claim.claimed_at = now_utc
        existing_claim.last_attempt_at = now_utc
        existing_claim.next_retry_after = None
        existing_claim.error_message = None
        await session.flush()
        return ClaimDecision("claimed", "reclaimed_retry", claim_id=existing_claim.id)

    claim = ReportTriggerClaim(
        trigger_key=candidate.trigger_key,
        trigger_type=candidate.trigger_type,
        scope_type=candidate.scope,
        scope_identifier=candidate.scope_identifier,
        pipeline_run_id=pipeline_run_id,
        status="claimed",
        attempts=1,
        max_attempts=policy.max_attempts,
        claimed_at=now_utc,
        last_attempt_at=now_utc,
    )
    session.add(claim)
    await session.flush()
    return ClaimDecision("claimed", "claimed", claim_id=claim.id)


async def finalize_report_claim(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    claim_id: uuid.UUID,
    status: Literal["completed", "failed"],
    now_utc: datetime,
    report_id: uuid.UUID | None = None,
    error_message: str | None = None,
    next_retry_after: datetime | None = None,
) -> None:
    async with session_factory() as session:
        await session.execute(
            update(ReportTriggerClaim)
            .where(ReportTriggerClaim.id == claim_id)
            .values(
                status=status,
                report_id=report_id,
                completed_at=now_utc if status == "completed" else None,
                next_retry_after=next_retry_after if status == "failed" else None,
                error_message=sanitize_text(error_message) if error_message else None,
            )
        )
        await session.commit()


def evaluate_evidence_for_automation(
    package: EvidencePackage,
    *,
    min_evidence_items: int,
) -> tuple[bool, str]:
    """Enforce evidence count and freshness gates prior to calling Gemini."""
    if len(package.items) < min_evidence_items:
        return False, "insufficient_evidence"
    if package.report_freshness == "historical_stale":
        return False, "historical_stale_evidence"
    return True, "eligible"


async def run_automated_report_stage(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    watchlist: WatchlistConfig,
    gemini_client: Any,
    created_event_ids: Sequence[uuid.UUID] = (),
    pipeline_run_id: uuid.UUID | None = None,
    policy: ReportAutomationPolicy | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> AutomatedReportingSummary:
    """Discover, filter, claim, and generate automated AI research report drafts.

    All generated reports are persisted strictly as `status='draft'`.
    """
    cfg = policy or ReportAutomationPolicy()
    if not cfg.enabled:
        return AutomatedReportingSummary(
            skipped_by_reason=(("automation_disabled", 1),),
        )

    clock = now_fn or (lambda: datetime.now(timezone.utc))
    now_utc = require_utc_datetime(clock(), field_name="now")

    async with session_factory() as session:
        event_triggers = await build_critical_event_triggers(
            session, created_event_ids=created_event_ids
        )
    scheduled_triggers = build_scheduled_triggers(now=now_utc, watchlist=watchlist)
    candidates = [*event_triggers, *scheduled_triggers]

    skipped_counts: Counter[str] = Counter()
    deferred_counts: Counter[str] = Counter()
    generated_ids: list[uuid.UUID] = []
    failures: list[str] = []
    llm_usage_records: list[dict[str, Any]] = []
    attempts_made = 0

    for candidate in candidates:
        # 1. Pre-check if trigger is already completed/claimed/exhausted/backed-off/capped
        #    so we don't waste DB evidence queries on already-handled triggers.
        async with session_factory() as session:
            blocked, _ = await _check_claim_eligibility_locked(
                session, candidate, policy=cfg, now_utc=now_utc
            )
        if blocked is not None:
            if blocked.outcome == "skipped":
                skipped_counts[blocked.reason] += 1
            else:
                deferred_counts[blocked.reason] += 1
            continue

        # 2. Enforce per-cycle Gemini attempt cap.
        if attempts_made >= cfg.max_per_cycle:
            deferred_counts["per_cycle_limit_reached"] += 1
            continue

        # 3. Deterministic evidence selection & freshness pre-check (0 Gemini cost).
        try:
            async with session_factory() as session:
                package = await select_evidence_package(
                    session,
                    scope=candidate.scope,
                    mint_address=candidate.mint_address,
                    pool_address=candidate.pool_address,
                    as_of=now_utc,
                )
        except LookupError:
            skipped_counts["unresolved_scope"] += 1
            continue

        ev_ok, ev_reason = evaluate_evidence_for_automation(
            package, min_evidence_items=cfg.min_evidence_items
        )
        if not ev_ok:
            skipped_counts[ev_reason] += 1
            continue

        # 4. Atomic concurrency-safe claim (re-checks daily cap, cooldown, and uniqueness under lock).
        async with session_factory() as session:
            decision = await claim_report_trigger(
                session,
                candidate,
                pipeline_run_id=pipeline_run_id,
                policy=cfg,
                now_utc=now_utc,
            )
            await session.commit()

        if decision.outcome == "skipped":
            skipped_counts[decision.reason] += 1
            continue
        if decision.outcome == "deferred":
            deferred_counts[decision.reason] += 1
            continue
        assert decision.claim_id is not None

        # 5. Execute Gemini generation and validation (counts as an actual attempt).
        attempts_made += 1
        try:
            result = await generate_and_persist_report(
                session_factory,
                scope=candidate.scope,
                gemini_client=gemini_client,
                mint_address=candidate.mint_address,
                pool_address=candidate.pool_address,
                as_of=now_utc,
                trigger_key=candidate.trigger_key,
                preselected_package=package,
            )
        except (KeyboardInterrupt, asyncio.CancelledError):
            await finalize_report_claim(
                session_factory,
                claim_id=decision.claim_id,
                status="failed",
                now_utc=clock(),
                error_message="Interrupted during automated report generation.",
                next_retry_after=clock(),
            )
            raise
        except Exception as exc:
            failed_usage = getattr(gemini_client, "last_usage_metadata", None)
            if isinstance(failed_usage, GeminiUsageMetadata):
                llm_usage_records.append(
                    {
                        "trigger_key": candidate.trigger_key,
                        "report_id": None,
                        "outcome": "failed",
                        **failed_usage.to_dict(),
                    }
                )
            err_msg = sanitize_text(f"{candidate.trigger_key}: {type(exc).__name__}: {exc}")
            failures.append(err_msg)
            finish_now = clock()
            await finalize_report_claim(
                session_factory,
                claim_id=decision.claim_id,
                status="failed",
                now_utc=finish_now,
                error_message=err_msg,
                next_retry_after=finish_now + timedelta(minutes=cfg.retry_backoff_minutes),
            )
            continue

        if result.usage_metadata is not None:
            llm_usage_records.append(
                {
                    "trigger_key": candidate.trigger_key,
                    "report_id": str(result.report_id),
                    "outcome": "completed",
                    **result.usage_metadata.to_dict(),
                }
            )
        await finalize_report_claim(
            session_factory,
            claim_id=decision.claim_id,
            status="completed",
            now_utc=clock(),
            report_id=result.report_id,
        )
        generated_ids.append(result.report_id)

    return AutomatedReportingSummary(
        triggers_discovered=len(candidates),
        reports_generated=len(generated_ids),
        attempts_made=attempts_made,
        generated_report_ids=tuple(generated_ids),
        skipped_by_reason=tuple(sorted(skipped_counts.items())),
        deferred_by_reason=tuple(sorted(deferred_counts.items())),
        failures=tuple(failures),
        llm_usage=tuple(llm_usage_records),
    )


@dataclass(frozen=True, slots=True)
class V2HierarchicalReportingPolicy:
    """Configurable V2.3 public editorial scheduling, budget, and event-trigger policy."""

    enabled: bool = True
    max_per_cycle: int = 3
    max_per_day: int = 16
    event_cooldown_hours: int = 4
    max_attempts: int = 2
    retry_backoff_minutes: int = 60
    min_evidence_items: int = 2
    daily_brief_cutoff_hour_utc: int = 0
    weekly_review_weekday: int = 0
    weekly_review_hour_utc: int = 8
    price_movement_min_significance_score: Decimal = Decimal("70")

    def to_automation_policy(self) -> ReportAutomationPolicy:
        return ReportAutomationPolicy(
            enabled=self.enabled,
            max_per_cycle=self.max_per_cycle,
            max_per_day=self.max_per_day,
            event_cooldown_hours=self.event_cooldown_hours,
            max_attempts=self.max_attempts,
            retry_backoff_minutes=self.retry_backoff_minutes,
            min_evidence_items=self.min_evidence_items,
        )

    @classmethod
    def from_settings(cls, settings: DatabaseSettings) -> "V2HierarchicalReportingPolicy":
        return cls(
            enabled=settings.v2_public_reports_enabled,
            max_per_cycle=settings.v2_public_reports_max_per_cycle,
            max_per_day=settings.v2_public_reports_max_per_day,
            event_cooldown_hours=settings.auto_reports_event_cooldown_hours,
            max_attempts=settings.auto_reports_max_attempts,
            retry_backoff_minutes=settings.auto_reports_retry_backoff_minutes,
            min_evidence_items=settings.auto_reports_min_evidence_items,
            daily_brief_cutoff_hour_utc=settings.v2_daily_brief_cutoff_hour_utc,
            weekly_review_weekday=settings.v2_weekly_review_weekday,
            weekly_review_hour_utc=settings.v2_weekly_review_hour_utc,
            price_movement_min_significance_score=settings.v2_price_movement_min_significance_score,
        )


def build_v2_scheduled_triggers(
    *,
    now: datetime,
    daily_cutoff_hour_utc: int = 0,
    weekly_review_weekday: int = 0,
    weekly_review_hour_utc: int = 8,
    report_types: Sequence[ReportType] | None = None,
    include_onchain_activity: bool = False,
) -> list[ReportTriggerCandidate]:
    """Build deterministic V2 periodic triggers ordered secondary-before-primary.

    Secondary reports run before primary synthesis reports (Daily Brief, Market Update 6h,
    Weekly Review) so primary reports can synthesise newly published mini reports in the same slot.
    """
    now_utc = require_utc_datetime(now, field_name="now")
    if report_types is not None:
        ordered_types: tuple[ReportType, ...] = tuple(report_types)
    else:
        secondary: list[ReportType] = [
            "volume_anomalies",
            "liquidity_watch",
            "market_movers",
            "emerging_tokens",
        ]
        if include_onchain_activity:
            secondary.append("onchain_activity")
        ordered_types = (
            *secondary,
            # Primary synthesis reports after secondary
            "market_update_6h",
            "daily_brief",
            "weekly_review",
        )

    candidates: list[ReportTriggerCandidate] = []
    for rtype in ordered_types:
        win_start, win_end = compute_reporting_window(
            rtype,
            now=now_utc,
            daily_cutoff_hour_utc=daily_cutoff_hour_utc,
            weekly_review_weekday=weekly_review_weekday,
            weekly_review_hour_utc=weekly_review_hour_utc,
        )
        tkey = build_v2_trigger_key(rtype, coverage_end_at=win_end)
        candidates.append(
            ReportTriggerCandidate(
                trigger_key=tkey,
                trigger_type=rtype,  # type: ignore[arg-type]
                scope="ecosystem",
                scope_identifier=f"ecosystem:{rtype}",
                report_type=rtype,
                visibility="public",
                coverage_start_at=win_start,
                coverage_end_at=win_end,
            )
        )
    return candidates


_PRICE_MOVEMENT_EVENT_TYPES: tuple[str, ...] = (
    "aggregated_price_movement",
    "price_dislocation",
    "cross_pool_price_divergence",
    "token_aggregate_move",
)


async def build_v2_event_triggers(
    session: AsyncSession,
    *,
    created_event_ids: Sequence[uuid.UUID],
    min_significance_score: Decimal = Decimal("70"),
) -> list[ReportTriggerCandidate]:
    """Build V2 `price_movement` triggers for newly created high-significance price events."""
    if not created_event_ids:
        return []

    events = list(
        (
            await session.execute(
                select(IntelligenceEvent)
                .where(
                    IntelligenceEvent.id.in_(list(created_event_ids)),
                    IntelligenceEvent.event_type.in_(list(_PRICE_MOVEMENT_EVENT_TYPES)),
                    or_(
                        IntelligenceEvent.significance_tier == "report_worthy",
                        IntelligenceEvent.severity == "critical",
                        IntelligenceEvent.significance_score >= min_significance_score,
                    ),
                )
                .order_by(
                    IntelligenceEvent.significance_score.desc().nulls_last(),
                    IntelligenceEvent.detected_at.asc(),
                    IntelligenceEvent.id.asc(),
                )
            )
        )
        .scalars()
        .all()
    )
    if not events:
        return []

    asset_ids = {ev.asset_id for ev in events if ev.asset_id is not None}
    pool_ids = {ev.pool_id for ev in events if ev.pool_id is not None}

    assets_by_id: dict[uuid.UUID, Asset] = {}
    if asset_ids:
        rows = (await session.execute(select(Asset).where(Asset.id.in_(asset_ids)))).scalars().all()
        assets_by_id = {a.id: a for a in rows}

    pools_by_id: dict[uuid.UUID, Pool] = {}
    if pool_ids:
        rows = (await session.execute(select(Pool).where(Pool.id.in_(pool_ids)))).scalars().all()
        pools_by_id = {p.id: p for p in rows}

    triggers: list[ReportTriggerCandidate] = []
    for ev in events:
        win_start, win_end = compute_reporting_window("price_movement", now=ev.detected_at, event_time=ev.detected_at)
        tkey = build_v2_trigger_key("price_movement", coverage_end_at=win_end, event_id=ev.id)
        if ev.asset_id is not None and ev.asset_id in assets_by_id:
            asset = assets_by_id[ev.asset_id]
            triggers.append(
                ReportTriggerCandidate(
                    trigger_key=tkey,
                    trigger_type="price_movement",
                    scope="asset",
                    scope_identifier=f"asset:{asset.mint_address}",
                    mint_address=asset.mint_address,
                    event_id=ev.id,
                    report_type="price_movement",
                    visibility="public",
                    coverage_start_at=win_start,
                    coverage_end_at=win_end,
                    slug_subject=asset.symbol or asset.mint_address[:8],
                )
            )
        elif ev.pool_id is not None and ev.pool_id in pools_by_id:
            pool = pools_by_id[ev.pool_id]
            triggers.append(
                ReportTriggerCandidate(
                    trigger_key=tkey,
                    trigger_type="price_movement",
                    scope="pool",
                    scope_identifier=f"pool:{pool.pool_address}",
                    pool_address=pool.pool_address,
                    event_id=ev.id,
                    report_type="price_movement",
                    visibility="public",
                    coverage_start_at=win_start,
                    coverage_end_at=win_end,
                    slug_subject=pool.name or pool.pool_address[:8],
                )
            )
    return triggers


async def run_v2_hierarchical_report_stage(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    gemini_client: Any,
    created_event_ids: Sequence[uuid.UUID] = (),
    pipeline_run_id: uuid.UUID | None = None,
    policy: V2HierarchicalReportingPolicy | None = None,
    report_types: Sequence[ReportType] | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> AutomatedReportingSummary:
    """Execute V2.3 hierarchical public editorial reporting (secondary -> primary synthesis).

    Strict guarantees:
    - Validated public reports auto-publish (`visibility='public'`, `publication_status='published'`,
      `validation_status='passed'`, permanent `slug`, `published_at`) without entering `/review`.
    - Failed validation withholds the report (`publication_status='withheld'`,
      `validation_status='failed'`) and never exposes it publicly.
    - Zero references to Telegram publishing or human `report_approvals`.
    - Per-report failures are isolated and never block independent reports in the same cycle.
    """
    cfg = policy or V2HierarchicalReportingPolicy()
    if not cfg.enabled:
        return AutomatedReportingSummary(
            skipped_by_reason=(("automation_disabled", 1),),
        )

    claim_policy = cfg.to_automation_policy()
    clock = now_fn or (lambda: datetime.now(timezone.utc))
    now_utc = require_utc_datetime(clock(), field_name="now")

    async with session_factory() as session:
        event_triggers = await build_v2_event_triggers(
            session,
            created_event_ids=created_event_ids,
            min_significance_score=cfg.price_movement_min_significance_score,
        )
        has_fresh_onchain = False
        if report_types is None:
            from backend.models.metrics import OnchainActivitySnapshot

            fresh_cutoff = now_utc - timedelta(minutes=60)
            fresh_onchain_id = (
                await session.execute(
                    select(OnchainActivitySnapshot.id)
                    .where(
                        OnchainActivitySnapshot.computed_at >= fresh_cutoff,
                        OnchainActivitySnapshot.is_stale.is_(False),
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            has_fresh_onchain = fresh_onchain_id is not None
    scheduled_triggers = build_v2_scheduled_triggers(
        now=now_utc,
        daily_cutoff_hour_utc=cfg.daily_brief_cutoff_hour_utc,
        weekly_review_weekday=cfg.weekly_review_weekday,
        weekly_review_hour_utc=cfg.weekly_review_hour_utc,
        report_types=report_types,
        include_onchain_activity=has_fresh_onchain,
    )
    candidates = [*event_triggers, *scheduled_triggers]

    skipped_counts: Counter[str] = Counter()
    deferred_counts: Counter[str] = Counter()
    generated_ids: list[uuid.UUID] = []
    published_slugs: list[str] = []
    reports_published = 0
    reports_withheld = 0
    failures: list[str] = []
    llm_usage_records: list[dict[str, Any]] = []
    attempts_made = 0

    for candidate in candidates:
        async with session_factory() as session:
            blocked, _ = await _check_claim_eligibility_locked(
                session, candidate, policy=claim_policy, now_utc=now_utc
            )
        if blocked is not None:
            if blocked.outcome == "skipped":
                skipped_counts[blocked.reason] += 1
            else:
                deferred_counts[blocked.reason] += 1
            continue

        if attempts_made >= cfg.max_per_cycle:
            deferred_counts["per_cycle_limit_reached"] += 1
            continue

        try:
            async with session_factory() as session:
                package = await select_v2_evidence_package(
                    session,
                    report_type=candidate.report_type,
                    scope=candidate.scope,
                    mint_address=candidate.mint_address,
                    pool_address=candidate.pool_address,
                    event_id=candidate.event_id,
                    coverage_start_at=candidate.coverage_start_at,
                    coverage_end_at=candidate.coverage_end_at,
                    as_of=now_utc,
                )
        except LookupError:
            skipped_counts["unresolved_scope"] += 1
            continue

        ev_ok, ev_reason = evaluate_evidence_for_automation(
            package, min_evidence_items=cfg.min_evidence_items
        )
        if not ev_ok:
            skipped_counts[ev_reason] += 1
            continue

        async with session_factory() as session:
            decision = await claim_report_trigger(
                session,
                candidate,
                pipeline_run_id=pipeline_run_id,
                policy=claim_policy,
                now_utc=now_utc,
            )
            await session.commit()

        if decision.outcome == "skipped":
            skipped_counts[decision.reason] += 1
            continue
        if decision.outcome == "deferred":
            deferred_counts[decision.reason] += 1
            continue
        assert decision.claim_id is not None

        attempts_made += 1
        try:
            result = await generate_and_persist_report(
                session_factory,
                scope=candidate.scope,
                gemini_client=gemini_client,
                mint_address=candidate.mint_address,
                pool_address=candidate.pool_address,
                as_of=now_utc,
                trigger_key=candidate.trigger_key,
                preselected_package=package,
                report_type=candidate.report_type,
                visibility="public",
                coverage_start_at=candidate.coverage_start_at,
                coverage_end_at=candidate.coverage_end_at,
                event_id=candidate.event_id,
                persist_withheld_on_validation_failure=True,
                slug_subject=candidate.slug_subject,
            )
        except (KeyboardInterrupt, asyncio.CancelledError):
            await finalize_report_claim(
                session_factory,
                claim_id=decision.claim_id,
                status="failed",
                now_utc=clock(),
                error_message="Interrupted during V2 public report generation.",
                next_retry_after=clock(),
            )
            raise
        except Exception as exc:
            failed_usage = getattr(gemini_client, "last_usage_metadata", None)
            if isinstance(failed_usage, GeminiUsageMetadata):
                llm_usage_records.append(
                    {
                        "trigger_key": candidate.trigger_key,
                        "report_type": candidate.report_type,
                        "report_id": None,
                        "outcome": "failed",
                        **failed_usage.to_dict(),
                    }
                )
            err_msg = sanitize_text(f"{candidate.trigger_key}: {type(exc).__name__}: {exc}")
            failures.append(err_msg)
            finish_now = clock()
            await finalize_report_claim(
                session_factory,
                claim_id=decision.claim_id,
                status="failed",
                now_utc=finish_now,
                error_message=err_msg,
                next_retry_after=finish_now + timedelta(minutes=cfg.retry_backoff_minutes),
            )
            continue

        if result.usage_metadata is not None:
            llm_usage_records.append(
                {
                    "trigger_key": candidate.trigger_key,
                    "report_type": candidate.report_type,
                    "report_id": str(result.report_id),
                    "slug": result.slug,
                    "outcome": result.publication_status,
                    **result.usage_metadata.to_dict(),
                }
            )

        if result.publication_status == "withheld":
            reports_withheld += 1
            err_msg = sanitize_text(
                f"{candidate.trigger_key}: validation_failed: {'; '.join(result.validation_errors)}"
            )
            failures.append(err_msg)
            finish_now = clock()
            await finalize_report_claim(
                session_factory,
                claim_id=decision.claim_id,
                status="failed",
                now_utc=finish_now,
                report_id=result.report_id,
                error_message=err_msg,
                next_retry_after=finish_now + timedelta(minutes=cfg.retry_backoff_minutes),
            )
            continue

        reports_published += 1
        if result.slug:
            published_slugs.append(result.slug)
        await finalize_report_claim(
            session_factory,
            claim_id=decision.claim_id,
            status="completed",
            now_utc=clock(),
            report_id=result.report_id,
        )
        generated_ids.append(result.report_id)

    return AutomatedReportingSummary(
        triggers_discovered=len(candidates),
        reports_generated=len(generated_ids),
        attempts_made=attempts_made,
        generated_report_ids=tuple(generated_ids),
        skipped_by_reason=tuple(sorted(skipped_counts.items())),
        deferred_by_reason=tuple(sorted(deferred_counts.items())),
        failures=tuple(failures),
        llm_usage=tuple(llm_usage_records),
        reports_published=reports_published,
        reports_withheld=reports_withheld,
        published_slugs=tuple(published_slugs),
    )
