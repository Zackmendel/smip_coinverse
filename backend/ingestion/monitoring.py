"""Operational monitoring over PostgreSQL: data freshness, API request volume, and traceability health.

PostgreSQL remains the sole source of truth — zero external monitoring
infrastructure required.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


@dataclass(frozen=True, slots=True)
class TableFreshnessRow:
    table_name: str
    total_rows: int
    rows_with_raw_id: int
    earliest_observed_at: datetime | None
    latest_observed_at: datetime | None
    age_minutes: float | None
    is_stale: bool


@dataclass(frozen=True, slots=True)
class EndpointUsageRow:
    source: str
    endpoint: str
    calls_last_1h: int
    calls_last_24h: int
    calls_total: int


@dataclass(frozen=True, slots=True)
class RunHealthRow:
    job_name: str
    total_runs: int
    success_runs: int
    partial_runs: int
    failed_runs: int
    running_runs: int
    last_finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class PipelineHealthRow:
    pipeline_name: str
    total_runs: int
    success_runs: int
    partial_runs: int
    failed_runs: int
    running_runs: int
    last_completed_at: datetime | None


@dataclass(frozen=True, slots=True)
class ReportClaimHealthRow:
    trigger_type: str
    total_claims: int
    completed_claims: int
    failed_claims: int
    active_claims: int
    total_attempts: int


@dataclass(frozen=True, slots=True)
class OperationalStatusReport:
    checked_at: datetime
    freshness: tuple[TableFreshnessRow, ...]
    endpoint_usage: tuple[EndpointUsageRow, ...]
    run_health: tuple[RunHealthRow, ...]
    total_raw_responses: int
    unlinked_normalized_rows: int
    pipeline_health: tuple[PipelineHealthRow, ...] = ()
    report_claim_health: tuple[ReportClaimHealthRow, ...] = ()
    gemini_configured: bool | None = None
    gemini_model: str | None = None
    auto_reports_enabled: bool | None = None


# Default freshness SLAs in minutes per observation table
DEFAULT_FRESHNESS_SLA_MINUTES: dict[str, int] = {
    "token_market_snapshots": 60,
    "pool_snapshots": 60,
    "ohlcv_candles": 120,
    "pool_trades": 120,
    "token_holder_snapshots": 360,
    "news_items": 180,
}

_OBSERVATION_TIME_COLUMNS: dict[str, str] = {
    "token_market_snapshots": "observed_at",
    "pool_snapshots": "observed_at",
    "ohlcv_candles": "open_time",
    "pool_trades": "traded_at",
    "token_holder_snapshots": "observed_at",
    "news_items": "published_at",
}


async def collect_operational_status(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    freshness_sla_minutes: dict[str, int] | None = None,
    gemini_configured: bool | None = None,
    gemini_model: str | None = None,
    auto_reports_enabled: bool | None = None,
) -> OperationalStatusReport:
    """Query PostgreSQL for freshness, API call counts, run health, and raw-response traceability."""
    now = datetime.now(timezone.utc)
    slas = freshness_sla_minutes or DEFAULT_FRESHNESS_SLA_MINUTES
    cutoff_1h = now - timedelta(hours=1)
    cutoff_24h = now - timedelta(hours=24)

    freshness_rows: list[TableFreshnessRow] = []
    endpoint_rows: list[EndpointUsageRow] = []
    run_rows: list[RunHealthRow] = []
    unlinked_total = 0

    async with session_factory() as session:
        for table, ts_col in _OBSERVATION_TIME_COLUMNS.items():
            row = (
                await session.execute(
                    text(
                        f"SELECT COUNT(*), COUNT(raw_api_response_id), "
                        f"MIN({ts_col}), MAX({ts_col}) FROM {table}"
                    )
                )
            ).one()
            total_rows, with_raw_id, earliest, latest = int(row[0]), int(row[1]), row[2], row[3]
            unlinked_total += total_rows - with_raw_id

            if latest is not None:
                age_min = round((now - latest).total_seconds() / 60.0, 2)
                sla = slas.get(table, 60)
                is_stale = age_min > sla
            else:
                age_min = None
                is_stale = True

            freshness_rows.append(
                TableFreshnessRow(
                    table_name=table,
                    total_rows=total_rows,
                    rows_with_raw_id=with_raw_id,
                    earliest_observed_at=earliest,
                    latest_observed_at=latest,
                    age_minutes=age_min,
                    is_stale=is_stale,
                )
            )

        total_raw = int((await session.execute(text("SELECT COUNT(*) FROM raw_api_responses"))).scalar_one())

        usage_result = (
            await session.execute(
                text(
                    "SELECT source, endpoint, "
                    "SUM(CASE WHEN fetched_at >= :c1h THEN 1 ELSE 0 END) AS calls_1h, "
                    "SUM(CASE WHEN fetched_at >= :c24h THEN 1 ELSE 0 END) AS calls_24h, "
                    "COUNT(*) AS calls_total "
                    "FROM raw_api_responses "
                    "GROUP BY source, endpoint "
                    "ORDER BY source, endpoint"
                ),
                {"c1h": cutoff_1h, "c24h": cutoff_24h},
            )
        ).all()
        for r in usage_result:
            endpoint_rows.append(
                EndpointUsageRow(
                    source=str(r[0]),
                    endpoint=str(r[1]),
                    calls_last_1h=int(r[2]),
                    calls_last_24h=int(r[3]),
                    calls_total=int(r[4]),
                )
            )

        runs_result = (
            await session.execute(
                text(
                    "SELECT job_name, COUNT(*) AS total, "
                    "SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END), "
                    "SUM(CASE WHEN status = 'partial' THEN 1 ELSE 0 END), "
                    "SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END), "
                    "SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END), "
                    "MAX(finished_at) "
                    "FROM ingestion_runs "
                    "GROUP BY job_name "
                    "ORDER BY job_name"
                )
            )
        ).all()
        for r in runs_result:
            run_rows.append(
                RunHealthRow(
                    job_name=str(r[0]),
                    total_runs=int(r[1]),
                    success_runs=int(r[2]),
                    partial_runs=int(r[3]),
                    failed_runs=int(r[4]),
                    running_runs=int(r[5]),
                    last_finished_at=r[6],
                )
            )

        pipeline_rows: list[PipelineHealthRow] = []
        pipeline_result = (
            await session.execute(
                text(
                    "SELECT pipeline_name, COUNT(*) AS total, "
                    "SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END), "
                    "SUM(CASE WHEN status = 'partial' THEN 1 ELSE 0 END), "
                    "SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END), "
                    "SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END), "
                    "MAX(completed_at) "
                    "FROM pipeline_runs "
                    "GROUP BY pipeline_name "
                    "ORDER BY pipeline_name"
                )
            )
        ).all()
        for r in pipeline_result:
            pipeline_rows.append(
                PipelineHealthRow(
                    pipeline_name=str(r[0]),
                    total_runs=int(r[1]),
                    success_runs=int(r[2]),
                    partial_runs=int(r[3]),
                    failed_runs=int(r[4]),
                    running_runs=int(r[5]),
                    last_completed_at=r[6],
                )
            )

        claim_rows: list[ReportClaimHealthRow] = []
        claim_result = (
            await session.execute(
                text(
                    "SELECT trigger_type, COUNT(*), "
                    "SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END), "
                    "SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END), "
                    "SUM(CASE WHEN status = 'claimed' THEN 1 ELSE 0 END), "
                    "COALESCE(SUM(attempts), 0) "
                    "FROM report_trigger_claims "
                    "GROUP BY trigger_type "
                    "ORDER BY trigger_type"
                )
            )
        ).all()
        for r in claim_result:
            claim_rows.append(
                ReportClaimHealthRow(
                    trigger_type=str(r[0]),
                    total_claims=int(r[1]),
                    completed_claims=int(r[2]),
                    failed_claims=int(r[3]),
                    active_claims=int(r[4]),
                    total_attempts=int(r[5]),
                )
            )

    return OperationalStatusReport(
        checked_at=now,
        freshness=tuple(freshness_rows),
        endpoint_usage=tuple(endpoint_rows),
        run_health=tuple(run_rows),
        total_raw_responses=total_raw,
        unlinked_normalized_rows=unlinked_total,
        pipeline_health=tuple(pipeline_rows),
        report_claim_health=tuple(claim_rows),
        gemini_configured=gemini_configured,
        gemini_model=gemini_model,
        auto_reports_enabled=auto_reports_enabled,
    )


def format_operational_report(report: OperationalStatusReport) -> list[str]:
    lines = [
        f"SMIP Operational Status ({report.checked_at.isoformat()}):",
        f"  total_raw_api_responses:  {report.total_raw_responses}",
        f"  unlinked_normalized_rows: {report.unlinked_normalized_rows}",
        "",
        "  Data Freshness & Traceability:",
    ]
    for f in report.freshness:
        state = "STALE" if f.is_stale else "FRESH"
        age = f"{f.age_minutes:.1f}m" if f.age_minutes is not None else "n/a"
        lines.append(
            f"    - {f.table_name}: rows={f.total_rows} linked={f.rows_with_raw_id} "
            f"age={age} [{state}]"
        )

    lines.append("")
    lines.append("  API Request Volume (raw_api_responses):")
    for u in report.endpoint_usage:
        lines.append(
            f"    - {u.source} | {u.endpoint}: 1h={u.calls_last_1h} 24h={u.calls_last_24h} total={u.calls_total}"
        )

    lines.append("")
    lines.append("  Ingestion Run Health:")
    for r in report.run_health:
        lines.append(
            f"    - {r.job_name}: total={r.total_runs} ok={r.success_runs} "
            f"partial={r.partial_runs} failed={r.failed_runs} stuck_running={r.running_runs}"
        )

    lines.append("")
    lines.append("  Pipeline Run Health:")
    if not report.pipeline_health:
        lines.append("    - (no pipeline runs recorded yet)")
    else:
        for p in report.pipeline_health:
            last_done = p.last_completed_at.isoformat() if p.last_completed_at else "n/a"
            lines.append(
                f"    - {p.pipeline_name}: total={p.total_runs} ok={p.success_runs} "
                f"partial={p.partial_runs} failed={p.failed_runs} running={p.running_runs} "
                f"last_completed={last_done}"
            )
    lines.append("")
    lines.append("  Automated Report Claims:")
    if report.gemini_configured is False:
        lines.append(
            "    - reporting_availability: UNAVAILABLE (GEMINI_API / GEMINI_API_KEY not configured — "
            "automated research report generation is skipped; ingestion and intelligence detection are unaffected)"
        )
    elif report.auto_reports_enabled is False:
        lines.append(
            "    - reporting_availability: DISABLED (AUTO_REPORTS_ENABLED=false — "
            "automated research report generation is skipped; ingestion and intelligence detection are unaffected)"
        )
    elif report.gemini_configured is True:
        model_label = report.gemini_model or "configured"
        lines.append(f"    - reporting_availability: AVAILABLE (model={model_label})")
    if not report.report_claim_health:
        lines.append("    - (no automated report claims recorded yet)")
    else:
        for c in report.report_claim_health:
            lines.append(
                f"    - {c.trigger_type}: claims={c.total_claims} completed={c.completed_claims} "
                f"failed={c.failed_claims} active={c.active_claims} attempts={c.total_attempts}"
            )
    return lines
