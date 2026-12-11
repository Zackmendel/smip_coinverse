"""Manual ingestion job runner with run-lifecycle and raw-response durability guarantees.

Core guarantees:
1. Every job creates an `ingestion_runs` row with status `'running'` and commits
   it before doing work.
2. `persist_raw_response()` commits the `raw_api_responses` row in its own
   transaction BEFORE normalized records are written. If normalization or
   normalized persistence fails later, the raw response remains preserved.
3. Every handled failure finalizes `ingestion_runs` as `'partial'` (if at least
   one record was written) or `'failed'` (if zero records were written) — never
   leaving runs permanently stuck in `'running'`.
4. Error messages and request parameters are sanitized so URLs with query
   secrets or sensitive keys are never persisted or printed.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Any
import uuid

from backend.config import mask_url
from backend.ingestion.context import IngestionContext
from backend.ingestion.serialization import to_jsonb_safe
from backend.repositories.provenance import (
    finish_ingestion_run,
    record_raw_api_response,
    start_ingestion_run,
)

_URL_PATTERN = re.compile(r"https?://[^\s'\"<>]+")
_SENSITIVE_PARAM_KEYS = frozenset(
    {"api_key", "apikey", "key", "token", "secret", "password", "authorization", "x-cg-pro-api-key"}
)


def sanitize_text(message: str, *, max_length: int = 1000) -> str:
    """Mask any URLs (stripping query params/credentials) and truncate diagnostic text."""
    masked = _URL_PATTERN.sub(lambda m: mask_url(m.group(0)), message)
    if len(masked) > max_length:
        return masked[: max_length - 3] + "..."
    return masked


def sanitize_request_params(params: dict[str, Any] | None) -> dict[str, Any]:
    """Strip any potentially secret keys from logged request parameters."""
    if not params:
        return {}
    clean: dict[str, Any] = {}
    for k, v in params.items():
        if str(k).lower() in _SENSITIVE_PARAM_KEYS:
            clean[str(k)] = "***"
        else:
            clean[str(k)] = v
    return to_jsonb_safe(clean)


def utc_now() -> datetime:
    """Capture a single UTC-aware fetch timestamp."""
    return datetime.now(timezone.utc)


@dataclass(frozen=True, slots=True)
class JobExecutionSummary:
    job_name: str
    source: str
    run_id: uuid.UUID
    status: str
    records_written: int
    requests_made: int
    errors: tuple[str, ...] = ()


class JobRunHandle:
    """Execution handle passed to each ingestion job."""

    def __init__(self, ctx: IngestionContext, *, run_id: uuid.UUID, source: str) -> None:
        self._ctx = ctx
        self.run_id = run_id
        self.source = source
        self.records_written: int = 0
        self.requests_made: int = 0
        self.errors: list[str] = []

    def record_error(self, message: str) -> None:
        self.errors.append(sanitize_text(message))

    async def persist_raw_response(
        self,
        *,
        endpoint: str,
        payload: Any,
        http_status: int = 200,
        request_params: dict[str, Any] | None = None,
        source: str | None = None,
    ) -> int:
        """Persist a precision-preserving JSONB raw response in its own committed transaction.

        Returns the generated `raw_api_responses.id` so normalized records can
        reference it immediately, and guarantees the raw payload is preserved
        even if downstream normalization or normalized upserts fail.
        """
        safe_payload = to_jsonb_safe(payload)
        safe_params = sanitize_request_params(request_params)
        async with self._ctx.session_factory() as session:
            raw = await record_raw_api_response(
                session,
                ingestion_run_id=self.run_id,
                source=source or self.source,
                endpoint=endpoint,
                request_params=safe_params,
                payload=safe_payload,
                http_status=http_status,
            )
            await session.commit()
            return raw.id


JobCallable = Callable[[IngestionContext, JobRunHandle], Awaitable[None]]


async def run_ingestion_job(
    ctx: IngestionContext,
    *,
    job_name: str,
    source: str,
    job_fn: JobCallable,
    on_run_started: Callable[[uuid.UUID], Awaitable[None]] | None = None,
) -> JobExecutionSummary:
    """Execute a single ingestion job with guaranteed IngestionRun lifecycle tracking."""
    async with ctx.session_factory() as session:
        run = await start_ingestion_run(session, job_name=job_name, source=source)
        run_id = run.id
        await session.commit()

    if on_run_started is not None:
        await on_run_started(run_id)

    handle = JobRunHandle(ctx, run_id=run_id, source=source)

    try:
        await job_fn(ctx, handle)
    except (KeyboardInterrupt, asyncio.CancelledError):
        async with ctx.session_factory() as session:
            await finish_ingestion_run(
                session,
                run_id,
                status="failed",
                records_written=handle.records_written,
                error_message="Ingestion job interrupted before completion.",
            )
            await session.commit()
        raise
    except Exception as exc:
        handle.record_error(f"{type(exc).__name__}: {exc}")

    if not handle.errors:
        terminal_status = "success"
        error_message = None
    elif handle.records_written > 0:
        terminal_status = "partial"
        error_message = sanitize_text("; ".join(handle.errors))
    else:
        terminal_status = "failed"
        error_message = sanitize_text("; ".join(handle.errors))

    async with ctx.session_factory() as session:
        await finish_ingestion_run(
            session,
            run_id,
            status=terminal_status,
            records_written=handle.records_written,
            error_message=error_message,
        )
        await session.commit()

    return JobExecutionSummary(
        job_name=job_name,
        source=source,
        run_id=run_id,
        status=terminal_status,
        records_written=handle.records_written,
        requests_made=handle.requests_made,
        errors=tuple(handle.errors),
    )
