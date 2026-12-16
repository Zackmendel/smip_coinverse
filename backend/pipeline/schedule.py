"""Centralized ingestion cadence definitions and UTC due-job calculation."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ingestion.timestamps import require_utc_datetime
from backend.models.provenance import IngestionRun


@dataclass(frozen=True, slots=True)
class JobScheduleRule:
    """Cadence rule for a single registered ingestion job."""

    job_name: str
    interval: timedelta | None
    automatic: bool = True


# Centralized Phase 5.1 ingestion schedule (executed sequentially in this order).
# `market` and `pools` stay paired at 15m so pool-vs-market skew stays within 600s.
# `seed` is strictly manual / initial setup and never runs automatically.
DEFAULT_PIPELINE_SCHEDULE: tuple[JobScheduleRule, ...] = (
    JobScheduleRule(job_name="market", interval=timedelta(minutes=15), automatic=True),
    JobScheduleRule(job_name="pools", interval=timedelta(minutes=15), automatic=True),
    JobScheduleRule(job_name="pool_discovery", interval=timedelta(minutes=60), automatic=True),
    JobScheduleRule(job_name="pool_monitoring", interval=timedelta(minutes=15), automatic=True),
    JobScheduleRule(job_name="pool_details", interval=timedelta(minutes=60), automatic=True),
    JobScheduleRule(job_name="news", interval=timedelta(minutes=60), automatic=True),
    JobScheduleRule(job_name="supply", interval=timedelta(hours=6), automatic=True),
    JobScheduleRule(job_name="holders", interval=timedelta(hours=6), automatic=True),
    JobScheduleRule(job_name="seed", interval=None, automatic=False),
)


@dataclass(frozen=True, slots=True)
class ScheduleEvaluation:
    due_jobs: tuple[str, ...]
    skipped_jobs: tuple[tuple[str, str], ...]


def evaluate_due_jobs(
    *,
    now: datetime,
    last_success_by_job: Mapping[str, datetime | None],
    schedule: Sequence[JobScheduleRule] = DEFAULT_PIPELINE_SCHEDULE,
) -> ScheduleEvaluation:
    """Deterministically select due automatic jobs in schedule order.

    Rules:
    - `now` and all historical timestamps must be timezone-aware UTC datetimes.
    - Non-automatic jobs (such as `seed`) are never selected.
    - A job is due if it has never succeeded (`None`) or `(now - last_success) >= interval`.
    - Missed intervals produce exactly one catch-up run (never replayed N times).
    """
    now_utc = require_utc_datetime(now, field_name="now")
    due: list[str] = []
    skipped: list[tuple[str, str]] = []

    for rule in schedule:
        if not rule.automatic or rule.interval is None:
            skipped.append((rule.job_name, "manual_only"))
            continue

        last_ok = last_success_by_job.get(rule.job_name)
        if last_ok is None:
            due.append(rule.job_name)
            continue

        last_ok_utc = require_utc_datetime(last_ok, field_name=f"last_success[{rule.job_name}]")
        elapsed = now_utc - last_ok_utc
        if elapsed >= rule.interval:
            due.append(rule.job_name)
        else:
            remaining_min = max(0.0, (rule.interval - elapsed).total_seconds() / 60.0)
            skipped.append((rule.job_name, f"not_due ({remaining_min:.1f}m remaining)"))

    return ScheduleEvaluation(due_jobs=tuple(due), skipped_jobs=tuple(skipped))


async def get_last_successful_ingestion_times(
    session: AsyncSession,
) -> dict[str, datetime]:
    """Return the latest successful execution timestamp per job from `ingestion_runs`.

    Only `status = 'success'` resets a job's schedule timer; failed or partial runs
    do not postpone the next due execution.
    """
    stmt = (
        select(
            IngestionRun.job_name,
            func.max(func.coalesce(IngestionRun.finished_at, IngestionRun.started_at)),
        )
        .where(IngestionRun.status == "success")
        .group_by(IngestionRun.job_name)
    )
    rows = (await session.execute(stmt)).all()
    result: dict[str, datetime] = {}
    for job_name, ts in rows:
        if ts is not None:
            result[str(job_name)] = require_utc_datetime(ts, field_name=f"ingestion_runs[{job_name}]")
    return result
