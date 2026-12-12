"""Shared execution context for manual ingestion jobs."""

from dataclasses import dataclass, field
from typing import Any
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.ingestion.rate_limit import ProviderPacer, default_provider_pacers
from backend.ingestion.watchlist import WatchlistConfig


@dataclass
class IngestionContext:
    """Dependencies shared across manual ingestion jobs.

    Provider attributes are typed loosely (`Any`) so both real provider
    instances and offline test doubles can be injected without modifying
    provider implementations.
    """

    session_factory: async_sessionmaker[AsyncSession]
    watchlist: WatchlistConfig
    coingecko: Any = None
    onchain: Any = None
    solana: Any = None
    pacers: dict[str, ProviderPacer] = field(default_factory=default_provider_pacers)
    pool_discovery_config: Any = None
    pool_lifecycle_policy: Any = None
    pool_monitoring_policy: Any = None

    def get_pacer(self, key: str) -> ProviderPacer:
        if key not in self.pacers:
            self.pacers[key] = ProviderPacer(max_concurrency=1, min_interval_seconds=0.5)
        return self.pacers[key]
