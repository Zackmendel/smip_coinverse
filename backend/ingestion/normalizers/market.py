"""Pure normalizers for CoinGecko aggregated token market snapshots.

Strict provenance separation:
Outputs from these normalizers target ONLY `token_market_snapshots`
(`aggregated_*` columns) and must never be conflated with pool-specific
DEX prices or volumes in `pool_snapshots`.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
import uuid

from backend.ingestion.normalizers.coercions import (
    require_non_empty_str,
    to_decimal,
    unwrap_model,
)
from backend.ingestion.normalizers.errors import NormalizationError
from backend.ingestion.timestamps import floor_utc_minute, parse_utc_timestamp


@dataclass(frozen=True, slots=True)
class NormalizedTokenMarketSnapshot:
    """Normalized aggregated token-level market snapshot."""

    asset_id: uuid.UUID | None
    mint_address: str | None
    coingecko_id: str | None
    aggregated_price_usd: Decimal | None
    aggregated_market_cap_usd: Decimal | None
    aggregated_fdv_usd: Decimal | None
    aggregated_volume_24h_usd: Decimal | None
    price_change_24h_pct: Decimal | None
    source: str
    observed_at: datetime

    def to_repository_kwargs(
        self,
        *,
        asset_id: uuid.UUID | None = None,
        ingestion_run_id: uuid.UUID | None = None,
        raw_api_response_id: int | None = None,
    ) -> dict[str, Any]:
        resolved_asset_id = asset_id or self.asset_id
        if resolved_asset_id is None:
            raise ValueError("asset_id is required to build repository kwargs")
        return {
            "asset_id": resolved_asset_id,
            "ingestion_run_id": ingestion_run_id,
            "raw_api_response_id": raw_api_response_id,
            "aggregated_price_usd": self.aggregated_price_usd,
            "aggregated_market_cap_usd": self.aggregated_market_cap_usd,
            "aggregated_fdv_usd": self.aggregated_fdv_usd,
            "aggregated_volume_24h_usd": self.aggregated_volume_24h_usd,
            "price_change_24h_pct": self.price_change_24h_pct,
            "source": self.source,
            "observed_at": self.observed_at,
        }


def normalize_coingecko_simple_token_price(
    payload: Any,
    *,
    fetch_started_at: datetime,
    mint_to_asset_id: dict[str, uuid.UUID] | None = None,
    vs_currency: str = "usd",
    source: str = "coingecko",
) -> list[NormalizedTokenMarketSnapshot]:
    """Normalize `CoinGeckoProvider.get_simple_token_price` response.

    `simple/token_price/solana` does not return a provider observation timestamp
    in the current method signature, so `observed_at` is derived once via
    `floor_utc_minute(fetch_started_at)` and reused across every record from
    this response. Missing market_cap / fdv / volume / change fields remain None.
    """
    data = unwrap_model(payload)
    try:
        observed_at = floor_utc_minute(fetch_started_at)
    except ValueError as exc:
        raise NormalizationError(str(exc), record_ref="simple_token_price", field="fetch_started_at") from exc

    if not isinstance(data, dict):
        raise NormalizationError("expected dict or SimplePriceResponse", record_ref="simple_token_price", field="payload")

    prices_map = data.get("prices") if "prices" in data else data
    if not isinstance(prices_map, dict):
        raise NormalizationError("expected mapping of mint_address -> price dict", record_ref="simple_token_price", field="prices")

    lookup = mint_to_asset_id or {}
    results: list[NormalizedTokenMarketSnapshot] = []
    for mint, quotes in prices_map.items():
        mint_str = require_non_empty_str(mint, record_ref=f"simple_token_price:{mint}", field="mint_address")
        ref = f"simple_token_price:{mint_str}"
        if not isinstance(quotes, dict):
            raise NormalizationError("expected quote dict for mint", record_ref=ref, field="quotes")

        price_usd = to_decimal(quotes.get(vs_currency), record_ref=ref, field=vs_currency, required=True)
        results.append(
            NormalizedTokenMarketSnapshot(
                asset_id=lookup.get(mint_str),
                mint_address=mint_str,
                coingecko_id=None,
                aggregated_price_usd=price_usd,
                aggregated_market_cap_usd=None,
                aggregated_fdv_usd=None,
                aggregated_volume_24h_usd=None,
                price_change_24h_pct=None,
                source=source,
                observed_at=observed_at,
            )
        )
    return results


def normalize_coingecko_coin_markets(
    items: Any,
    *,
    fetch_started_at: datetime | None = None,
    coingecko_id_to_asset_id: dict[str, uuid.UUID] | None = None,
    source: str = "coingecko",
) -> list[NormalizedTokenMarketSnapshot]:
    """Normalize `CoinGeckoProvider.get_coin_markets` items into aggregated market snapshots.

    Uses the provider's exact UTC `last_updated` timestamp when present; only
    falls back to `floor_utc_minute(fetch_started_at)` when `last_updated` is
    absent and `fetch_started_at` was explicitly provided.
    """
    if not isinstance(items, list):
        raise NormalizationError("expected list of CoinMarket items", record_ref="coin_markets", field="items")

    fallback_observed_at: datetime | None = None
    if fetch_started_at is not None:
        try:
            fallback_observed_at = floor_utc_minute(fetch_started_at)
        except ValueError as exc:
            raise NormalizationError(str(exc), record_ref="coin_markets", field="fetch_started_at") from exc

    lookup = coingecko_id_to_asset_id or {}
    results: list[NormalizedTokenMarketSnapshot] = []

    for idx, raw_item in enumerate(items):
        item = unwrap_model(raw_item)
        ref = f"coin_markets[{idx}]"
        if not isinstance(item, dict):
            raise NormalizationError("expected dict or CoinMarket model", record_ref=ref, field="item")

        cg_id = require_non_empty_str(item.get("id"), record_ref=ref, field="id")
        ref = f"coin_markets:{cg_id}"

        last_updated = item.get("last_updated")
        if last_updated is not None:
            try:
                observed_at = parse_utc_timestamp(last_updated, field_name="last_updated")
            except ValueError as exc:
                raise NormalizationError(str(exc), record_ref=ref, field="last_updated") from exc
        elif fallback_observed_at is not None:
            observed_at = fallback_observed_at
        else:
            raise NormalizationError(
                "missing provider 'last_updated' and no fallback fetch_started_at supplied",
                record_ref=ref,
                field="last_updated",
            )

        results.append(
            NormalizedTokenMarketSnapshot(
                asset_id=lookup.get(cg_id),
                mint_address=None,
                coingecko_id=cg_id,
                aggregated_price_usd=to_decimal(item.get("current_price"), record_ref=ref, field="current_price"),
                aggregated_market_cap_usd=to_decimal(item.get("market_cap"), record_ref=ref, field="market_cap"),
                aggregated_fdv_usd=to_decimal(
                    item.get("fully_diluted_valuation"), record_ref=ref, field="fully_diluted_valuation"
                ),
                aggregated_volume_24h_usd=to_decimal(item.get("total_volume"), record_ref=ref, field="total_volume"),
                price_change_24h_pct=to_decimal(
                    item.get("price_change_percentage_24h"), record_ref=ref, field="price_change_percentage_24h"
                ),
                source=source,
                observed_at=observed_at,
            )
        )

    return results
