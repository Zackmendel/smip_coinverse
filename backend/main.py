"""FastAPI application factory for SMIP read-only REST API.

Local dev server (loopback-only):
    uv run uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload

TODO(security): Step 3.1 exposes public-good read-only GET endpoints only.
Add API authentication (e.g., Supabase Auth JWT verification) and rate limiting
before introducing user-scoped or mutating endpoints in later steps.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.api.routes import (
    assets_router,
    health_router,
    intelligence_router,
    market_router,
    news_router,
    pools_router,
    reports_router,
)
from backend.config import DatabaseSettings, get_database_settings
from backend.db.session import create_engine_from_settings, create_session_factory

logger = logging.getLogger(__name__)


def create_app(
    *,
    engine: AsyncEngine | None = None,
    settings: DatabaseSettings | None = None,
) -> FastAPI:
    """Create and configure the SMIP FastAPI application."""
    cfg = settings or get_database_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owns_engine = engine is None
        active_engine = engine or create_engine_from_settings(cfg)
        app.state.engine = active_engine
        app.state.session_factory = create_session_factory(active_engine)
        try:
            yield
        finally:
            if owns_engine:
                await active_engine.dispose()

    app = FastAPI(
        title="SMIP — Solana Market Intelligence Platform API",
        version="0.1.0",
        description=(
            "Read-only REST API exposing validated Solana market snapshots, DEX pool metrics, "
            "OHLCV candles, pool trades, deterministic intelligence events, and crypto news "
            "persisted in PostgreSQL."
        ),
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "OPTIONS"],
        allow_headers=["Accept", "Content-Type"],
    )

    @app.middleware("http")
    async def security_and_cache_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if request.url.path.startswith("/api/v1/") and response.status_code == 200:
            response.headers.setdefault("Cache-Control", "public, max-age=30, stale-while-revalidate=60")
        return response

    @app.exception_handler(Exception)
    async def generic_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error while serving %s", request.url.path)
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    app.include_router(health_router)
    app.include_router(market_router)
    app.include_router(assets_router)
    app.include_router(pools_router)
    app.include_router(intelligence_router)
    app.include_router(news_router)
    app.include_router(reports_router)

    return app


app = create_app()
