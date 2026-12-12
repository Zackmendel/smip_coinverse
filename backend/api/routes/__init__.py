from backend.api.routes.assets import router as assets_router
from backend.api.routes.coverage import router as coverage_router
from backend.api.routes.health import router as health_router
from backend.api.routes.intelligence import router as intelligence_router
from backend.api.routes.market import router as market_router
from backend.api.routes.news import router as news_router
from backend.api.routes.pools import router as pools_router
from backend.api.routes.reports import router as reports_router

__all__ = [
    "health_router",
    "market_router",
    "assets_router",
    "coverage_router",
    "pools_router",
    "intelligence_router",
    "news_router",
    "reports_router",
]
