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
    assert eval_empty.due_jobs == (
        "market",
        "pools",
        "pool_discovery",
        "pool_monitoring",
        "pool_details",
        "news",
        "supply",
        "holders",
    )
    assert ("seed", "manual_only") in eval_empty.skipped_jobs

    # 2. Exact UTC boundary (15m elapsed) -> due; 14m59s -> not due; non-UTC offset normalized cleanly
    plus_2h = timezone(timedelta(hours=2))
    last_ok = {
        "market": (T0 - timedelta(minutes=15)).astimezone(plus_2h),  # exactly 15m -> due
        "pools": T0 - timedelta(minutes=14, seconds=59),  # 1s short -> not due
        "pool_discovery": T0 - timedelta(minutes=60),  # exactly 60m -> due
        "pool_monitoring": T0 - timedelta(minutes=14),  # not due
        "pool_details": T0 - timedelta(hours=10),  # 10 missed intervals -> ONE catch-up entry
        "news": T0 - timedelta(minutes=30),  # not due
        "supply": T0 - timedelta(hours=6),  # exactly 6h -> due
        "holders": T0 - timedelta(hours=5, minutes=59),  # not due
    }
    eval_mixed = evaluate_due_jobs(now=T0, last_success_by_job=last_ok)
    assert eval_mixed.due_jobs == ("market", "pool_discovery", "pool_details", "supply")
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


@pytest.mark.asyncio
async def test_preflight_and_pipeline_cli_handle_missing_config_without_secrets(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    """Verify clean failure on missing required configuration without leaking secrets."""
    from pathlib import Path
    from backend.scripts.preflight import run_preflight
    from backend.scripts.run_pipeline import _run_cli

    monkeypatch.chdir(tmp_path)
    for var in (
        "DATABASE_URL",
        "COINGECKO_API_KEY",
        "SOLANA_RPC_URL",
        "GEMINI_API",
        "TELEGRAM_BOT_TOKEN",
    ):
        monkeypatch.delenv(var, raising=False)

    ok, lines = await run_preflight()
    assert ok is False
    joined = "\n".join(lines)
    assert "FAILED" in joined
    assert "coingecko_api_key" in joined.lower() or "solana_rpc_url" in joined.lower()

    exit_code = await _run_cli(build_parser().parse_args(["--once"]))
    assert exit_code == 1

    # Static validation: systemd templates contain no secrets and preserve required directives
    repo_root = Path(__file__).resolve().parents[2]
    svc_text = (repo_root / "deploy/systemd/smip-pipeline.service").read_text()
    tmr_text = (repo_root / "deploy/systemd/smip-pipeline.timer").read_text()
    assert "Type=oneshot" in svc_text
    assert "Restart=no" in svc_text
    assert "ProtectSystem=strict" in svc_text
    assert "ProtectHome=yes" in svc_text
    assert "PYTHONDONTWRITEBYTECODE=1" in svc_text
    assert "-m backend.scripts.run_pipeline --once" in svc_text
    assert "OnCalendar=*:0/15" in tmr_text
    assert "Persistent=true" in tmr_text
    for forbidden in ("COINGECKO_API_KEY=", "GEMINI_API=", "TELEGRAM_BOT_TOKEN=", "DATABASE_URL="):
        assert forbidden not in svc_text
        assert forbidden not in tmr_text


@pytest.mark.asyncio
async def test_wait_for_database_ready_bounded_retry_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify bounded PostgreSQL readiness retry succeeds on recovery and fails cleanly on timeout."""
    from backend.db import health as health_mod
    from backend.db.health import DatabaseHealthResult, wait_for_database_ready

    # 1. Transient failure followed by recovery within timeout
    calls = 0

    async def flaky_probe(_engine: object) -> DatabaseHealthResult:
        nonlocal calls
        calls += 1
        if calls < 3:
            return DatabaseHealthResult(ok=False, latency_ms=1.0, detail="database unavailable")
        return DatabaseHealthResult(ok=True, latency_ms=2.5, detail="connected")

    monkeypatch.setattr(health_mod, "check_database_health", flaky_probe)
    res, attempts = await wait_for_database_ready(
        object(),  # type: ignore[arg-type]
        timeout_seconds=1.0,
        poll_interval_seconds=0.01,
    )
    assert res.ok is True
    assert attempts == 3

    # 2. Persistent failure hits bounded timeout with explicit diagnostic
    async def always_down(_engine: object) -> DatabaseHealthResult:
        return DatabaseHealthResult(ok=False, latency_ms=1.0, detail="database unavailable")

    monkeypatch.setattr(health_mod, "check_database_health", always_down)
    res_fail, fail_attempts = await wait_for_database_ready(
        object(),  # type: ignore[arg-type]
        timeout_seconds=0.05,
        poll_interval_seconds=0.01,
    )
    assert res_fail.ok is False
    assert fail_attempts >= 2
    assert "not ready after" in res_fail.detail

    # 3. timeout_seconds=0 performs exactly one immediate probe
    res_zero, zero_attempts = await wait_for_database_ready(
        object(),  # type: ignore[arg-type]
        timeout_seconds=0.0,
        poll_interval_seconds=0.01,
    )
    assert res_zero.ok is False
    assert zero_attempts == 1


@pytest.mark.asyncio
async def test_sigterm_and_sigint_return_deterministic_posix_exit_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify SIGTERM returns 143, SIGINT returns 130, and active task receives CancelledError."""
    import asyncio
    import os
    import signal
    from backend.scripts import run_pipeline as rp

    assert rp.exit_code_for_signal(signal.SIGTERM) == 143
    assert rp.exit_code_for_signal(signal.SIGINT) == 130
    assert rp.exit_code_for_signal(None) == 130

    cleanup_ran = False

    async def slow_cli(_args: object) -> int:
        nonlocal cleanup_ran
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cleanup_ran = True
            raise
        return 0

    monkeypatch.setattr(rp, "_run_cli", slow_cli)
    args = build_parser().parse_args(["--once"])

    # Send real SIGTERM to this process while _run_with_signal_handling is awaiting slow_cli
    loop = asyncio.get_running_loop()
    loop.call_later(0.05, os.kill, os.getpid(), signal.SIGTERM)
    code_term = await rp._run_with_signal_handling(args)
    assert code_term == 143
    assert cleanup_ran is True

    # Send real SIGINT to this process -> must return 130
    cleanup_ran = False
    loop.call_later(0.05, os.kill, os.getpid(), signal.SIGINT)
    code_int = await rp._run_with_signal_handling(args)
    assert code_int == 130
    assert cleanup_ran is True


@pytest.mark.asyncio
async def test_phase_6_3_pipeline_persists_detection_and_llm_usage_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify pipeline_runs.metadata_json persists observations_analyzed, skipped_detectors, and llm_usage."""
    from contextlib import asynccontextmanager
    from backend.pipeline import orchestrator as orch
    from backend.pipeline.reporting import AutomatedReportingSummary

    captured_metadata: dict[str, object] = {}
    run_uuid = uuid.uuid4()
    report_uuid = uuid.uuid4()

    @asynccontextmanager
    async def fake_lock(_engine: object, *, lock_key: int):
        yield True

    class _DummySession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def commit(self):
            return None

    async def fake_recover(*_args, **_kwargs):
        return (0, 0)

    async def fake_start(*_args, **_kwargs):
        return run_uuid

    async def fake_last_success(*_args, **_kwargs):
        return {}

    async def fake_status(_sf):
        return _status_report(market_stale=False, pools_stale=False)

    async def fake_detect(_sf):
        return IntelligenceRunSummary(
            observations_analyzed=907,
            events_created=0,
            events_deduplicated=0,
            skipped_detectors=(
                ("pool_concentration", "deferred: requires multi-pool coverage"),
                ("holder_concentration[SOL]", "provider_unclassified_only"),
            ),
            errors=(),
            created_event_ids=(),
        )

    async def fake_reporting(*_args, **_kwargs):
        return AutomatedReportingSummary(
            triggers_discovered=2,
            reports_generated=1,
            attempts_made=2,
            generated_report_ids=(report_uuid,),
            skipped_by_reason=(),
            deferred_by_reason=(),
            failures=(),
            llm_usage=(
                {
                    "trigger_key": "scheduled:market:2026-12-11",
                    "report_id": str(report_uuid),
                    "outcome": "completed",
                    "model_name": "gemini-3.8-flash",
                    "prompt_token_count": 1500,
                    "candidates_token_count": 420,
                    "total_token_count": 1920,
                },
            ),
        )

    async def fake_finalize(_sf, **kwargs):
        captured_metadata.update(kwargs["metadata"])

    monkeypatch.setattr(orch, "acquire_pipeline_lock", fake_lock)
    monkeypatch.setattr(orch, "recover_stale_running_runs", fake_recover)
    monkeypatch.setattr(orch, "_start_pipeline_run", fake_start)
    monkeypatch.setattr(orch, "get_last_successful_ingestion_times", fake_last_success)
    monkeypatch.setattr(orch, "run_automated_report_stage", fake_reporting)
    monkeypatch.setattr(orch, "_finalize_pipeline_run", fake_finalize)

    result = await run_pipeline_once(
        object(),  # type: ignore[arg-type]
        lambda: _DummySession(),  # type: ignore[arg-type]
        SimpleNamespace(watchlist=SimpleNamespace(assets=(), pools=())),  # type: ignore[arg-type]
        schedule=(),
        detect_fn=fake_detect,
        status_fn=fake_status,
        gemini_client=object(),
        now_fn=lambda: T0,
    )

    assert result.status == "success"
    assert captured_metadata["observations_analyzed"] == 907
    assert captured_metadata["events_created"] == 0
    assert captured_metadata["events_deduplicated"] == 0
    assert captured_metadata["detection_skip_reason"] is None
    assert captured_metadata["skipped_detectors"] == [
        {"detector": "pool_concentration", "reason": "deferred: requires multi-pool coverage"},
        {"detector": "holder_concentration[SOL]", "reason": "provider_unclassified_only"},
    ]
    assert captured_metadata["reporting"]["llm_usage"] == [  # type: ignore[index]
        {
            "trigger_key": "scheduled:market:2026-12-11",
            "report_id": str(report_uuid),
            "outcome": "completed",
            "model_name": "gemini-3.8-flash",
            "prompt_token_count": 1500,
            "candidates_token_count": 420,
            "total_token_count": 1920,
        }
    ]


@pytest.mark.asyncio
async def test_gemini_unconfigured_visibility_in_preflight_and_monitoring(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    """Verify unconfigured Gemini is clearly surfaced without failing healthy ingestion/detection."""
    from pathlib import Path
    from backend.db.health import DatabaseHealthResult
    from backend.ingestion.monitoring import format_operational_report
    from backend.scripts import preflight as pf

    repo_root = Path(__file__).resolve().parents[2]
    watchlist_path = repo_root / "database/seeds/watchlist.json"

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://smip_app:pw@127.0.0.1:5433/smip")
    monkeypatch.setenv("COINGECKO_API_KEY", "test-cg-key")
    monkeypatch.setenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
    monkeypatch.delenv("GEMINI_API", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    async def fake_wait(_engine: object, **_kwargs: object) -> tuple[DatabaseHealthResult, int]:
        return DatabaseHealthResult(ok=True, latency_ms=1.2, detail="connected"), 1

    monkeypatch.setattr(pf, "wait_for_database_ready", fake_wait)

    ok, lines = await pf.run_preflight(watchlist_path)
    joined = "\n".join(lines)
    assert ok is True  # Gemini is optional; ingestion & detection remain operational
    assert "ingestion_and_detection: AVAILABLE" in joined
    assert "automated_reporting:     UNAVAILABLE" in joined
    assert "test-cg-key" not in joined

    # Monitoring formatter also surfaces reporting unavailability clearly
    report = OperationalStatusReport(
        checked_at=T0,
        freshness=(),
        endpoint_usage=(),
        run_health=(),
        total_raw_responses=5,
        unlinked_normalized_rows=0,
        gemini_configured=False,
        gemini_model="gemini-3.8-flash",
        auto_reports_enabled=True,
    )
    mon_text = "\n".join(format_operational_report(report))
    assert "reporting_availability: UNAVAILABLE" in mon_text
    assert "ingestion and intelligence detection are unaffected" in mon_text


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
            metrics_fn=None,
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
            metrics_fn=None,
            now_fn=lambda: T0 + timedelta(minutes=5),
            lock_key=TEST_LOCK_KEY,
        )
        assert res2.due_jobs == (job_b,)
        assert res2.status == "success"

        # 3. Graceful SIGTERM-style cancellation (asyncio.CancelledError):
        #    - Stops subsequent scheduled jobs
        #    - Finalizes BOTH the active IngestionRun and PipelineRun as 'failed' (zero stuck 'running')
        #    - Releases the PostgreSQL session advisory lock immediately
        import asyncio

        after_cancel_ran = False

        async def cancelling_job(_ctx: IngestionContext, _handle: JobRunHandle) -> None:
            raise asyncio.CancelledError()

        async def job_after_cancel(_ctx: IngestionContext, _handle: JobRunHandle) -> None:
            nonlocal after_cancel_ran
            after_cancel_ran = True

        with pytest.raises(asyncio.CancelledError):
            await run_pipeline_once(
                engine,
                session_factory,
                dummy_ctx,
                pipeline_name=test_pipeline,
                schedule=(
                    JobScheduleRule(job_name=f"{prefix}_int", interval=timedelta(minutes=1), automatic=True),
                    JobScheduleRule(job_name=f"{prefix}_after", interval=timedelta(minutes=1), automatic=True),
                ),
                job_registry={
                    f"{prefix}_int": ("mock", cancelling_job),
                    f"{prefix}_after": ("mock", job_after_cancel),
                },
                detect_fn=fake_detect,
                status_fn=fresh_status,
                now_fn=lambda: T0 + timedelta(minutes=6),
                lock_key=TEST_LOCK_KEY,
            )

        assert after_cancel_ran is False

        # Lock must be released immediately after CancelledError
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

            # Verify the interrupted IngestionRun was finalized as 'failed', NOT left stuck in 'running'
            int_ing_runs = list(
                (
                    await session.execute(
                        select(IngestionRun).where(IngestionRun.job_name == f"{prefix}_int")
                    )
                )
                .scalars()
                .all()
            )
            assert len(int_ing_runs) == 1
            assert int_ing_runs[0].status == "failed"
            assert int_ing_runs[0].finished_at is not None
            assert "interrupted" in (int_ing_runs[0].error_message or "").lower()
    finally:
        async with session_factory() as cleanup:
            await cleanup.execute(delete(PipelineRun).where(PipelineRun.pipeline_name == test_pipeline))
            await cleanup.execute(
                delete(IngestionRun).where(IngestionRun.job_name.like(f"{prefix}%"))
            )
            await cleanup.commit()
        await engine.dispose()
