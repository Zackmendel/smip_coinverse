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
