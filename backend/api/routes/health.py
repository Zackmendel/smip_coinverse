"""Health check endpoint."""

from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.api.deps import get_engine
from backend.api.schemas import HealthResponse
from backend.db.health import check_database_health

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse, summary="Application and PostgreSQL health check")
async def health_check(
    response: Response,
    engine: AsyncEngine = Depends(get_engine),
) -> HealthResponse:
    response.headers["Cache-Control"] = "no-store"
    result = await check_database_health(engine)
    if not result.ok:
        response.status_code = 503
        return HealthResponse(
            status="degraded",
            database=result.detail,
            latency_ms=result.latency_ms,
            timestamp=datetime.now(timezone.utc),
        )
    return HealthResponse(
        status="ok",
        database=result.detail,
        latency_ms=result.latency_ms,
        timestamp=datetime.now(timezone.utc),
    )
