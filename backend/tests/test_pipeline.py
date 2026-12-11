"""Offline and PostgreSQL integration tests for Phase 5.1 pipeline orchestration.

Zero live external provider calls, zero Gemini calls, and zero Telegram sends.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uuid
import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import get_database_settings
from backend.db.health import check_database_health
from backend.db.session import create_engine_from_url, create_session_factory
from backend.ingestion.context import IngestionContext
from backend.ingestion.monitoring import (
    OperationalStatusReport,
    TableFreshnessRow,
)
from backend.ingestion.runner import JobExecutionSummary, JobRunHandle
from backend.ingestion.watchlist import load_watchlist
from backend.intelligence.types import IntelligenceRunSummary
from backend.models.provenance import IngestionRun, PipelineRun
from backend.pipeline import (
    DEFAULT_PIPELINE_SCHEDULE,
    JobScheduleRule,
    PipelineExecutionResult,
    acquire_pipeline_lock,
    compute_pipeline_status,
    evaluate_detection_prerequisites,
    evaluate_due_jobs,
    get_last_successful_ingestion_times,
    recover_stale_running_runs,
    run_pipeline_once,
)
from backend.scripts.run_pipeline import (
    build_parser,
    exit_code_for_result,
    format_pipeline_summary,
)

T0 = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
TEST_LOCK_KEY = 0x534D4950_00059999  # Dedicated test advisory lock key


# ---------------------------------------------------------------------------
# Offline unit tests: scheduling, prerequisites, status semantics, CLI
# ---------------------------------------------------------------------------


def test_schedule_due_calculation_utc_boundaries_and_catchup() -> None:
    # 1. Never-run state: all automatic jobs due in exact order; `seed` skipped as manual_only
    eval_empty = evaluate_due_jobs(now=T0, last_success_by_job={})
    assert eval_empty.due_jobs == ("market", "pools", "pool_details", "news", "supply", "holders")
    assert ("seed", "manual_only") in eval_empty.skipped_jobs

    # 2. Exact UTC boundary (15m elapsed) -> due; 14m59s -> not due; non-UTC offset normalized cleanly
    plus_2h = timezone(timedelta(hours=2))
    last_ok = {
        "market": (T0 - timedelta(minutes=15)).astimezone(plus_2h),  # exactly 15m -> due
        "pools": T0 - timedelta(minutes=14, seconds=59),  # 1s short -> not due
        "pool_details": T0 - timedelta(hours=10),  # 10 missed intervals -> ONE catch-up entry
        "news": T0 - timedelta(minutes=30),  # not due
        "supply": T0 - timedelta(hours=6),  # exactly 6h -> due
        "holders": T0 - timedelta(hours=5, minutes=59),  # not due
    }
    eval_mixed = evaluate_due_jobs(now=T0, last_success_by_job=last_ok)
    assert eval_mixed.due_jobs == ("market", "pool_details", "supply")
    assert eval_mixed.due_jobs.count("pool_details") == 1  # single catch-up, no replay storm

    # 3. Naive datetime rejected
    with pytest.raises(ValueError, match="timezone-aware"):
        evaluate_due_jobs(now=datetime(2026, 12, 11, 12, 0, 0), last_success_by_job={})


def _status_report(*, market_stale: bool, pools_stale: bool, market_rows: int = 5, pool_rows: int = 3) -> OperationalStatusReport:
    return OperationalStatusReport(
        checked_at=T0,
        freshness=(
            TableFreshnessRow(
                table_name="token_market_snapshots",
                total_rows=market_rows,
                rows_with_raw_id=market_rows,
                earliest_observed_at=T0 - timedelta(hours=1),
                latest_observed_at=T0 - timedelta(minutes=90 if market_stale else 5),
                age_minutes=90.0 if market_stale else 5.0,
                is_stale=market_stale,
            ),
            TableFreshnessRow(
                table_name="pool_snapshots",
                total_rows=pool_rows,
                rows_with_raw_id=pool_rows,
                earliest_observed_at=T0 - timedelta(hours=1),
                latest_observed_at=T0 - timedelta(minutes=90 if pools_stale else 5),
                age_minutes=90.0 if pools_stale else 5.0,
                is_stale=pools_stale,
            ),
        ),
        endpoint_usage=(),
        run_health=(),
        total_raw_responses=10,
        unlinked_normalized_rows=0,
    )


def _job_summary(name: str, status: str) -> JobExecutionSummary:
    return JobExecutionSummary(
        job_name=name,
        source="mock",
        run_id=uuid.uuid4(),
        status=status,
        records_written=1 if status == "success" else 0,
        requests_made=1,
        errors=("boom",) if status == "failed" else (),
    )


def test_detection_prerequisites_and_aggregate_status_semantics() -> None:
    # Both core datasets stale -> skip detection
    ok, reason = evaluate_detection_prerequisites(
        status_report=_status_report(market_stale=True, pools_stale=True),
        job_summaries=[],
    )
    assert not ok
    assert reason == "core_datasets_stale_or_empty"

    # Core market & pools jobs both failed -> skip detection even if old snapshots still within SLA
    ok, reason = evaluate_detection_prerequisites(
        status_report=_status_report(market_stale=False, pools_stale=False),
        job_summaries=[_job_summary("market", "failed"), _job_summary("pools", "failed")],
    )
    assert not ok
    assert reason == "core_market_and_pool_ingestion_failed"

    # At least one core dataset fresh -> detection eligible
    ok, reason = evaluate_detection_prerequisites(
        status_report=_status_report(market_stale=False, pools_stale=True),
        job_summaries=[_job_summary("market", "success"), _job_summary("pools", "failed")],
    )
    assert ok
    assert reason == "prerequisites_met"

    # Aggregate status combinations
    assert compute_pipeline_status(job_summaries=[_job_summary("market", "success")], detection_status="success") == "success"
    assert compute_pipeline_status(job_summaries=[_job_summary("market", "success"), _job_summary("pools", "failed")], detection_status="success") == "partial"
    assert compute_pipeline_status(job_summaries=[_job_summary("market", "success")], detection_status="failed") == "partial"
    assert compute_pipeline_status(job_summaries=[_job_summary("market", "failed"), _job_summary("pools", "failed")], detection_status="skipped") == "failed"
    assert compute_pipeline_status(job_summaries=[], detection_status="skipped") == "success"
    assert compute_pipeline_status(job_summaries=[], detection_status="failed") == "failed"


def test_pipeline_cli_parser_exit_codes_and_summary_formatting() -> None:
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args([])  # --once is required

    args = parser.parse_args(["--once"])
    assert args.once is True

    skipped = PipelineExecutionResult(lock_acquired=False, pipeline_name="smip_ingest_detect", status="skipped_locked")
    assert exit_code_for_result(skipped) == 0
    assert "advisory lock" in "\n".join(format_pipeline_summary(skipped))

    assert exit_code_for_result(PipelineExecutionResult(lock_acquired=True, pipeline_name="p", status="success")) == 0
    assert exit_code_for_result(PipelineExecutionResult(lock_acquired=True, pipeline_name="p", status="partial")) == 2
    assert exit_code_for_result(PipelineExecutionResult(lock_acquired=True, pipeline_name="p", status="failed")) == 1


# ---------------------------------------------------------------------------
# PostgreSQL integration tests: advisory locks, stale recovery, orchestration
# ---------------------------------------------------------------------------


async def _require_live_engine():
    settings = get_database_settings()
    engine = create_engine_from_url(settings.database_url.get_secret_value())
    health = await check_database_health(engine)
    if not health.ok:
        await engine.dispose()
        pytest.skip("Local PostgreSQL is not reachable")
    return engine


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_advisory_lock_concurrency_and_release_on_error() -> None:
    engine = await _require_live_engine()
    try:
        # 1. Acquire lock -> concurrent acquisition on second connection returns False
        async with acquire_pipeline_lock(engine, lock_key=TEST_LOCK_KEY) as first:
            assert first is True
            async with acquire_pipeline_lock(engine, lock_key=TEST_LOCK_KEY) as second:
                assert second is False

        # 2. Released after normal exit -> re-acquisition succeeds
        async with acquire_pipeline_lock(engine, lock_key=TEST_LOCK_KEY) as third:
            assert third is True

        # 3. Released even when body raises an exception
        with pytest.raises(RuntimeError, match="simulated crash"):
            async with acquire_pipeline_lock(engine, lock_key=TEST_LOCK_KEY) as fourth:
                assert fourth is True
                raise RuntimeError("simulated crash")

        async with acquire_pipeline_lock(engine, lock_key=TEST_LOCK_KEY) as fifth:
            assert fifth is True
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_stale_run_recovery_only_recovers_pipeline_owned_running_runs() -> None:
    """Verify ownership-based recovery never touches manual runs (even >30m old) or completed runs."""
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    test_pipeline = f"test_recovery_{uuid.uuid4().hex[:8]}"
    test_job = f"test_job_{uuid.uuid4().hex[:8]}"
    created_pipeline_ids: list[uuid.UUID] = []
    created_ingestion_ids: list[uuid.UUID] = []

    try:
        async with session_factory() as session:
            # 1. Pipeline-owned ingestion run that already completed BEFORE the pipeline crashed
            owned_completed_ing = IngestionRun(
                job_name=test_job,
                source="mock",
                status="success",
                started_at=T0 - timedelta(minutes=30),
                finished_at=T0 - timedelta(minutes=29),
            )
            # 2. Orphaned pipeline-owned ingestion run still stuck in 'running' -> MUST be recovered
            owned_orphan_ing = IngestionRun(
                job_name=test_job,
                source="mock",
                status="running",
                started_at=T0 - timedelta(minutes=20),
            )
            # 3. Long-running manual ingestion job (>30m old, e.g. 2 hours) -> MUST NOT be touched
            old_manual_ing = IngestionRun(
                job_name=test_job,
                source="mock",
                status="running",
                started_at=T0 - timedelta(hours=2),
            )
            # 4. Recent manual running ingestion job (5m old) -> MUST NOT be touched
            recent_manual_ing = IngestionRun(
                job_name=test_job,
                source="mock",
                status="running",
                started_at=T0 - timedelta(minutes=5),
            )
            # 5. Already-failed ingestion run -> MUST NOT be modified and must not reset due time
            already_failed_ing = IngestionRun(
                job_name=test_job,
                source="mock",
                status="failed",
                started_at=T0 - timedelta(minutes=2),
                finished_at=T0 - timedelta(minutes=1),
                error_message="original failure",
            )
            session.add_all(
                [
                    owned_completed_ing,
                    owned_orphan_ing,
                    old_manual_ing,
                    recent_manual_ing,
                    already_failed_ing,
                ]
            )
            await session.flush()

            # Orphaned running pipeline run correlating both its completed job and crashed job
            orphan_pipe = PipelineRun(
                pipeline_name=test_pipeline,
                status="running",
                started_at=T0 - timedelta(minutes=30),
                metadata_json={
                    "ingestion_run_ids": [str(owned_completed_ing.id), str(owned_orphan_ing.id)]
                },
            )
            session.add(orphan_pipe)
            await session.commit()

            created_pipeline_ids.append(orphan_pipe.id)
            created_ingestion_ids.extend(
                [
                    owned_completed_ing.id,
                    owned_orphan_ing.id,
                    old_manual_ing.id,
                    recent_manual_ing.id,
                    already_failed_ing.id,
                ]
            )

        # Acquire advisory lock before running recovery (matching production orchestrator)
        async with acquire_pipeline_lock(engine, lock_key=TEST_LOCK_KEY) as acquired:
            assert acquired is True
            async with session_factory() as session:
                rec_pipe, rec_ing = await recover_stale_running_runs(
                    session,
                    pipeline_name=test_pipeline,
                    now=T0,
                )
                await session.commit()
                assert rec_pipe == 1
                assert rec_ing == 1

                # Orphaned pipeline + its orphaned running ingestion run were recovered
                r_pipe = await session.get(PipelineRun, orphan_pipe.id)
                r_owned_orphan = await session.get(IngestionRun, owned_orphan_ing.id)
                assert r_pipe is not None and r_pipe.status == "failed"
                assert r_owned_orphan is not None and r_owned_orphan.status == "failed"
                assert "orphaned pipeline-owned" in (r_owned_orphan.error_message or "")

                # Active manual run >30m old was NOT modified
                r_old_manual = await session.get(IngestionRun, old_manual_ing.id)
                assert r_old_manual is not None and r_old_manual.status == "running"
                assert r_old_manual.finished_at is None

                # Recent running manual run was NOT modified
                r_recent_manual = await session.get(IngestionRun, recent_manual_ing.id)
                assert r_recent_manual is not None and r_recent_manual.status == "running"

                # Completed runs (success & already-failed) were NOT modified
                r_owned_done = await session.get(IngestionRun, owned_completed_ing.id)
                r_already_failed = await session.get(IngestionRun, already_failed_ing.id)
                assert r_owned_done is not None and r_owned_done.status == "success"
                assert r_already_failed is not None and r_already_failed.error_message == "original failure"

                # Failed runs did not reset successful due timestamp
                last_ok_map = await get_last_successful_ingestion_times(session)
                assert last_ok_map[test_job] == owned_completed_ing.finished_at
    finally:
        async with session_factory() as cleanup:
            if created_pipeline_ids:
                await cleanup.execute(delete(PipelineRun).where(PipelineRun.id.in_(created_pipeline_ids)))
            if created_ingestion_ids:
                await cleanup.execute(delete(IngestionRun).where(IngestionRun.id.in_(created_ingestion_ids)))
            await cleanup.commit()
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_pipeline_orchestration_partial_failure_skip_and_interruption() -> None:
    """End-to-end PostgreSQL orchestration test using mocked provider jobs (no live HTTP)."""
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    test_pipeline = f"test_orch_{uuid.uuid4().hex[:8]}"
    prefix = f"t51_{uuid.uuid4().hex[:6]}"
    job_a = f"{prefix}_market"
    job_b = f"{prefix}_pools"
    job_c = f"{prefix}_news"

    schedule = (
        JobScheduleRule(job_name=job_a, interval=timedelta(minutes=15), automatic=True),
        JobScheduleRule(job_name=job_b, interval=timedelta(minutes=15), automatic=True),
        JobScheduleRule(job_name=job_c, interval=timedelta(minutes=60), automatic=True),
        JobScheduleRule(job_name="seed", interval=None, automatic=False),
    )

    executed_order: list[str] = []
    detect_calls = 0

    async def ok_job_a(ctx: IngestionContext, handle: JobRunHandle) -> None:
        executed_order.append(job_a)
        handle.requests_made += 1
        handle.records_written += 2

    async def failing_job_b(ctx: IngestionContext, handle: JobRunHandle) -> None:
        executed_order.append(job_b)
        handle.requests_made += 1
        raise RuntimeError("simulated provider outage")

    async def ok_job_c(ctx: IngestionContext, handle: JobRunHandle) -> None:
        executed_order.append(job_c)
        handle.requests_made += 1
        handle.records_written += 1

    async def interrupting_job(ctx: IngestionContext, handle: JobRunHandle) -> None:
        raise KeyboardInterrupt()

    async def fake_detect(sf) -> IntelligenceRunSummary:
        nonlocal detect_calls
        detect_calls += 1
        return IntelligenceRunSummary(
            observations_analyzed=42,
            events_created=0,
            events_deduplicated=0,
            skipped_detectors=(),
            errors=(),
        )

    async def fresh_status(sf) -> OperationalStatusReport:
        return _status_report(market_stale=False, pools_stale=False)

    dummy_ctx = IngestionContext(
        session_factory=session_factory,
        watchlist=load_watchlist(),
        coingecko=SimpleNamespace(),  # type: ignore[arg-type]
        onchain=SimpleNamespace(),  # type: ignore[arg-type]
        solana=SimpleNamespace(),  # type: ignore[arg-type]
    )

    try:
        # 1. First run: job_a succeeds, job_b fails, job_c still runs & succeeds -> partial + detection runs
        res1 = await run_pipeline_once(
            engine,
            session_factory,
            dummy_ctx,
            pipeline_name=test_pipeline,
            schedule=schedule,
            job_registry={
                job_a: ("coingecko", ok_job_a),
                job_b: ("onchain", failing_job_b),
                job_c: ("coingecko", ok_job_c),
            },
            detect_fn=fake_detect,
            status_fn=fresh_status,
            now_fn=lambda: T0,
            lock_key=TEST_LOCK_KEY,
        )
        assert res1.lock_acquired is True
        assert res1.status == "partial"
        assert executed_order == [job_a, job_b, job_c]
        assert res1.detection_status == "success"
        assert detect_calls == 1

        # 2. Second run 5 minutes later: job_a & job_c are NOT due; job_b failed so it IS still due!
        executed_order.clear()
        res2 = await run_pipeline_once(
            engine,
            session_factory,
            dummy_ctx,
            pipeline_name=test_pipeline,
            schedule=schedule,
            job_registry={
                job_a: ("coingecko", ok_job_a),
                job_b: ("onchain", ok_job_a),  # now succeeds
                job_c: ("coingecko", ok_job_c),
            },
            detect_fn=fake_detect,
            status_fn=fresh_status,
            now_fn=lambda: T0 + timedelta(minutes=5),
            lock_key=TEST_LOCK_KEY,
        )
        assert res2.due_jobs == (job_b,)
        assert res2.status == "success"

        # 3. Graceful interruption marks pipeline_runs failed and releases advisory lock
        with pytest.raises(KeyboardInterrupt):
            await run_pipeline_once(
                engine,
                session_factory,
                dummy_ctx,
                pipeline_name=test_pipeline,
                schedule=(JobScheduleRule(job_name=f"{prefix}_int", interval=timedelta(minutes=1), automatic=True),),
                job_registry={f"{prefix}_int": ("mock", interrupting_job)},
                detect_fn=fake_detect,
                status_fn=fresh_status,
                now_fn=lambda: T0 + timedelta(minutes=6),
                lock_key=TEST_LOCK_KEY,
            )

        # Lock must be released after KeyboardInterrupt
        async with acquire_pipeline_lock(engine, lock_key=TEST_LOCK_KEY) as after_int:
            assert after_int is True

        async with session_factory() as session:
            runs = list(
                (
                    await session.execute(
                        select(PipelineRun)
                        .where(PipelineRun.pipeline_name == test_pipeline)
                        .order_by(PipelineRun.started_at.asc())
                    )
                )
                .scalars()
                .all()
            )
            assert [r.status for r in runs] == ["partial", "success", "failed"]
            assert len(runs[0].metadata_json.get("ingestion_run_ids", [])) == 3
            assert runs[2].metadata_json.get("interrupted") is True
    finally:
        async with session_factory() as cleanup:
            await cleanup.execute(delete(PipelineRun).where(PipelineRun.pipeline_name == test_pipeline))
            await cleanup.execute(
                delete(IngestionRun).where(IngestionRun.job_name.like(f"{prefix}%"))
            )
            await cleanup.commit()
        await engine.dispose()
