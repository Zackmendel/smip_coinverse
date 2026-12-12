"""V2.1 tiered pool monitoring ingestion job (batched multi-pool + bounded deep details).

Reuses existing V1 normalizers, repositories, pacers, and PostgreSQL advisory
locking (`acquire_pipeline_lock`) without introducing a parallel scheduler framework.
Intentionally NOT added to V1 `DEFAULT_PIPELINE_SCHEDULE` or `ALL_JOBS_ORDER`;
invokable explicitly via `JOB_REGISTRY['pool_monitoring']` or `run_pool_monitoring_locked()`.
"""

from dataclasses import dataclass
from datetime import datetime
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.config import get_database_settings
from backend.ingestion.context import IngestionContext
from backend.ingestion.normalizers.errors import NormalizationError
from backend.ingestion.normalizers.pools import (
    normalize_onchain_multi_pools,
    normalize_onchain_pool_details_bundle,
)
from backend.ingestion.pool_lifecycle import (
    SELECTABLE_MONITORING_STATUSES,
    PoolLifecyclePolicy,
    evaluate_pool_after_successful_observation,
    evict_expired_probation_pools,
    record_pool_observation_failure,
)
from backend.ingestion.pool_scheduler import (
    POOL_INGESTION_ADVISORY_LOCK_KEY,
    POOL_MONITOR_ADVISORY_LOCK_KEY,
    PoolMonitoringPolicy,
    evaluate_tier_assignment,
    plan_monitoring_cycle,
)
from backend.ingestion.runner import JobExecutionSummary, JobRunHandle, run_ingestion_job, utc_now
from backend.models.registry import Pool
from backend.repositories.registry import upsert_dex, upsert_pool
from backend.repositories.snapshots import (
    upsert_ohlcv_candles,
    upsert_pool_snapshot,
    upsert_pool_trades,
)


@dataclass(frozen=True, slots=True)
class PoolMonitoringOutcome:
    """Structured counters for a single bounded monitoring cycle."""

    pools_selected: int = 0
    batches_executed: int = 0
    snapshots_written: int = 0
    missing_in_response: int = 0
    batch_failures: int = 0
    deep_details_attempted: int = 0
    deep_details_succeeded: int = 0
    deep_details_failed: int = 0
    probation_expired_evicted: int = 0
    skipped_backoff: int = 0
    skipped_not_due: int = 0


def _resolve_policies(ctx: IngestionContext) -> tuple[PoolMonitoringPolicy, PoolLifecyclePolicy]:
    mon_cfg = getattr(ctx, "pool_monitoring_policy", None)
    life_cfg = getattr(ctx, "pool_lifecycle_policy", None)
    if mon_cfg is not None and life_cfg is not None:
        return mon_cfg, life_cfg
    settings = get_database_settings()
    return (
        mon_cfg or PoolMonitoringPolicy.from_settings(settings),
        life_cfg or PoolLifecyclePolicy.from_settings(settings),
    )


async def run_pool_monitoring_job(
    ctx: IngestionContext,
    handle: JobRunHandle,
    *,
    lock_held: bool = False,
) -> PoolMonitoringOutcome:
    """Execute one bounded, fair three-tier pool monitoring cycle.

    When invoked directly (e.g., via manual CLI `ingest --job pool_monitoring`),
    acquires `POOL_INGESTION_ADVISORY_LOCK_KEY` so it cannot overlap with
    `run_pool_monitoring_locked`, `pools`, or `pool_details`. When invoked from
    `run_pool_monitoring_locked`, `lock_held=True` avoids nested lock acquisition.
    """
    if ctx.onchain is None:
        raise RuntimeError("OnchainProvider is not configured on IngestionContext")

    if not lock_held:
        from backend.pipeline.locks import acquire_pool_ingestion_lock

        async with acquire_pool_ingestion_lock(ctx.session_factory) as acquired:
            if not acquired:
                handle.record_error(
                    "pool_monitoring: skipped because pool ingestion lock is held by another job"
                )
                return PoolMonitoringOutcome()
            return await _execute_pool_monitoring_cycle(ctx, handle)

    return await _execute_pool_monitoring_cycle(ctx, handle)


async def _execute_pool_monitoring_cycle(
    ctx: IngestionContext,
    handle: JobRunHandle,
) -> PoolMonitoringOutcome:
    """Core bounded monitoring execution assuming pool-ingestion lock is already held."""

    mon_policy, life_policy = _resolve_policies(ctx)
    network = ctx.watchlist.network
    cycle_now: datetime = utc_now()

    # 1. Evict expired probation pools before selecting candidates.
    async with ctx.session_factory() as session:
        probation_expired_evicted = await evict_expired_probation_pools(
            session, now_utc=cycle_now
        )
        candidates = list(
            (
                await session.execute(
                    select(Pool).where(Pool.monitoring_status.in_(SELECTABLE_MONITORING_STATUSES))
                )
            )
            .scalars()
            .all()
        )
        await session.commit()

    plan = plan_monitoring_cycle(candidates, now_utc=cycle_now, policy=mon_policy)
    if plan.total_selected == 0:
        return PoolMonitoringOutcome(
            probation_expired_evicted=probation_expired_evicted,
            skipped_backoff=plan.skipped_backoff_count,
            skipped_not_due=plan.skipped_not_due_count,
        )

    multi_pacer = ctx.get_pacer("onchain")
    details_pacer = ctx.get_pacer("onchain_pool_details")

    batches_executed = 0
    snapshots_written = 0
    missing_in_response = 0
    batch_failures = 0
    deep_details_attempted = 0
    deep_details_succeeded = 0
    deep_details_failed = 0

    # 2. Batched multi-pool snapshot execution (<= 30 addresses per request).
    for batch in plan.multi_pool_batches:
        batches_executed += 1
        batch_addrs = [p.pool_address for p in batch]
        fetch_started_at = utc_now()

        try:
            async with multi_pacer.slot():
                handle.requests_made += 1
                response = await ctx.onchain.gt_get_multi_pools(
                    network=network,
                    pool_addresses=batch_addrs,
                )
        except Exception as exc:
            batch_failures += 1
            err_msg = f"pool_monitoring[batch]: {type(exc).__name__}: {exc}"
            handle.record_error(err_msg)
            async with ctx.session_factory() as session:
                for p in batch:
                    await record_pool_observation_failure(
                        session,
                        pool_id=p.id,
                        attempted_at=fetch_started_at,
                        failure_reason=err_msg,
                        policy=life_policy,
                    )
                await session.commit()
            continue

        raw_id = await handle.persist_raw_response(
            endpoint=f"GET /onchain/networks/{network}/pools/multi/{{addresses}}",
            payload=response,
            http_status=200,
            request_params={"network": network, "pool_addresses": batch_addrs},
        )

        try:
            normalized_resources = normalize_onchain_multi_pools(
                response,
                fetch_started_at=fetch_started_at,
                network=network,
            )
        except NormalizationError as exc:
            batch_failures += 1
            err_msg = f"pool_monitoring[normalize]: {exc}"
            handle.record_error(err_msg)
            async with ctx.session_factory() as session:
                for p in batch:
                    await record_pool_observation_failure(
                        session,
                        pool_id=p.id,
                        attempted_at=fetch_started_at,
                        failure_reason=err_msg,
                        policy=life_policy,
                    )
                await session.commit()
            continue

        by_address = {res.pool.pool_address: res for res in normalized_resources}

        # Persist each pool's snapshot + lifecycle update atomically per pool so a
        # persistence error on one pool never partially updates lifecycle state.
        for target_pool in batch:
            res = by_address.get(target_pool.pool_address)
            if res is None:
                # Absent pool in provider batch is NEVER treated as zero liquidity.
                missing_in_response += 1
                async with ctx.session_factory() as session:
                    await record_pool_observation_failure(
                        session,
                        pool_id=target_pool.id,
                        attempted_at=fetch_started_at,
                        failure_reason="provider_pool_missing_in_batch",
                        policy=life_policy,
                    )
                    await session.commit()
                continue

            try:
                async with ctx.session_factory() as session:
                    dex_id = None
                    if res.dex is not None:
                        dex = await upsert_dex(session, slug=res.dex.slug, name=res.dex.name)
                        dex_id = dex.id

                    pool_row = await upsert_pool(
                        session,
                        pool_address=res.pool.pool_address,
                        dex_id=dex_id,
                        network=res.pool.network,
                        name=res.pool.name,
                        pool_fee_pct=res.pool.pool_fee_pct,
                        pool_created_at=res.pool.pool_created_at,
                    )

                    await upsert_pool_snapshot(
                        session,
                        **res.snapshot.to_repository_kwargs(
                            pool_id=pool_row.id,
                            ingestion_run_id=handle.run_id,
                            raw_api_response_id=raw_id,
                        ),
                    )

                    evaluate_pool_after_successful_observation(
                        pool_row,
                        observed_at=res.snapshot.observed_at,
                        attempted_at=fetch_started_at,
                        base_price_usd=res.snapshot.pool_base_price_usd,
                        liquidity_usd=res.snapshot.pool_liquidity_usd,
                        volume_24h_usd=res.snapshot.pool_volume_24h_usd,
                        buys_24h=res.snapshot.buys_24h,
                        sells_24h=res.snapshot.sells_24h,
                        policy=life_policy,
                    )

                    # Promote actively observed `eligible` pools to `monitored` and
                    # maintain Tier 1 / Tier 2 assignment.
                    if pool_row.monitoring_status == "eligible":
                        pool_row.monitoring_status = "monitored"
                    if pool_row.monitoring_status in ("eligible", "monitored"):
                        pool_row.monitoring_tier = evaluate_tier_assignment(
                            pool_row,
                            liquidity_usd=res.snapshot.pool_liquidity_usd,
                            volume_24h_usd=res.snapshot.pool_volume_24h_usd,
                            policy=mon_policy,
                        )

                    await session.commit()

                snapshots_written += 1
                handle.records_written += 1
            except Exception as exc:
                handle.record_error(
                    f"pool_monitoring[{target_pool.pool_address}]: {type(exc).__name__}: {exc}"
                )

    # 3. Bounded deep-detail execution (Tier 1 + rotating Tier 2 only; never Tier 3).
    processed_deep_ids: set = set()
    for deep_pool in plan.deep_detail_pools:
        if deep_pool.id in processed_deep_ids:
            continue
        processed_deep_ids.add(deep_pool.id)
        deep_details_attempted += 1
        fetch_started_at = utc_now()

        try:
            async with details_pacer.slot():
                handle.requests_made += 3
                bundle = await ctx.onchain.gt_get_pool_details(
                    network=network,
                    pool_address=deep_pool.pool_address,
                    timeframe="hour",
                    aggregate=1,
                )

            pool_info_raw_id = await handle.persist_raw_response(
                endpoint=f"GET /onchain/networks/{network}/pools/{{address}}",
                payload=bundle.pool_info,
                http_status=200,
                request_params={"network": network, "pool_address": deep_pool.pool_address},
            )
            ohlcv_raw_id = await handle.persist_raw_response(
                endpoint=f"GET /onchain/networks/{network}/pools/{{address}}/ohlcv/hour",
                payload=bundle.ohlcv,
                http_status=200,
                request_params={
                    "network": network,
                    "pool_address": deep_pool.pool_address,
                    "timeframe": "hour",
                    "aggregate": 1,
                },
            )
            trades_raw_id = await handle.persist_raw_response(
                endpoint=f"GET /onchain/networks/{network}/pools/{{address}}/trades",
                payload=bundle.trades,
                http_status=200,
                request_params={"network": network, "pool_address": deep_pool.pool_address},
            )

            normalized = normalize_onchain_pool_details_bundle(
                bundle,
                fetch_started_at=fetch_started_at,
                timeframe="hour",
                aggregate=1,
                network=network,
            )

            async with ctx.session_factory() as session:
                res = normalized.pool_resource
                dex_id = None
                if res.dex is not None:
                    dex = await upsert_dex(session, slug=res.dex.slug, name=res.dex.name)
                    dex_id = dex.id

                    pool_row = await upsert_pool(
                        session,
                        pool_address=res.pool.pool_address,
                        dex_id=dex_id,
                        network=res.pool.network,
                        name=res.pool.name,
                        pool_fee_pct=res.pool.pool_fee_pct,
                        pool_created_at=res.pool.pool_created_at,
                    )
                    pool_row.last_deep_detail_attempted_at = fetch_started_at

                    await upsert_pool_snapshot(
                    session,
                    **res.snapshot.to_repository_kwargs(
                        pool_id=pool_row.id,
                        ingestion_run_id=handle.run_id,
                        raw_api_response_id=pool_info_raw_id,
                    ),
                )
                candles_written = await upsert_ohlcv_candles(
                    session,
                    [
                        c.to_repository_row(
                            pool_id=pool_row.id,
                            ingestion_run_id=handle.run_id,
                            raw_api_response_id=ohlcv_raw_id,
                        )
                        for c in normalized.candles
                    ],
                )
                trades_written = await upsert_pool_trades(
                    session,
                    [
                        t.to_repository_row(
                            pool_id=pool_row.id,
                            ingestion_run_id=handle.run_id,
                            raw_api_response_id=trades_raw_id,
                        )
                        for t in normalized.trades
                    ],
                )
                await session.commit()

            deep_details_succeeded += 1
            handle.records_written += 1 + candles_written + trades_written
        except Exception as exc:
            deep_details_failed += 1
            err_msg = f"pool_monitoring_details[{deep_pool.pool_address}]: {type(exc).__name__}: {exc}"
            handle.record_error(err_msg)
            async with ctx.session_factory() as session:
                failed_pool = await record_pool_observation_failure(
                    session,
                    pool_id=deep_pool.id,
                    attempted_at=fetch_started_at,
                    failure_reason=err_msg,
                    policy=life_policy,
                )
                failed_pool.last_deep_detail_attempted_at = fetch_started_at
                await session.commit()

    return PoolMonitoringOutcome(
        pools_selected=plan.total_selected,
        batches_executed=batches_executed,
        snapshots_written=snapshots_written,
        missing_in_response=missing_in_response,
        batch_failures=batch_failures,
        deep_details_attempted=deep_details_attempted,
        deep_details_succeeded=deep_details_succeeded,
        deep_details_failed=deep_details_failed,
        probation_expired_evicted=probation_expired_evicted,
        skipped_backoff=plan.skipped_backoff_count,
        skipped_not_due=plan.skipped_not_due_count,
    )


async def run_pool_monitoring_locked(
    engine: AsyncEngine,
    ctx: IngestionContext,
    *,
    lock_key: int = POOL_INGESTION_ADVISORY_LOCK_KEY,
) -> tuple[bool, JobExecutionSummary | None]:
    """Execute `pool_monitoring` under the shared pool-ingestion PostgreSQL advisory lock.

    Prevents overlapping concurrent monitoring runs AND prevents overlap with V1
    `pools` / `pool_details` jobs that mutate the same pool snapshots and lifecycle state.
    Returns `(lock_acquired, summary_or_none)`.
    """
    from backend.pipeline.locks import acquire_pipeline_lock

    async with acquire_pipeline_lock(engine, lock_key=lock_key) as acquired:
        if not acquired:
            return False, None

        async def _locked_job(job_ctx: IngestionContext, job_handle: JobRunHandle):
            return await run_pool_monitoring_job(job_ctx, job_handle, lock_held=True)

        summary = await run_ingestion_job(
            ctx,
            job_name="pool_monitoring",
            source="onchain",
            job_fn=_locked_job,
        )
        return True, summary
