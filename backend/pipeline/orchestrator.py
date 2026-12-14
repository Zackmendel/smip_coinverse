"""One-shot PostgreSQL-coordinated ingestion and deterministic intelligence orchestrator."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal
import uuid
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.ingestion.context import IngestionContext
from backend.ingestion.jobs import JOB_REGISTRY
from backend.ingestion.monitoring import OperationalStatusReport, collect_operational_status
from backend.ingestion.runner import (
    JobCallable,
    JobExecutionSummary,
    run_ingestion_job,
    sanitize_text,
)
from backend.ingestion.serialization import to_jsonb_safe
from backend.intelligence.engine import run_intelligence_detection
from backend.intelligence.types import IntelligenceRunSummary
from backend.models.provenance import PipelineRun
from backend.pipeline.alerts import (
    AlertMatchingSummary,
    run_subscriber_alert_matching_stage,
)
from backend.pipeline.housekeeping import (
    HousekeepingStageSummary,
    run_housekeeping_stage,
)
from backend.pipeline.locks import (
    PIPELINE_ADVISORY_LOCK_KEY,
    acquire_pipeline_lock,
    recover_stale_running_runs,
)
from backend.pipeline.metrics import (
    MetricsStageSummary,
    run_v2_5_metrics_stage,
)
from backend.pipeline.reporting import (
    AutomatedReportingSummary,
    ReportAutomationPolicy,
    V2HierarchicalReportingPolicy,
    run_automated_report_stage,
    run_v2_hierarchical_report_stage,
)
from backend.pipeline.research_requests import (
    DEFAULT_MAX_SUBSCRIBER_REQUESTS_PER_CYCLE,
    DEFAULT_SUBSCRIBER_LEASE_MINUTES,
    SubscriberResearchStageSummary,
    run_subscriber_research_stage,
)
from backend.pipeline.schedule import (
    DEFAULT_PIPELINE_SCHEDULE,
    JobScheduleRule,
    evaluate_due_jobs,
    get_last_successful_ingestion_times,
)

DEFAULT_PIPELINE_NAME = "smip_ingest_detect"

PipelineOutcomeStatus = Literal["success", "partial", "failed", "skipped_locked"]
DetectionOutcomeStatus = Literal["skipped", "success", "failed"]

DetectCallable = Callable[[async_sessionmaker[AsyncSession]], Awaitable[IntelligenceRunSummary]]
StatusCallable = Callable[[async_sessionmaker[AsyncSession]], Awaitable[OperationalStatusReport]]
MetricsCallable = Callable[..., Awaitable[MetricsStageSummary]]
AlertsCallable = Callable[..., Awaitable[AlertMatchingSummary]]


@dataclass(frozen=True, slots=True)
class PipelineExecutionResult:
    lock_acquired: bool
    pipeline_name: str
    status: PipelineOutcomeStatus
    pipeline_run_id: uuid.UUID | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    due_jobs: tuple[str, ...] = ()
    skipped_jobs: tuple[tuple[str, str], ...] = ()
    job_summaries: tuple[JobExecutionSummary, ...] = ()
    detection_status: DetectionOutcomeStatus = "skipped"
    detection_skip_reason: str | None = None
    detection_summary: IntelligenceRunSummary | None = None
    alerts_summary: AlertMatchingSummary | None = None
    metrics_summary: MetricsStageSummary | None = None
    reporting_summary: AutomatedReportingSummary | None = None
    v2_reporting_summary: AutomatedReportingSummary | None = None
    subscriber_research_summary: SubscriberResearchStageSummary | None = None
    housekeeping_summary: HousekeepingStageSummary | None = None
    recovered_pipeline_runs: int = 0
    recovered_ingestion_runs: int = 0
    error_summary: str | None = None


def evaluate_detection_prerequisites(
    *,
    status_report: OperationalStatusReport,
    job_summaries: Sequence[JobExecutionSummary],
) -> tuple[bool, str]:
    """Decide whether deterministic intelligence detection can safely run.

    Reuses operational freshness SLAs so detection never evaluates an empty or
    stale dataset merely because a pipeline cycle started.
    """
    summary_by_job = {s.job_name: s for s in job_summaries}
    market_summary = summary_by_job.get("market")
    pools_summary = summary_by_job.get("pools")

    if (
        market_summary is not None
        and pools_summary is not None
        and market_summary.status == "failed"
        and pools_summary.status == "failed"
    ):
        return False, "core_market_and_pool_ingestion_failed"

    freshness_by_table = {f.table_name: f for f in status_report.freshness}
    market_tbl = freshness_by_table.get("token_market_snapshots")
    pools_tbl = freshness_by_table.get("pool_snapshots")

    market_fresh = bool(market_tbl and market_tbl.total_rows > 0 and not market_tbl.is_stale)
    pools_fresh = bool(pools_tbl and pools_tbl.total_rows > 0 and not pools_tbl.is_stale)

    if not market_fresh and not pools_fresh:
        return False, "core_datasets_stale_or_empty"

    return True, "prerequisites_met"


def compute_pipeline_status(
    *,
    job_summaries: Sequence[JobExecutionSummary],
    detection_status: DetectionOutcomeStatus,
    reporting_failures: int = 0,
) -> Literal["success", "partial", "failed"]:
    """Compute aggregate pipeline status (`success`, `partial`, or `failed`)."""
    attempted = len(job_summaries)
    succeeded = sum(1 for s in job_summaries if s.status == "success")
    partial = sum(1 for s in job_summaries if s.status == "partial")
    failed = sum(1 for s in job_summaries if s.status == "failed")

    if attempted == 0:
        if detection_status == "failed":
            return "failed"
        if reporting_failures > 0:
            return "partial"
        return "success"

    if succeeded == 0 and partial == 0:
        return "failed"

    if failed > 0 or partial > 0 or detection_status == "failed" or reporting_failures > 0:
        return "partial"

    return "success"


async def _start_pipeline_run(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    pipeline_name: str,
    started_at: datetime,
) -> uuid.UUID:
    async with session_factory() as session:
        row = PipelineRun(
            pipeline_name=pipeline_name,
            status="running",
            started_at=started_at,
        )
        session.add(row)
        await session.commit()
        return row.id


async def _record_owned_ingestion_run(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    pipeline_run_id: uuid.UUID,
    owned_run_ids: list[str],
) -> None:
    """Persist correlated ingestion_run_ids on the active PipelineRun before job execution."""
    async with session_factory() as session:
        await session.execute(
            update(PipelineRun)
            .where(PipelineRun.id == pipeline_run_id)
            .values(metadata_json=to_jsonb_safe({"ingestion_run_ids": owned_run_ids}))
        )
        await session.commit()


async def _finalize_pipeline_run(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    run_id: uuid.UUID,
    status: Literal["success", "partial", "failed"],
    completed_at: datetime,
    jobs_attempted: int,
    jobs_succeeded: int,
    jobs_failed: int,
    detection_status: DetectionOutcomeStatus,
    error_summary: str | None,
    metadata: dict[str, Any],
) -> None:
    async with session_factory() as session:
        stmt = (
            update(PipelineRun)
            .where(PipelineRun.id == run_id)
            .values(
                status=status,
                completed_at=completed_at,
                jobs_attempted=jobs_attempted,
                jobs_succeeded=jobs_succeeded,
                jobs_failed=jobs_failed,
                detection_status=detection_status,
                error_summary=sanitize_text(error_summary) if error_summary else None,
                metadata_json=to_jsonb_safe(metadata),
            )
        )
        await session.execute(stmt)
        await session.commit()


async def run_pipeline_once(
    engine: AsyncEngine,
    session_factory: async_sessionmaker[AsyncSession],
    ingestion_ctx: IngestionContext,
    *,
    pipeline_name: str = DEFAULT_PIPELINE_NAME,
    schedule: Sequence[JobScheduleRule] = DEFAULT_PIPELINE_SCHEDULE,
    job_registry: Mapping[str, tuple[str, JobCallable]] | None = None,
    detect_fn: DetectCallable = run_intelligence_detection,
    status_fn: StatusCallable = collect_operational_status,
    alerts_fn: AlertsCallable | None = run_subscriber_alert_matching_stage,
    metrics_fn: MetricsCallable | None = run_v2_5_metrics_stage,
    gemini_client: Any = None,
    report_policy: ReportAutomationPolicy | None = None,
    v2_report_policy: V2HierarchicalReportingPolicy | None = None,
    subscriber_research_fn: Any = run_subscriber_research_stage,
    subscriber_research_max_per_cycle: int = DEFAULT_MAX_SUBSCRIBER_REQUESTS_PER_CYCLE,
    subscriber_research_lease_minutes: int = DEFAULT_SUBSCRIBER_LEASE_MINUTES,
    housekeeping_fn: Any = run_housekeeping_stage,
    now_fn: Callable[[], datetime] | None = None,
    lock_key: int = PIPELINE_ADVISORY_LOCK_KEY,
) -> PipelineExecutionResult:
    """Execute one PostgreSQL-locked ingestion + deterministic intelligence cycle."""
    clock = now_fn or (lambda: datetime.now(timezone.utc))
    registry = job_registry if job_registry is not None else JOB_REGISTRY

    async with acquire_pipeline_lock(engine, lock_key=lock_key) as acquired:
        if not acquired:
            return PipelineExecutionResult(
                lock_acquired=False,
                pipeline_name=pipeline_name,
                status="skipped_locked",
            )

        started_at = clock()

        # 1. Recover any orphaned 'running' rows now that we hold the global lock.
        async with session_factory() as session:
            recovered_pipelines, recovered_ingestions = await recover_stale_running_runs(
                session,
                pipeline_name=pipeline_name,
                now=started_at,
            )
            await session.commit()

        # 2. Record the new pipeline run.
        run_id = await _start_pipeline_run(
            session_factory,
            pipeline_name=pipeline_name,
            started_at=started_at,
        )

        due_jobs: tuple[str, ...] = ()
        skipped_jobs: tuple[tuple[str, str], ...] = ()
        job_summaries: list[JobExecutionSummary] = []
        owned_ingestion_run_ids: list[str] = []
        detection_status: DetectionOutcomeStatus = "skipped"
        detection_skip_reason: str | None = None
        detection_summary: IntelligenceRunSummary | None = None
        alerts_summary: AlertMatchingSummary | None = None
        metrics_summary: MetricsStageSummary | None = None
        reporting_summary: AutomatedReportingSummary | None = None
        v2_reporting_summary: AutomatedReportingSummary | None = None
        subscriber_research_summary: SubscriberResearchStageSummary | None = None
        housekeeping_summary: HousekeepingStageSummary | None = None
        errors: list[str] = []

        try:
            # 3. Determine which automatic ingestion jobs are due.
            async with session_factory() as session:
                last_success = await get_last_successful_ingestion_times(session)
            eval_result = evaluate_due_jobs(
                now=started_at,
                last_success_by_job=last_success,
                schedule=schedule,
            )
            due_jobs = eval_result.due_jobs
            skipped_jobs = eval_result.skipped_jobs

            # 4. Execute due ingestion jobs sequentially, correlating each owned ingestion_run_id.
            async def _on_ingestion_started(ing_run_id: uuid.UUID) -> None:
                owned_ingestion_run_ids.append(str(ing_run_id))
                await _record_owned_ingestion_run(
                    session_factory,
                    pipeline_run_id=run_id,
                    owned_run_ids=owned_ingestion_run_ids,
                )

            for job_name in due_jobs:
                if job_name not in registry:
                    errors.append(f"Scheduled job {job_name!r} is not registered.")
                    continue
                source, job_fn = registry[job_name]
                summary = await run_ingestion_job(
                    ingestion_ctx,
                    job_name=job_name,
                    source=source,
                    job_fn=job_fn,
                    on_run_started=_on_ingestion_started,
                )
                job_summaries.append(summary)
                if summary.errors:
                    errors.append(f"{job_name}: {'; '.join(summary.errors)}")

            # 5. Evaluate detection prerequisites using operational freshness SLAs.
            op_status = await status_fn(session_factory)
            can_detect, reason = evaluate_detection_prerequisites(
                status_report=op_status,
                job_summaries=job_summaries,
            )

            if not can_detect:
                detection_status = "skipped"
                detection_skip_reason = reason
            else:
                try:
                    detection_summary = await detect_fn(session_factory)
                    if detection_summary.errors:
                        detection_status = "failed"
                        errors.extend(f"detection: {e}" for e in detection_summary.errors)
                    else:
                        detection_status = "success"
                except Exception as exc:
                    detection_status = "failed"
                    errors.append(sanitize_text(f"detection: {type(exc).__name__}: {exc}"))

            # 5.25. V2.6 subscriber alert matching (strictly isolated from ingestion/detection status).
            if alerts_fn is not None:
                try:
                    created_ids_for_alerts = (
                        detection_summary.created_event_ids
                        if detection_summary is not None
                        else ()
                    )
                    alerts_summary = await alerts_fn(
                        session_factory,
                        as_of=started_at,
                        candidate_event_ids=created_ids_for_alerts,
                    )
                    if alerts_summary.errors:
                        errors.extend(f"alerts: {e}" for e in alerts_summary.errors)
                except Exception as exc:
                    errors.append(sanitize_text(f"alerts: {type(exc).__name__}: {exc}"))

            # 5.5. V2.5 60-minute sentiment and on-chain activity snapshots (isolated from ingestion/detection).
            if metrics_fn is not None:
                try:
                    metrics_summary = await metrics_fn(
                        session_factory,
                        as_of=started_at,
                        rpc_provider=ingestion_ctx.solana,
                        current_cycle_detection_succeeded=(detection_status == "success"),
                    )
                    if metrics_summary.errors:
                        errors.extend(f"metrics: {e}" for e in metrics_summary.errors)
                except Exception as exc:
                    errors.append(sanitize_text(f"metrics: {type(exc).__name__}: {exc}"))

            # 6. Automated AI research report generation.
            if gemini_client is not None:
                created_event_ids = (
                    detection_summary.created_event_ids if detection_summary is not None else ()
                )
                if v2_report_policy is not None:
                    v2_reporting_summary = await run_v2_hierarchical_report_stage(
                        session_factory,
                        gemini_client=gemini_client,
                        created_event_ids=created_event_ids,
                        pipeline_run_id=run_id,
                        policy=v2_report_policy,
                        now_fn=clock,
                    )
                    if v2_reporting_summary.failures:
                        errors.extend(f"v2_reporting: {e}" for e in v2_reporting_summary.failures)
                else:
                    reporting_summary = await run_automated_report_stage(
                        session_factory,
                        watchlist=ingestion_ctx.watchlist,
                        gemini_client=gemini_client,
                        created_event_ids=created_event_ids,
                        pipeline_run_id=run_id,
                        policy=report_policy,
                        now_fn=clock,
                    )
                    if reporting_summary.failures:
                        errors.extend(f"reporting: {e}" for e in reporting_summary.failures)

            # 6.5. V2.6-C3 asynchronous subscriber private research requests (shares global Gemini budget).
            if subscriber_research_fn is not None:
                active_policy = (
                    v2_report_policy
                    if v2_report_policy is not None
                    else (report_policy if report_policy is not None else ReportAutomationPolicy())
                )
                public_attempts_used = (
                    (reporting_summary.attempts_made if reporting_summary is not None else 0)
                    + (v2_reporting_summary.attempts_made if v2_reporting_summary is not None else 0)
                )
                remaining_cycle_budget = max(0, active_policy.max_per_cycle - public_attempts_used)
                try:
                    subscriber_research_summary = await subscriber_research_fn(
                        session_factory,
                        gemini_client=gemini_client,
                        pipeline_run_id=run_id,
                        max_requests_per_cycle=subscriber_research_max_per_cycle,
                        remaining_cycle_gemini_budget=remaining_cycle_budget,
                        global_daily_gemini_limit=active_policy.max_per_day,
                        lease_minutes=subscriber_research_lease_minutes,
                        now_fn=clock,
                    )
                    if subscriber_research_summary.errors:
                        errors.extend(
                            f"subscriber_research: {e}" for e in subscriber_research_summary.errors
                        )
                except Exception as exc:
                    errors.append(
                        sanitize_text(f"subscriber_research: {type(exc).__name__}: {exc}")
                    )

            # 6.75. V2.7-C2 bounded 6h auth & rate-limit housekeeping (strictly isolated).
            if housekeeping_fn is not None:
                try:
                    housekeeping_summary = await housekeeping_fn(
                        session_factory,
                        as_of=started_at,
                    )
                    if housekeeping_summary.errors:
                        errors.extend(
                            f"housekeeping: {e}" for e in housekeeping_summary.errors
                        )
                except Exception as exc:
                    err_msg_hk = sanitize_text(f"housekeeping: {type(exc).__name__}: {exc}")
                    housekeeping_summary = HousekeepingStageSummary(
                        status="failed",
                        ran_at=started_at,
                        errors=(err_msg_hk,),
                    )
                    errors.append(err_msg_hk)

            total_reporting_failures = (
                (len(reporting_summary.failures) if reporting_summary else 0)
                + (len(v2_reporting_summary.failures) if v2_reporting_summary else 0)
            )
            final_status = compute_pipeline_status(
                job_summaries=job_summaries,
                detection_status=detection_status,
                reporting_failures=total_reporting_failures,
            )
            completed_at = clock()
            error_summary = sanitize_text("; ".join(errors)) if errors else None

            jobs_succeeded = sum(1 for s in job_summaries if s.status == "success")
            jobs_failed = sum(1 for s in job_summaries if s.status == "failed")
            metadata = {
                "ingestion_run_ids": owned_ingestion_run_ids,
                "due_jobs": list(due_jobs),
                "skipped_jobs": [{"job": name, "reason": rsn} for name, rsn in skipped_jobs],
                "job_statuses": {s.job_name: s.status for s in job_summaries},
                "detection_skip_reason": detection_skip_reason,
                "observations_analyzed": (
                    detection_summary.observations_analyzed if detection_summary else 0
                ),
                "events_created": detection_summary.events_created if detection_summary else 0,
                "events_deduplicated": (
                    detection_summary.events_deduplicated if detection_summary else 0
                ),
                "skipped_detectors": (
                    [
                        {"detector": name, "reason": rsn}
                        for name, rsn in detection_summary.skipped_detectors
                    ]
                    if detection_summary
                    else []
                ),
                "recovered_pipeline_runs": recovered_pipelines,
                "recovered_ingestion_runs": recovered_ingestions,
                "v2_6_alerts": (
                    {
                        "rules_evaluated": alerts_summary.rules_evaluated,
                        "events_inspected": alerts_summary.events_inspected,
                        "deliveries_created": alerts_summary.deliveries_created,
                        "deliveries_deduplicated": alerts_summary.deliveries_deduplicated,
                        "errors_count": len(alerts_summary.errors),
                    }
                    if alerts_summary is not None
                    else None
                ),
                "v2_6_research": (
                    {
                        "deactivated_failed": subscriber_research_summary.deactivated_failed,
                        "stale_requeued": subscriber_research_summary.stale_requeued,
                        "stale_exhausted": subscriber_research_summary.stale_exhausted,
                        "claimed": subscriber_research_summary.claimed,
                        "completed": subscriber_research_summary.completed,
                        "deduped_existing_report": subscriber_research_summary.deduped_existing_report,
                        "deferred_budget": subscriber_research_summary.deferred_budget,
                        "retried_transient": subscriber_research_summary.retried_transient,
                        "failed_permanent": subscriber_research_summary.failed_permanent,
                        "failed_transient_exhausted": subscriber_research_summary.failed_transient_exhausted,
                        "gemini_calls": subscriber_research_summary.gemini_calls,
                        "llm_usage": list(subscriber_research_summary.llm_usage),
                        "skipped_reason": subscriber_research_summary.skipped_reason,
                        "errors_count": len(subscriber_research_summary.errors),
                    }
                    if subscriber_research_summary is not None
                    else None
                ),
                "v2_7_housekeeping": (
                    housekeeping_summary.to_metadata_dict()
                    if housekeeping_summary is not None
                    else None
                ),
                "v2_5_metrics": (
                    {
                        "sentiment_due": metrics_summary.sentiment_due,
                        "sentiment_created": metrics_summary.sentiment_created,
                        "sentiment_snapshot_id": metrics_summary.sentiment_snapshot_id,
                        "sentiment_status": metrics_summary.sentiment_status,
                        "dex_aggregate_due": metrics_summary.dex_aggregate_due,
                        "dex_aggregate_created": metrics_summary.dex_aggregate_created,
                        "dex_aggregate_snapshot_id": metrics_summary.dex_aggregate_snapshot_id,
                        "network_due": metrics_summary.network_due,
                        "network_created": metrics_summary.network_created,
                        "network_snapshot_id": metrics_summary.network_snapshot_id,
                        "network_skipped_reason": metrics_summary.network_skipped_reason,
                        "errors_count": len(metrics_summary.errors),
                    }
                    if metrics_summary is not None
                    else None
                ),
                "reporting": (
                    {
                        "triggers_discovered": reporting_summary.triggers_discovered,
                        "reports_generated": reporting_summary.reports_generated,
                        "attempts_made": reporting_summary.attempts_made,
                        "generated_report_ids": [str(rid) for rid in reporting_summary.generated_report_ids],
                        "skipped_by_reason": dict(reporting_summary.skipped_by_reason),
                        "deferred_by_reason": dict(reporting_summary.deferred_by_reason),
                        "failures_count": len(reporting_summary.failures),
                        "llm_usage": list(reporting_summary.llm_usage),
                    }
                    if reporting_summary is not None
                    else None
                ),
                "v2_reporting": (
                    {
                        "triggers_discovered": v2_reporting_summary.triggers_discovered,
                        "reports_generated": v2_reporting_summary.reports_generated,
                        "reports_published": v2_reporting_summary.reports_published,
                        "reports_withheld": v2_reporting_summary.reports_withheld,
                        "published_slugs": list(v2_reporting_summary.published_slugs),
                        "attempts_made": v2_reporting_summary.attempts_made,
                        "generated_report_ids": [str(rid) for rid in v2_reporting_summary.generated_report_ids],
                        "skipped_by_reason": dict(v2_reporting_summary.skipped_by_reason),
                        "deferred_by_reason": dict(v2_reporting_summary.deferred_by_reason),
                        "failures_count": len(v2_reporting_summary.failures),
                        "llm_usage": list(v2_reporting_summary.llm_usage),
                    }
                    if v2_reporting_summary is not None
                    else None
                ),
            }

            await _finalize_pipeline_run(
                session_factory,
                run_id=run_id,
                status=final_status,
                completed_at=completed_at,
                jobs_attempted=len(job_summaries),
                jobs_succeeded=jobs_succeeded,
                jobs_failed=jobs_failed,
                detection_status=detection_status,
                error_summary=error_summary,
                metadata=metadata,
            )

            return PipelineExecutionResult(
                lock_acquired=True,
                pipeline_name=pipeline_name,
                status=final_status,
                pipeline_run_id=run_id,
                started_at=started_at,
                completed_at=completed_at,
                due_jobs=due_jobs,
                skipped_jobs=skipped_jobs,
                job_summaries=tuple(job_summaries),
                detection_status=detection_status,
                detection_skip_reason=detection_skip_reason,
                detection_summary=detection_summary,
                alerts_summary=alerts_summary,
                metrics_summary=metrics_summary,
                reporting_summary=reporting_summary,
                v2_reporting_summary=v2_reporting_summary,
                subscriber_research_summary=subscriber_research_summary,
                housekeeping_summary=housekeeping_summary,
                recovered_pipeline_runs=recovered_pipelines,
                recovered_ingestion_runs=recovered_ingestions,
                error_summary=error_summary,
            )

        except (KeyboardInterrupt, asyncio.CancelledError):
            completed_at = clock()
            interrupt_msg = "Pipeline execution interrupted before completion."
            await _finalize_pipeline_run(
                session_factory,
                run_id=run_id,
                status="failed",
                completed_at=completed_at,
                jobs_attempted=len(job_summaries),
                jobs_succeeded=sum(1 for s in job_summaries if s.status == "success"),
                jobs_failed=sum(1 for s in job_summaries if s.status == "failed"),
                detection_status=detection_status,
                error_summary=interrupt_msg,
                metadata={
                    "interrupted": True,
                    "ingestion_run_ids": owned_ingestion_run_ids,
                    "due_jobs": list(due_jobs),
                    "job_statuses": {s.job_name: s.status for s in job_summaries},
                },
            )
            raise
        except Exception as exc:
            completed_at = clock()
            err_msg = sanitize_text(f"{type(exc).__name__}: {exc}")
            await _finalize_pipeline_run(
                session_factory,
                run_id=run_id,
                status="failed",
                completed_at=completed_at,
                jobs_attempted=len(job_summaries),
                jobs_succeeded=sum(1 for s in job_summaries if s.status == "success"),
                jobs_failed=sum(1 for s in job_summaries if s.status == "failed"),
                detection_status=detection_status,
                error_summary=err_msg,
                metadata={
                    "ingestion_run_ids": owned_ingestion_run_ids,
                    "due_jobs": list(due_jobs),
                    "job_statuses": {s.job_name: s.status for s in job_summaries},
                },
            )
            raise
