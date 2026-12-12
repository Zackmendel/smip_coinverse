"""PostgreSQL session-level advisory locking and ownership-based stale-run recovery."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import uuid
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.models.provenance import IngestionRun, PipelineRun, ReportTriggerClaim

logger = logging.getLogger(__name__)

# Stable 64-bit signed PostgreSQL advisory lock key for SMIP Phase 5.1 pipeline coordination.
# Hex 0x534D4950_00050001 encodes ASCII "SMIP" + milestone 5.1 (5999535284065140737).
PIPELINE_ADVISORY_LOCK_KEY: int = 0x534D4950_00050001

# Shared advisory lock key for pool-mutating ingestion jobs (`pool_monitoring`,
# `pools`, `pool_details`) so conflicting pool writes cannot overlap while
# unrelated jobs (`market`, `news`, `supply`, `holders`) remain unblocked.
POOL_INGESTION_ADVISORY_LOCK_KEY: int = 0x534D4950_00020102


@asynccontextmanager
async def acquire_pipeline_lock(
    engine: AsyncEngine,
    *,
    lock_key: int = PIPELINE_ADVISORY_LOCK_KEY,
) -> AsyncIterator[bool]:
    """Acquire a PostgreSQL session advisory lock and hold the same connection until exit.

    Uses `isolation_level="AUTOCOMMIT"` on the dedicated lock connection so lock state
    is never affected by rollbacks on worker sessions, and guarantees `pg_advisory_unlock`
    runs on the exact same PostgreSQL backend session in `finally`. If the process crashes
    abruptly, PostgreSQL automatically releases the session lock on disconnect.
    """
    async with engine.connect() as conn:
        autocommit_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        acquired = bool(
            (
                await autocommit_conn.execute(
                    text("SELECT pg_try_advisory_lock(:key)"),
                    {"key": lock_key},
                )
            ).scalar_one()
        )
        try:
            yield acquired
        finally:
            if acquired:
                try:
                    await autocommit_conn.execute(
                        text("SELECT pg_advisory_unlock(:key)"),
                        {"key": lock_key},
                    )
                except BaseException:
                    # If the connection dropped or the task was cancelled mid-unlock,
                    # invalidate the pooled connection so a session holding the advisory
                    # lock is never returned to the pool (closing it releases the lock).
                    try:
                        await conn.invalidate()
                    except BaseException:
                        pass
                    logger.warning(
                        "Unable to explicitly unlock advisory lock %s; invalidated connection.",
                        lock_key,
                    )


@asynccontextmanager
async def acquire_pool_ingestion_lock(
    session_factory: async_sessionmaker[AsyncSession] | None,
    *,
    engine: AsyncEngine | None = None,
    lock_key: int = POOL_INGESTION_ADVISORY_LOCK_KEY,
) -> AsyncIterator[bool]:
    """Acquire the shared pool-ingestion advisory lock when a PostgreSQL AsyncEngine is available.

    In offline unit tests with mock session factories (no AsyncEngine bound), yields True
    without requiring a live database connection.
    """
    resolved_engine = engine
    if resolved_engine is None and session_factory is not None:
        kw = getattr(session_factory, "kw", None)
        if isinstance(kw, dict):
            bound = kw.get("bind")
            if isinstance(bound, AsyncEngine):
                resolved_engine = bound
    if resolved_engine is None:
        yield True
        return
    async with acquire_pipeline_lock(resolved_engine, lock_key=lock_key) as acquired:
        yield acquired


def _extract_owned_ingestion_run_ids(metadata_json: object) -> list[uuid.UUID]:
    """Extract valid ingestion_run UUIDs recorded as owned by a pipeline_runs row."""
    if not isinstance(metadata_json, dict):
        return []
    raw_ids = metadata_json.get("ingestion_run_ids")
    if not isinstance(raw_ids, list):
        return []
    parsed: list[uuid.UUID] = []
    for raw in raw_ids:
        try:
            parsed.append(raw if isinstance(raw, uuid.UUID) else uuid.UUID(str(raw)))
        except (ValueError, TypeError):
            continue
    return parsed


async def recover_stale_running_runs(
    session: AsyncSession,
    *,
    pipeline_name: str,
    exclude_pipeline_run_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> tuple[int, int]:
    """Mark orphaned `running` pipeline runs and their owned `running` ingestion runs as `failed`.

    MUST ONLY be called after the global pipeline advisory lock has been acquired.
    Because no other pipeline instance can legitimately be running while the global
    lock is held, any remaining `pipeline_runs` row with `status = 'running'` for
    this `pipeline_name` (excluding the current run) is an orphaned crash record.

    Safety guarantee for manual ingestion jobs:
    Only `ingestion_runs` whose UUIDs were explicitly correlated in an orphaned
    `pipeline_runs.metadata_json["ingestion_run_ids"]` AND whose status is still
    `'running'` are marked `'failed'`. Independently initiated manual ingestion
    runs (regardless of age) and already-completed runs are NEVER modified.
    """
    now_utc = now or datetime.now(timezone.utc)
    orphan_query = select(PipelineRun.id, PipelineRun.metadata_json).where(
        PipelineRun.pipeline_name == pipeline_name,
        PipelineRun.status == "running",
    )
    if exclude_pipeline_run_id is not None:
        orphan_query = orphan_query.where(PipelineRun.id != exclude_pipeline_run_id)

    orphan_rows = (await session.execute(orphan_query)).all()
    if not orphan_rows:
        return 0, 0

    orphan_pipeline_ids = [row[0] for row in orphan_rows]
    owned_ingestion_ids: list[uuid.UUID] = []
    for _, meta in orphan_rows:
        owned_ingestion_ids.extend(_extract_owned_ingestion_run_ids(meta))

    pipeline_res = await session.execute(
        update(PipelineRun)
        .where(
            PipelineRun.id.in_(orphan_pipeline_ids),
            PipelineRun.status == "running",
        )
        .values(
            status="failed",
            completed_at=now_utc,
            error_summary=(
                "Recovered stale running pipeline record after previous execution "
                "terminated unexpectedly."
            ),
        )
    )
    recovered_pipelines = int(pipeline_res.rowcount or 0)

    recovered_ingestions = 0
    if owned_ingestion_ids:
        ingestion_res = await session.execute(
            update(IngestionRun)
            .where(
                IngestionRun.id.in_(owned_ingestion_ids),
                IngestionRun.status == "running",
            )
            .values(
                status="failed",
                finished_at=now_utc,
                error_message=(
                    "Recovered orphaned pipeline-owned ingestion run after parent "
                    "pipeline execution terminated unexpectedly."
                ),
            )
        )
        recovered_ingestions = int(ingestion_res.rowcount or 0)

    # Also release any abandoned automated report claims owned by the orphaned pipeline runs
    # so they are marked failed and eligible for controlled retry rather than permanently stuck.
    await session.execute(
        update(ReportTriggerClaim)
        .where(
            ReportTriggerClaim.pipeline_run_id.in_(orphan_pipeline_ids),
            ReportTriggerClaim.status == "claimed",
        )
        .values(
            status="failed",
            next_retry_after=now_utc,
            error_message=(
                "Recovered abandoned report trigger claim after parent pipeline "
                "execution terminated unexpectedly."
            ),
        )
    )

    return recovered_pipelines, recovered_ingestions
