from typing import Any
import uuid
from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.provenance import IngestionRun, RawApiResponse


async def start_ingestion_run(
    session: AsyncSession,
    *,
    job_name: str,
    source: str,
) -> IngestionRun:
    """Create a new running IngestionRun provenance record."""
    run = IngestionRun(job_name=job_name, source=source, status="running")
    session.add(run)
    await session.flush()
    return run


async def finish_ingestion_run(
    session: AsyncSession,
    run_id: uuid.UUID,
    *,
    status: str,
    records_written: int = 0,
    error_message: str | None = None,
) -> None:
    """Finalize an IngestionRun with terminal status and write count."""
    stmt = (
        update(IngestionRun)
        .where(IngestionRun.id == run_id)
        .values(
            status=status,
            finished_at=func.now(),
            records_written=records_written,
            error_message=error_message,
        )
    )
    await session.execute(stmt)


async def record_raw_api_response(
    session: AsyncSession,
    *,
    source: str,
    endpoint: str,
    payload: Any,
    http_status: int,
    ingestion_run_id: uuid.UUID | None = None,
    request_params: dict[str, Any] | None = None,
) -> RawApiResponse:
    """Store an immutable raw provider payload linked to an ingestion run."""
    record = RawApiResponse(
        ingestion_run_id=ingestion_run_id,
        source=source,
        endpoint=endpoint,
        request_params=request_params or {},
        payload=payload,
        http_status=http_status,
    )
    session.add(record)
    await session.flush()
    return record
