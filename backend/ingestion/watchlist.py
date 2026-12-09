"""Declarative watchlist configuration schema and loader (config-only, no DB writes)."""

import json
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_WATCHLIST_PATH = Path("database/seeds/watchlist.json")


class WatchlistAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mint_address: str = Field(min_length=32, max_length=64)
    coingecko_id: str | None = None
    symbol: str = Field(min_length=1)
    name: str = Field(min_length=1)
    decimals: int | None = Field(default=None, ge=0, le=18)
    is_active: bool = True
    is_wrapped_native: bool = False
    supply_semantics: Literal["spl_mint", "wrapped_mint_only"] = "spl_mint"
    supply_note: str | None = None
    evidence: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_wrapped_supply_semantics(self) -> "WatchlistAsset":
        if self.is_wrapped_native and self.supply_semantics != "wrapped_mint_only":
            raise ValueError(
                f"Wrapped native asset {self.symbol} ({self.mint_address}) must use "
                "supply_semantics='wrapped_mint_only'."
            )
        return self


class WatchlistPool(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pool_address: str = Field(min_length=32, max_length=64)
    dex_slug: str = Field(min_length=1)
    dex_name: str = Field(min_length=1)
    network: str = "solana"
    name: str = Field(min_length=1)
    base_mint: str = Field(min_length=32, max_length=64)
    quote_mint: str = Field(min_length=32, max_length=64)
    evidence: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_distinct_mints(self) -> "WatchlistPool":
        if self.base_mint == self.quote_mint:
            raise ValueError(f"Pool {self.pool_address} cannot have identical base_mint and quote_mint.")
        return self


class WatchlistConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(ge=1)
    network: str = "solana"
    notes: str | None = None
    assets: list[WatchlistAsset]
    pools: list[WatchlistPool] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_referential_integrity(self) -> "WatchlistConfig":
        seen_mints: set[str] = set()
        seen_cg_ids: set[str] = set()
        for asset in self.assets:
            if asset.mint_address in seen_mints:
                raise ValueError(f"Duplicate mint_address in watchlist: {asset.mint_address}")
            seen_mints.add(asset.mint_address)
            if asset.coingecko_id is not None:
                if asset.coingecko_id in seen_cg_ids:
                    raise ValueError(f"Duplicate coingecko_id in watchlist: {asset.coingecko_id}")
                seen_cg_ids.add(asset.coingecko_id)

        seen_pools: set[str] = set()
        for pool in self.pools:
            if pool.pool_address in seen_pools:
                raise ValueError(f"Duplicate pool_address in watchlist: {pool.pool_address}")
            seen_pools.add(pool.pool_address)
            if pool.base_mint not in seen_mints:
                raise ValueError(f"Pool {pool.pool_address} references unknown base_mint: {pool.base_mint}")
            if pool.quote_mint not in seen_mints:
                raise ValueError(f"Pool {pool.pool_address} references unknown quote_mint: {pool.quote_mint}")

        return self


def load_watchlist(path: Path = DEFAULT_WATCHLIST_PATH) -> WatchlistConfig:
    """Load and validate a declarative watchlist JSON file without performing DB writes."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    return WatchlistConfig.model_validate(raw)
