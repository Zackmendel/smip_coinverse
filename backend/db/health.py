import asyncio
import logging
import time
from dataclasses import dataclass
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DatabaseHealthResult:
    ok: bool
    latency_ms: float
    detail: str


async def check_database_health(engine: AsyncEngine) -> DatabaseHealthResult:
    """Verify PostgreSQL connectivity via a lightweight SELECT 1 probe.

    Logs diagnostic details server-side and returns a generic message on failure
    so credentials or raw SQL errors are never exposed to callers.
    """
    start = time.perf_counter()
    try:
        async with engine.connect() as conn:
            result = await conn.execute(text("SELECT 1"))
            value = result.scalar_one()
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        if value == 1:
            return DatabaseHealthResult(ok=True, latency_ms=elapsed_ms, detail="connected")
        return DatabaseHealthResult(ok=False, latency_ms=elapsed_ms, detail="unexpected health check response")
    except Exception:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        logger.exception("PostgreSQL health check failed")
        return DatabaseHealthResult(ok=False, latency_ms=elapsed_ms, detail="database unavailable")


async def wait_for_database_ready(
    engine: AsyncEngine,
    *,
    timeout_seconds: float = 0.0,
    poll_interval_seconds: float = 2.0,
) -> tuple[DatabaseHealthResult, int]:
    """Wait up to `timeout_seconds` for PostgreSQL to accept `SELECT 1`.

    - Returns immediately on attempt 1 when PostgreSQL is already reachable.
    - When `timeout_seconds <= 0`, performs a single check with no retry delay.
    - Never waits indefinitely and never suppresses failures: returns a bounded
      timeout diagnostic when PostgreSQL does not become ready in time.
    - Propagates `asyncio.CancelledError` / `KeyboardInterrupt` immediately.
    """
    if timeout_seconds < 0:
        raise ValueError("timeout_seconds must be >= 0")
    if poll_interval_seconds <= 0:
        raise ValueError("poll_interval_seconds must be > 0")

    deadline = time.monotonic() + timeout_seconds
    attempts = 0

    while True:
        attempts += 1
        health = await check_database_health(engine)
        if health.ok:
            return health, attempts

        remaining = deadline - time.monotonic()
        if timeout_seconds <= 0 or remaining <= 0:
            if attempts > 1:
                return (
                    DatabaseHealthResult(
                        ok=False,
                        latency_ms=health.latency_ms,
                        detail=(
                            f"{health.detail} (not ready after {timeout_seconds:.1f}s "
                            f"and {attempts} attempts)"
                        ),
                    ),
                    attempts,
                )
            return health, attempts

        await asyncio.sleep(min(poll_interval_seconds, remaining))
