"""Conservative provider-level pacing for manual ingestion jobs.

Important distinction:
`ProviderPacer` governs job/bundle-level concurrency and pacing between calls
initiated by SMIP's ingestion layer. It does NOT override internal HTTP
concurrency inside an unmodified provider method (for example,
`OnchainProvider.gt_get_pool_details` executes three concurrent HTTP requests
internally, so pool-detail bundles are paced with `max_concurrency=1`).
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import time


class ProviderPacer:
    """Lightweight async concurrency semaphore + minimum-interval pacer."""

    def __init__(self, *, max_concurrency: int = 1, min_interval_seconds: float = 0.25) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        if min_interval_seconds < 0:
            raise ValueError("min_interval_seconds must be >= 0")
        self.max_concurrency = max_concurrency
        self.min_interval_seconds = min_interval_seconds
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._interval_lock = asyncio.Lock()
        self._last_started_monotonic: float | None = None

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        """Acquire a concurrency slot and enforce minimum interval pacing."""
        async with self._semaphore:
            if self.min_interval_seconds > 0:
                async with self._interval_lock:
                    now = time.monotonic()
                    if self._last_started_monotonic is not None:
                        elapsed = now - self._last_started_monotonic
                        remaining = self.min_interval_seconds - elapsed
                        if remaining > 0:
                            await asyncio.sleep(remaining)
                    self._last_started_monotonic = time.monotonic()
            yield


def default_provider_pacers() -> dict[str, ProviderPacer]:
    """Return conservative default pacers for each provider / bundle class."""
    return {
        "coingecko": ProviderPacer(max_concurrency=2, min_interval_seconds=0.5),
        "onchain": ProviderPacer(max_concurrency=2, min_interval_seconds=0.5),
        # gt_get_pool_details issues 3 concurrent HTTP calls internally -> 1 bundle at a time
        "onchain_pool_details": ProviderPacer(max_concurrency=1, min_interval_seconds=1.0),
        "solana_rpc": ProviderPacer(max_concurrency=2, min_interval_seconds=0.25),
    }
