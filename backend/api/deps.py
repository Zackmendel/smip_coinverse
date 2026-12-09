"""FastAPI dependency injection helpers for database sessions and UTC query validation."""

from collections.abc import AsyncIterator
from datetime import datetime
from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from backend.ingestion.timestamps import require_utc_datetime


def get_engine(request: Request) -> AsyncEngine:
    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        raise HTTPException(status_code=503, detail="Database engine not initialized")
    return engine


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database session factory not initialized")
    async with session_factory() as session:
        yield session


def validate_utc_query_datetime(value: datetime | None, *, param_name: str) -> datetime | None:
    if value is None:
        return None
    try:
        return require_utc_datetime(value, field_name=param_name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
