"""FastAPI application factory for SMIP REST API.

Local dev server (loopback-only):
    uv run uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload

TODO(security): Step 3.3 adds local/trusted-network report review endpoints
(`POST /api/v1/reports/{report_id}/...`) using a temporary client-supplied
`reviewer` field. Do NOT expose this API publicly until full authentication
(e.g., Supabase Auth JWT verification), RBAC reviewer roles, CSRF protection,
and rate limiting are implemented.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.api.routes import (
    admin_users_router,
    assets_router,
    auth_router,
    coverage_router,
    editorial_router,
    health_router,
    intelligence_router,
    market_router,
    news_router,
    onchain_router,
    pools_router,
    reports_router,
    sentiment_router,
    workspace_router,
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
        app.state.settings = cfg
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
    app.state.settings = cfg

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Accept", "Content-Type", "X-CSRF-Token"],
    )

    @app.middleware("http")
    async def security_and_cache_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if (
            request.method != "GET"
            or request.url.path.startswith("/api/v1/auth/")
            or request.url.path.startswith("/api/v1/admin/")
            or request.url.path.startswith("/api/v1/workspace/")
        ):
            response.headers["Cache-Control"] = "no-store"
        elif request.url.path.startswith("/api/v1/") and response.status_code == 200:
            response.headers.setdefault("Cache-Control", "public, max-age=30, stale-while-revalidate=60")
        return response

    @app.exception_handler(Exception)
    async def generic_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error while serving %s", request.url.path)
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(admin_users_router)
    app.include_router(market_router)
    app.include_router(assets_router)
    app.include_router(coverage_router)
    app.include_router(editorial_router)
    app.include_router(pools_router)
    app.include_router(intelligence_router)
    app.include_router(news_router)
    app.include_router(onchain_router)
    app.include_router(reports_router)
    app.include_router(sentiment_router)
    app.include_router(workspace_router)

    return app


app = create_app()
