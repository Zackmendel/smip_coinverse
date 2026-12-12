"""Registry of manual Step 2.3 ingestion jobs."""

from backend.ingestion.jobs.holders import run_holders_job
from backend.ingestion.jobs.market import run_market_job
from backend.ingestion.jobs.news import run_news_job
from backend.ingestion.jobs.pool_details import run_pool_details_job
from backend.ingestion.jobs.pool_discovery import run_pool_discovery_job
from backend.ingestion.jobs.pool_monitoring import run_pool_monitoring_job
from backend.ingestion.jobs.pools import run_pools_job
from backend.ingestion.jobs.registry import ensure_watchlist_registry, run_seed_job
from backend.ingestion.jobs.supply import run_supply_job
from backend.ingestion.runner import JobCallable

# Maps CLI job name -> (source, job_fn)
JOB_REGISTRY: dict[str, tuple[str, JobCallable]] = {
    "seed": ("seed", run_seed_job),
    "supply": ("solana_rpc", run_supply_job),
    "market": ("coingecko", run_market_job),
    "pools": ("onchain", run_pools_job),
    "pool_discovery": ("onchain", run_pool_discovery_job),
    "pool_monitoring": ("onchain", run_pool_monitoring_job),
    "pool_details": ("onchain", run_pool_details_job),
    "news": ("coingecko", run_news_job),
    "holders": ("onchain", run_holders_job),
}

# Core verified jobs executed by `--job all` (keeps credit usage conservative;
# `pool_details` and `holders` remain individually runnable on demand).
ALL_JOBS_ORDER: tuple[str, ...] = ("seed", "supply", "market", "pools", "news")

__all__ = [
    "ALL_JOBS_ORDER",
    "JOB_REGISTRY",
    "ensure_watchlist_registry",
    "run_seed_job",
    "run_supply_job",
    "run_market_job",
    "run_pools_job",
    "run_pool_discovery_job",
    "run_pool_monitoring_job",
    "run_pool_details_job",
    "run_news_job",
    "run_holders_job",
]
