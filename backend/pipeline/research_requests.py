"""Asynchronous subscriber private research request processor for the SMIP pipeline (V2.6-C3).

Runs inside the existing PostgreSQL-locked `run_pipeline_once()` cycle with zero extra
queues, workers, or schedulers:
1. Fails pending requests for deactivated users permanently without invoking Gemini.
2. Recovers expired `claimed` leases with deterministic backoff or marks them failed
   once `attempts >= max_attempts`.
3. Claims up to `max_requests_per_cycle` eligible pending requests atomically via
   `FOR UPDATE OF r SKIP LOCKED`.
4. Checks `ai_reports.trigger_key` BEFORE invoking Gemini so recovery never produces
   duplicate Gemini calls or duplicate reports.
5. Reuses `generate_and_persist_report()` with `visibility='private'`, `owner_user_id`,
   exact Decimal evidence provenance, and full numeric/temporal validation.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.ingestion.runner import sanitize_text
from backend.ingestion.timestamps import require_utc_datetime
from backend.models.intelligence import AiReport
from backend.models.registry import Asset, Pool
from backend.models.workspace import UserResearchRequest
from backend.pipeline.reporting import (
    ReportAutomationPolicy,
    ReportTriggerCandidate,
    claim_report_trigger,
    finalize_report_claim,
)
from backend.reporting.schemas import ReportGenerationError, ReportValidationError
from backend.reporting.service import generate_and_persist_report

DEFAULT_MAX_SUBSCRIBER_REQUESTS_PER_CYCLE = 2
DEFAULT_SUBSCRIBER_LEASE_MINUTES = 15
DEFAULT_RETRY_BACKOFF_BASE_MINUTES = 15
DEFAULT_GLOBAL_GEMINI_MAX_PER_CYCLE = 2
DEFAULT_GLOBAL_GEMINI_MAX_PER_DAY = 6


@dataclass(frozen=True, slots=True)
class SubscriberResearchStageSummary:
    deactivated_failed: int = 0
    stale_requeued: int = 0
    stale_exhausted: int = 0
    claimed: int = 0
    completed: int = 0
    deduped_existing_report: int = 0
    deferred_budget: int = 0
    retried_transient: int = 0
    failed_permanent: int = 0
    failed_transient_exhausted: int = 0
    gemini_calls: int = 0
    llm_usage: tuple[dict[str, Any], ...] = ()
    skipped_reason: str | None = None
    errors: tuple[str, ...] = ()


async def fail_deactivated_pending_requests(
    session: AsyncSession,
    *,
    now: datetime,
) -> int:
    """Transition pending requests owned by deactivated users directly to terminal failed."""
    now_utc = require_utc_datetime(now, field_name="now")
    res = await session.execute(
        text(
            """
            UPDATE user_research_requests r
            SET status = 'failed',
                failure_kind = 'permanent',
                error_message = 'account_deactivated',
                lease_expires_at = NULL,
                completed_at = :now_utc
            FROM users u
            WHERE r.user_id = u.id
              AND r.status = 'pending'
              AND u.is_active IS FALSE
            """
        ),
        {"now_utc": now_utc},
    )
    return int(res.rowcount or 0)


async def recover_stale_research_leases(
    session: AsyncSession,
    *,
    now: datetime,
    backoff_base_minutes: int = DEFAULT_RETRY_BACKOFF_BASE_MINUTES,
) -> tuple[int, int]:
    """Recover expired `claimed` leases: requeue with backoff or exhaust if attempts >= max_attempts.

    Returns `(requeued_count, exhausted_count)`.
    """
    now_utc = require_utc_datetime(now, field_name="now")

    requeue_res = await session.execute(
        text(
            """
            UPDATE user_research_requests
            SET status = 'pending',
                claimed_at = NULL,
                lease_expires_at = NULL,
                next_retry_after = :now_utc + make_interval(mins => :base_mins * GREATEST(attempts, 1))
            WHERE status = 'claimed'
              AND lease_expires_at IS NOT NULL
              AND lease_expires_at < :now_utc
              AND attempts < max_attempts
            """
        ),
        {"now_utc": now_utc, "base_mins": backoff_base_minutes},
    )
    requeued = int(requeue_res.rowcount or 0)

    exhaust_res = await session.execute(
        text(
            """
            UPDATE user_research_requests
            SET status = 'failed',
                failure_kind = 'transient',
                error_message = 'stale_lease_exhausted',
                lease_expires_at = NULL,
                completed_at = :now_utc
            WHERE status = 'claimed'
              AND lease_expires_at IS NOT NULL
              AND lease_expires_at < :now_utc
              AND attempts >= max_attempts
            """
        ),
        {"now_utc": now_utc},
    )
    exhausted = int(exhaust_res.rowcount or 0)
    return requeued, exhausted


async def claim_next_research_request(
    session: AsyncSession,
    *,
    now: datetime,
    pipeline_run_id: uuid.UUID | None = None,
    lease_minutes: int = DEFAULT_SUBSCRIBER_LEASE_MINUTES,
) -> UserResearchRequest | None:
    """Atomically claim the oldest eligible pending research request via FOR UPDATE SKIP LOCKED."""
    now_utc = require_utc_datetime(now, field_name="now")
    lease_until = now_utc + timedelta(minutes=lease_minutes)

    row = (
        await session.execute(
            text(
                """
                UPDATE user_research_requests
                SET status = 'claimed',
                    attempts = attempts + 1,
                    claimed_at = :now_utc,
                    lease_expires_at = :lease_until,
                    pipeline_run_id = :run_id
                WHERE id = (
                    SELECT r.id
                    FROM user_research_requests r
                    JOIN users u ON u.id = r.user_id
                    WHERE r.status = 'pending'
                      AND u.is_active IS TRUE
                      AND r.attempts < r.max_attempts
                      AND (r.next_retry_after IS NULL OR r.next_retry_after <= :now_utc)
                    ORDER BY r.created_at ASC, r.id ASC
                    FOR UPDATE OF r SKIP LOCKED
                    LIMIT 1
                )
                RETURNING id
                """
            ),
            {
                "now_utc": now_utc,
                "lease_until": lease_until,
                "run_id": pipeline_run_id,
            },
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    return await session.get(UserResearchRequest, row)


async def _find_existing_report_by_trigger_key(
    session: AsyncSession,
    *,
    trigger_key: str,
    owner_user_id: uuid.UUID,
) -> uuid.UUID | None:
    return (
        await session.execute(
            select(AiReport.id)
            .where(
                AiReport.trigger_key == trigger_key,
                AiReport.owner_user_id == owner_user_id,
            )
            .limit(1)
        )
    ).scalar_one_or_none()


async def _mark_request_completed(
    session: AsyncSession,
    *,
    request_id: uuid.UUID,
    report_id: uuid.UUID,
    completed_at: datetime,
) -> None:
    req = await session.get(UserResearchRequest, request_id)
    assert req is not None
    req.status = "completed"
    req.resulting_report_id = report_id
    req.lease_expires_at = None
    req.failure_kind = None
    req.error_message = None
    req.completed_at = completed_at


async def _release_request_for_budget_deferral(
    session: AsyncSession,
    *,
    request_id: uuid.UUID,
) -> None:
    """Release a claimed request back to pending without burning a retry attempt when global budget is full."""
    req = await session.get(UserResearchRequest, request_id)
    assert req is not None
    req.status = "pending"
    req.attempts = max(0, req.attempts - 1)
    req.claimed_at = None
    req.lease_expires_at = None
    req.next_retry_after = None


async def _mark_request_failed_or_retry(
    session: AsyncSession,
    *,
    request_id: uuid.UUID,
    failure_kind: str,
    error_message: str,
    now_utc: datetime,
    backoff_base_minutes: int = DEFAULT_RETRY_BACKOFF_BASE_MINUTES,
) -> str:
    """Return 'retried', 'failed_permanent', or 'failed_transient_exhausted'."""
    req = await session.get(UserResearchRequest, request_id)
    assert req is not None
    safe_msg = sanitize_text(error_message, max_length=500)

    if failure_kind == "transient" and req.attempts < req.max_attempts:
        req.status = "pending"
        req.claimed_at = None
        req.lease_expires_at = None
        req.failure_kind = "transient"
        req.error_message = safe_msg
        req.next_retry_after = now_utc + timedelta(
            minutes=backoff_base_minutes * max(req.attempts, 1)
        )
        return "retried"

    req.status = "failed"
    req.failure_kind = failure_kind
    req.error_message = safe_msg
    req.lease_expires_at = None
    req.completed_at = now_utc
    return "failed_permanent" if failure_kind == "permanent" else "failed_transient_exhausted"


async def run_subscriber_research_stage(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    gemini_client: Any | None,
    pipeline_run_id: uuid.UUID | None = None,
    max_requests_per_cycle: int = DEFAULT_MAX_SUBSCRIBER_REQUESTS_PER_CYCLE,
    remaining_cycle_gemini_budget: int | None = None,
    global_daily_gemini_limit: int = DEFAULT_GLOBAL_GEMINI_MAX_PER_DAY,
    lease_minutes: int = DEFAULT_SUBSCRIBER_LEASE_MINUTES,
    backoff_base_minutes: int = DEFAULT_RETRY_BACKOFF_BASE_MINUTES,
    now_fn: Callable[[], datetime] | None = None,
) -> SubscriberResearchStageSummary:
    """Process bounded pending subscriber research requests under the shared global Gemini budget."""
    clock = now_fn or (lambda: datetime.now(timezone.utc))
    now_utc = require_utc_datetime(clock(), field_name="now")

    errors: list[str] = []
    deactivated_failed = 0
    stale_requeued = 0
    stale_exhausted = 0

    # 1. Always run deactivated-account fail-fast and stale-lease recovery even if Gemini is unconfigured.
    try:
        async with session_factory() as session:
            deactivated_failed = await fail_deactivated_pending_requests(session, now=now_utc)
            stale_requeued, stale_exhausted = await recover_stale_research_leases(
                session, now=now_utc, backoff_base_minutes=backoff_base_minutes
            )
            await session.commit()
    except Exception as exc:
        return SubscriberResearchStageSummary(
            errors=(sanitize_text(f"subscriber_research_recovery: {type(exc).__name__}: {exc}"),)
        )

    if gemini_client is None:
        return SubscriberResearchStageSummary(
            deactivated_failed=deactivated_failed,
            stale_requeued=stale_requeued,
            stale_exhausted=stale_exhausted,
            skipped_reason="gemini_unconfigured",
        )

    cycle_gemini_cap = (
        max(0, min(max_requests_per_cycle, remaining_cycle_gemini_budget))
        if remaining_cycle_gemini_budget is not None
        else max(0, max_requests_per_cycle)
    )
    if cycle_gemini_cap == 0:
        return SubscriberResearchStageSummary(
            deactivated_failed=deactivated_failed,
            stale_requeued=stale_requeued,
            stale_exhausted=stale_exhausted,
            deferred_budget=1 if remaining_cycle_gemini_budget == 0 else 0,
            skipped_reason="per_cycle_budget_exhausted",
        )

    claimed = 0
    completed = 0
    deduped_existing = 0
    deferred_budget = 0
    retried_transient = 0
    failed_permanent = 0
    failed_transient_exhausted = 0
    gemini_calls = 0
    llm_usage_records: list[dict[str, Any]] = []
    skipped_reason: str | None = None

    # Allow extra loop iterations only for zero-cost trigger_key crash recoveries, while strictly
    # capping actual Gemini calls at `cycle_gemini_cap` and total claims at `max_requests_per_cycle`.
    max_claims = max(0, max_requests_per_cycle)
    while claimed < max_claims and gemini_calls < cycle_gemini_cap:
        step_now = require_utc_datetime(clock(), field_name="now")

        async with session_factory() as claim_session:
            req = await claim_next_research_request(
                claim_session,
                now=step_now,
                pipeline_run_id=pipeline_run_id,
                lease_minutes=lease_minutes,
            )
            await claim_session.commit()

        if req is None:
            break
        claimed += 1

        # 2. Pre-Gemini duplicate check via trigger_key (crash recovery guard; 0 Gemini calls).
        async with session_factory() as check_session:
            existing_report_id = await _find_existing_report_by_trigger_key(
                check_session,
                trigger_key=req.trigger_key,
                owner_user_id=req.user_id,
            )
            if existing_report_id is not None:
                await _mark_request_completed(
                    check_session,
                    request_id=req.id,
                    report_id=existing_report_id,
                    completed_at=require_utc_datetime(clock(), field_name="now"),
                )
                await check_session.commit()
                completed += 1
                deduped_existing += 1
                continue

            # Resolve target mint/pool address before claiming global Gemini budget.
            mint_address: str | None = None
            pool_address: str | None = None
            target_missing_reason: str | None = None

            if req.asset_id is not None:
                asset = await check_session.get(Asset, req.asset_id)
                if asset is None:
                    target_missing_reason = "target_asset_not_found"
                else:
                    mint_address = asset.mint_address
            if req.pool_id is not None:
                pool = await check_session.get(Pool, req.pool_id)
                if pool is None:
                    target_missing_reason = "target_pool_not_found"
                else:
                    pool_address = pool.pool_address

            if target_missing_reason is not None:
                outcome = await _mark_request_failed_or_retry(
                    check_session,
                    request_id=req.id,
                    failure_kind="permanent",
                    error_message=target_missing_reason,
                    now_utc=require_utc_datetime(clock(), field_name="now"),
                    backoff_base_minutes=backoff_base_minutes,
                )
                await check_session.commit()
                if outcome == "failed_permanent":
                    failed_permanent += 1
                continue

        # 3. Acquire shared global daily Gemini budget via report_trigger_claims under REPORT_CLAIM_LOCK_KEY.
        trigger_candidate = ReportTriggerCandidate(
            trigger_key=req.trigger_key,
            trigger_type=req.report_type,  # type: ignore[arg-type]
            scope=req.scope_type,  # type: ignore[arg-type]
            scope_identifier=f"subscriber:{req.user_id}:{req.asset_id or req.pool_id or 'ecosystem'}",
            mint_address=mint_address,
            pool_address=pool_address,
            report_type=req.report_type,  # type: ignore[arg-type]
            visibility="private",
        )
        shared_policy = ReportAutomationPolicy(
            enabled=True,
            max_per_cycle=cycle_gemini_cap,
            max_per_day=global_daily_gemini_limit,
            event_cooldown_hours=0,
            max_attempts=req.max_attempts,
            retry_backoff_minutes=backoff_base_minutes,
        )
        async with session_factory() as budget_session:
            budget_decision = await claim_report_trigger(
                budget_session,
                trigger_candidate,
                pipeline_run_id=pipeline_run_id,
                policy=shared_policy,
                now_utc=step_now,
            )
            if budget_decision.outcome != "claimed":
                await _release_request_for_budget_deferral(budget_session, request_id=req.id)
                await budget_session.commit()
                deferred_budget += 1
                skipped_reason = budget_decision.reason
                break
            await budget_session.commit()

        assert budget_decision.claim_id is not None

        # 4. Generate and validate private report using the shared SMIP reporting engine.
        try:
            gemini_calls += 1
            persisted = await generate_and_persist_report(
                session_factory,
                scope=req.scope_type,  # type: ignore[arg-type]
                gemini_client=gemini_client,
                mint_address=mint_address,
                pool_address=pool_address,
                as_of=step_now,
                trigger_key=req.trigger_key,
                report_type=req.report_type,  # type: ignore[arg-type]
                visibility="private",
                persist_withheld_on_validation_failure=True,
                owner_user_id=req.user_id,
                custom_instructions=req.custom_instructions,
            )
            done_now = require_utc_datetime(clock(), field_name="now")
            await finalize_report_claim(
                session_factory,
                claim_id=budget_decision.claim_id,
                status="completed",
                now_utc=done_now,
                report_id=persisted.report_id,
            )
            async with session_factory() as done_session:
                await _mark_request_completed(
                    done_session,
                    request_id=req.id,
                    report_id=persisted.report_id,
                    completed_at=done_now,
                )
                await done_session.commit()
            if persisted.usage_metadata is not None:
                llm_usage_records.append(persisted.usage_metadata.to_dict())
            completed += 1
        except (ValueError, LookupError, ReportValidationError) as exc:
            # Deterministic target/validation error -> permanent failure (no retries).
            err_text = sanitize_text(f"{type(exc).__name__}: {exc}")
            errors.append(f"request:{req.id}: {err_text}")
            fail_now = require_utc_datetime(clock(), field_name="now")
            await finalize_report_claim(
                session_factory,
                claim_id=budget_decision.claim_id,
                status="failed",
                now_utc=fail_now,
                error_message=err_text,
                next_retry_after=None,
            )
            async with session_factory() as fail_session:
                await _mark_request_failed_or_retry(
                    fail_session,
                    request_id=req.id,
                    failure_kind="permanent",
                    error_message=err_text,
                    now_utc=fail_now,
                    backoff_base_minutes=backoff_base_minutes,
                )
                await fail_session.commit()
            failed_permanent += 1
        except (ReportGenerationError, Exception) as exc:
            # Provider/network/timeout failure -> transient retry with backoff up to max_attempts.
            err_text = sanitize_text(f"{type(exc).__name__}: {exc}")
            errors.append(f"request:{req.id}: {err_text}")
            fail_now = require_utc_datetime(clock(), field_name="now")
            next_retry = (
                fail_now + timedelta(minutes=backoff_base_minutes * max(req.attempts, 1))
                if req.attempts < req.max_attempts
                else None
            )
            await finalize_report_claim(
                session_factory,
                claim_id=budget_decision.claim_id,
                status="failed",
                now_utc=fail_now,
                error_message=err_text,
                next_retry_after=next_retry,
            )
            async with session_factory() as fail_session:
                outcome = await _mark_request_failed_or_retry(
                    fail_session,
                    request_id=req.id,
                    failure_kind="transient",
                    error_message=err_text,
                    now_utc=fail_now,
                    backoff_base_minutes=backoff_base_minutes,
                )
                await fail_session.commit()
            if outcome == "retried":
                retried_transient += 1
            else:
                failed_transient_exhausted += 1

    return SubscriberResearchStageSummary(
        deactivated_failed=deactivated_failed,
        stale_requeued=stale_requeued,
        stale_exhausted=stale_exhausted,
        claimed=claimed,
        completed=completed,
        deduped_existing_report=deduped_existing,
        deferred_budget=deferred_budget,
        retried_transient=retried_transient,
        failed_permanent=failed_permanent,
        failed_transient_exhausted=failed_transient_exhausted,
        gemini_calls=gemini_calls,
        llm_usage=tuple(llm_usage_records),
        skipped_reason=skipped_reason,
        errors=tuple(errors),
    )
