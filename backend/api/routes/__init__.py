from backend.api.routes.admin_users import router as admin_users_router
from backend.api.routes.assets import router as assets_router
from backend.api.routes.auth import router as auth_router
from backend.api.routes.coverage import router as coverage_router
from backend.api.routes.editorial import router as editorial_router
from backend.api.routes.health import router as health_router
from backend.api.routes.intelligence import router as intelligence_router
from backend.api.routes.market import router as market_router
from backend.api.routes.news import router as news_router
from backend.api.routes.onchain import router as onchain_router
from backend.api.routes.pools import router as pools_router
from backend.api.routes.reports import router as reports_router
from backend.api.routes.sentiment import router as sentiment_router
from backend.api.routes.workspace import router as workspace_router

__all__ = [
    "health_router",
    "admin_users_router",
    "auth_router",
    "market_router",
    "assets_router",
    "coverage_router",
    "editorial_router",
    "pools_router",
    "intelligence_router",
    "news_router",
    "onchain_router",
    "reports_router",
    "sentiment_router",
    "workspace_router",
]
