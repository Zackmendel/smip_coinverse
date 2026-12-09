"""Pure normalizers for On-Chain / GeckoTerminal DEX, pool, snapshot, OHLCV, and trade data."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
import uuid

from backend.ingestion.normalizers.coercions import (
    optional_str,
    require_non_empty_str,
    strip_network_prefix,
    to_decimal,
    to_int,
    unwrap_model,
)
from backend.ingestion.normalizers.errors import NormalizationError
from backend.ingestion.timestamps import floor_utc_minute, parse_utc_timestamp

DEX_DISPLAY_NAMES: dict[str, str] = {
    "raydium": "Raydium",
    "raydium-clmm": "Raydium CLMM",
    "orca": "Orca",
    "meteora": "Meteora",
    "meteora-dlmm": "Meteora DLMM",
    "phoenix": "Phoenix",
    "lifinity": "Lifinity",
    "pump-fun": "Pump.fun",
}

ALLOWED_OHLCV_TIMEFRAMES: frozenset[str] = frozenset({"minute", "hour", "day"})
ALLOWED_TRADE_KINDS: frozenset[str] = frozenset({"buy", "sell"})


def _dex_display_name(slug: str) -> str:
    if slug in DEX_DISPLAY_NAMES:
        return DEX_DISPLAY_NAMES[slug]
    return slug.replace("-", " ").replace("_", " ").title()


@dataclass(frozen=True, slots=True)
class NormalizedDex:
    slug: str
    name: str


@dataclass(frozen=True, slots=True)
class NormalizedPool:
    pool_address: str
    dex_slug: str | None
    network: str
    name: str | None
    pool_fee_pct: Decimal | None
    pool_created_at: datetime | None


@dataclass(frozen=True, slots=True)
class NormalizedTokenPool:
    """Associates a constituent mint with a pool (`token_position`: 0=base, 1=quote)."""

    mint_address: str
    pool_address: str
    token_position: int


@dataclass(frozen=True, slots=True)
class NormalizedPoolSnapshot:
    pool_address: str
    pool_base_price_usd: Decimal | None
    pool_quote_price_usd: Decimal | None
    pool_liquidity_usd: Decimal | None
    pool_volume_24h_usd: Decimal | None
    pool_volume_1h_usd: Decimal | None
    pool_fdv_usd: Decimal | None
    pool_market_cap_usd: Decimal | None
    buys_24h: int | None
    sells_24h: int | None
    unique_traders_24h: int | None
    price_change_24h_pct: Decimal | None
    locked_liquidity_pct: Decimal | None
    source: str
    observed_at: datetime

    def to_repository_kwargs(
        self,
        *,
        pool_id: uuid.UUID,
        ingestion_run_id: uuid.UUID | None = None,
        raw_api_response_id: int | None = None,
    ) -> dict[str, Any]:
        return {
            "pool_id": pool_id,
            "ingestion_run_id": ingestion_run_id,
            "raw_api_response_id": raw_api_response_id,
            "pool_base_price_usd": self.pool_base_price_usd,
            "pool_quote_price_usd": self.pool_quote_price_usd,
            "pool_liquidity_usd": self.pool_liquidity_usd,
            "pool_volume_24h_usd": self.pool_volume_24h_usd,
            "pool_volume_1h_usd": self.pool_volume_1h_usd,
            "pool_fdv_usd": self.pool_fdv_usd,
            "pool_market_cap_usd": self.pool_market_cap_usd,
            "buys_24h": self.buys_24h,
            "sells_24h": self.sells_24h,
            "unique_traders_24h": self.unique_traders_24h,
            "price_change_24h_pct": self.price_change_24h_pct,
            "locked_liquidity_pct": self.locked_liquidity_pct,
            "source": self.source,
            "observed_at": self.observed_at,
        }


@dataclass(frozen=True, slots=True)
class NormalizedPoolResource:
    dex: NormalizedDex | None
    pool: NormalizedPool
    token_pools: tuple[NormalizedTokenPool, ...]
    snapshot: NormalizedPoolSnapshot


@dataclass(frozen=True, slots=True)
class NormalizedOhlcvCandle:
    pool_address: str
    timeframe: str
    open_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    pool_volume_usd: Decimal
    source: str

    def to_repository_row(
        self,
        *,
        pool_id: uuid.UUID,
        ingestion_run_id: uuid.UUID | None = None,
        raw_api_response_id: int | None = None,
    ) -> dict[str, Any]:
        return {
            "pool_id": pool_id,
            "ingestion_run_id": ingestion_run_id,
            "raw_api_response_id": raw_api_response_id,
            "timeframe": self.timeframe,
            "open_time": self.open_time,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "pool_volume_usd": self.pool_volume_usd,
            "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class NormalizedPoolTrade:
    pool_address: str
    external_trade_id: str
    tx_hash: str
    block_number: int | None
    tx_from_address: str | None
    kind: str
    from_token_address: str | None
    to_token_address: str | None
    from_token_amount: Decimal | None
    to_token_amount: Decimal | None
    price_from_usd: Decimal | None
    price_to_usd: Decimal | None
    pool_volume_usd: Decimal | None
    is_anomalous: bool
    traded_at: datetime
    source: str

    def to_repository_row(
        self,
        *,
        pool_id: uuid.UUID,
        ingestion_run_id: uuid.UUID | None = None,
        raw_api_response_id: int | None = None,
    ) -> dict[str, Any]:
        return {
            "pool_id": pool_id,
            "ingestion_run_id": ingestion_run_id,
            "raw_api_response_id": raw_api_response_id,
            "external_trade_id": self.external_trade_id,
            "tx_hash": self.tx_hash,
            "block_number": self.block_number,
            "tx_from_address": self.tx_from_address,
            "kind": self.kind,
            "from_token_address": self.from_token_address,
            "to_token_address": self.to_token_address,
            "from_token_amount": self.from_token_amount,
            "to_token_amount": self.to_token_amount,
            "price_from_usd": self.price_from_usd,
            "price_to_usd": self.price_to_usd,
            "pool_volume_usd": self.pool_volume_usd,
            "is_anomalous": self.is_anomalous,
            "traded_at": self.traded_at,
            "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class NormalizedPoolDetailsBundle:
    pool_resource: NormalizedPoolResource
    candles: tuple[NormalizedOhlcvCandle, ...]
    trades: tuple[NormalizedPoolTrade, ...]


def _unwrap_onchain_data(payload: Any, *, record_ref: str) -> Any:
    """Unwrap OnchainResponse({'data': {'data': ...}}) or raw {'data': ...} envelopes."""
    obj = unwrap_model(payload)
    if not isinstance(obj, dict):
        raise NormalizationError("expected dict or OnchainResponse", record_ref=record_ref, field="payload")
    inner = obj.get("data")
    if isinstance(inner, dict) and "data" in inner:
        return inner["data"]
    return inner


def normalize_onchain_pool_resource(
    resource: Any,
    *,
    fetch_started_at: datetime,
    network: str = "solana",
    source: str = "onchain",
) -> NormalizedPoolResource:
    """Normalize a single GeckoTerminal/Onchain JSON:API pool resource."""
    obj = unwrap_model(resource)
    try:
        observed_at = floor_utc_minute(fetch_started_at)
    except ValueError as exc:
        raise NormalizationError(str(exc), record_ref="pool_resource", field="fetch_started_at") from exc

    if not isinstance(obj, dict):
        raise NormalizationError("expected pool resource dict", record_ref="pool_resource", field="resource")

    attrs = obj.get("attributes")
    if not isinstance(attrs, dict):
        raise NormalizationError("missing or invalid 'attributes' dict", record_ref="pool_resource", field="attributes")

    pool_address = require_non_empty_str(attrs.get("address"), record_ref="pool_resource", field="attributes.address")
    ref = f"pool:{pool_address}"

    pool_created_raw = attrs.get("pool_created_at")
    pool_created_at: datetime | None = None
    if pool_created_raw is not None:
        try:
            pool_created_at = parse_utc_timestamp(pool_created_raw, field_name="attributes.pool_created_at")
        except ValueError as exc:
            raise NormalizationError(str(exc), record_ref=ref, field="attributes.pool_created_at") from exc

    rels = obj.get("relationships") if isinstance(obj.get("relationships"), dict) else {}

    dex: NormalizedDex | None = None
    dex_slug: str | None = None
    dex_rel = rels.get("dex")
    if isinstance(dex_rel, dict) and isinstance(dex_rel.get("data"), dict) and dex_rel["data"].get("id"):
        dex_slug = require_non_empty_str(dex_rel["data"]["id"], record_ref=ref, field="relationships.dex.data.id")
        dex = NormalizedDex(slug=dex_slug, name=_dex_display_name(dex_slug))

    token_pools: list[NormalizedTokenPool] = []
    for rel_key, position in (("base_token", 0), ("quote_token", 1)):
        tok_rel = rels.get(rel_key)
        if isinstance(tok_rel, dict) and isinstance(tok_rel.get("data"), dict) and tok_rel["data"].get("id"):
            mint = strip_network_prefix(
                tok_rel["data"]["id"],
                network=network,
                record_ref=ref,
                field=f"relationships.{rel_key}.data.id",
            )
            token_pools.append(
                NormalizedTokenPool(mint_address=mint, pool_address=pool_address, token_position=position)
            )

    vol = attrs.get("volume_usd") if isinstance(attrs.get("volume_usd"), dict) else {}
    txns = attrs.get("transactions") if isinstance(attrs.get("transactions"), dict) else {}
    txns_h24 = txns.get("h24") if isinstance(txns.get("h24"), dict) else {}
    pct = attrs.get("price_change_percentage") if isinstance(attrs.get("price_change_percentage"), dict) else {}

    pool = NormalizedPool(
        pool_address=pool_address,
        dex_slug=dex_slug,
        network=network,
        name=optional_str(attrs.get("name"), record_ref=ref, field="attributes.name"),
        pool_fee_pct=to_decimal(attrs.get("pool_fee_percentage"), record_ref=ref, field="attributes.pool_fee_percentage"),
        pool_created_at=pool_created_at,
    )

    snapshot = NormalizedPoolSnapshot(
        pool_address=pool_address,
        pool_base_price_usd=to_decimal(attrs.get("base_token_price_usd"), record_ref=ref, field="attributes.base_token_price_usd"),
        pool_quote_price_usd=to_decimal(attrs.get("quote_token_price_usd"), record_ref=ref, field="attributes.quote_token_price_usd"),
        pool_liquidity_usd=to_decimal(attrs.get("reserve_in_usd"), record_ref=ref, field="attributes.reserve_in_usd"),
        pool_volume_24h_usd=to_decimal(vol.get("h24"), record_ref=ref, field="attributes.volume_usd.h24"),
        pool_volume_1h_usd=to_decimal(vol.get("h1"), record_ref=ref, field="attributes.volume_usd.h1"),
        pool_fdv_usd=to_decimal(attrs.get("fdv_usd"), record_ref=ref, field="attributes.fdv_usd"),
        pool_market_cap_usd=to_decimal(attrs.get("market_cap_usd"), record_ref=ref, field="attributes.market_cap_usd"),
        buys_24h=to_int(txns_h24.get("buys"), record_ref=ref, field="attributes.transactions.h24.buys"),
        sells_24h=to_int(txns_h24.get("sells"), record_ref=ref, field="attributes.transactions.h24.sells"),
        unique_traders_24h=to_int(
            txns_h24.get("unique_traders"), record_ref=ref, field="attributes.transactions.h24.unique_traders"
        ),
        price_change_24h_pct=to_decimal(pct.get("h24"), record_ref=ref, field="attributes.price_change_percentage.h24"),
        locked_liquidity_pct=to_decimal(
            attrs.get("locked_liquidity_percentage"), record_ref=ref, field="attributes.locked_liquidity_percentage"
        ),
        source=source,
        observed_at=observed_at,
    )

    return NormalizedPoolResource(
        dex=dex,
        pool=pool,
        token_pools=tuple(token_pools),
        snapshot=snapshot,
    )


def normalize_onchain_multi_pools(
    payload: Any,
    *,
    fetch_started_at: datetime,
    network: str = "solana",
    source: str = "onchain",
) -> list[NormalizedPoolResource]:
    """Normalize `OnchainProvider.gt_get_multi_pools` response using a single fetch_started_at."""
    # Validate fetch_started_at upfront once for the entire batch
    try:
        batch_observed_at = floor_utc_minute(fetch_started_at)
    except ValueError as exc:
        raise NormalizationError(str(exc), record_ref="multi_pools", field="fetch_started_at") from exc

    resources = _unwrap_onchain_data(payload, record_ref="multi_pools")
    if not isinstance(resources, list):
        raise NormalizationError("expected list of pool resources", record_ref="multi_pools", field="data")

    return [
        normalize_onchain_pool_resource(
            res,
            fetch_started_at=batch_observed_at,
            network=network,
            source=source,
        )
        for res in resources
    ]


def normalize_onchain_ohlcv(
    payload: Any,
    *,
    pool_address: str,
    timeframe: str,
    aggregate: int = 1,
    source: str = "onchain",
) -> list[NormalizedOhlcvCandle]:
    """Normalize GeckoTerminal/Onchain OHLCV candle payload.

    Enforces `timeframe in ('minute', 'hour', 'day')` and `aggregate == 1` to
    match the `ohlcv_candles` schema constraint (`UNIQUE (pool_id, timeframe, source, open_time)`).
    """
    pool_addr = require_non_empty_str(pool_address, record_ref="ohlcv", field="pool_address")
    ref_base = f"ohlcv:{pool_addr}"

    if timeframe not in ALLOWED_OHLCV_TIMEFRAMES:
        raise NormalizationError(
            f"unsupported timeframe {timeframe!r}; expected one of {sorted(ALLOWED_OHLCV_TIMEFRAMES)}",
            record_ref=ref_base,
            field="timeframe",
        )
    if aggregate != 1:
        raise NormalizationError(
            f"aggregate={aggregate!r} is not supported by ohlcv_candles schema; aggregate must be 1",
            record_ref=ref_base,
            field="aggregate",
        )

    inner = _unwrap_onchain_data(payload, record_ref=ref_base)
    if not isinstance(inner, dict) or not isinstance(inner.get("attributes"), dict):
        raise NormalizationError("missing or invalid 'attributes' object", record_ref=ref_base, field="attributes")

    ohlcv_list = inner["attributes"].get("ohlcv_list")
    if not isinstance(ohlcv_list, list):
        raise NormalizationError("missing or invalid 'ohlcv_list'", record_ref=ref_base, field="attributes.ohlcv_list")

    candles: list[NormalizedOhlcvCandle] = []
    for idx, entry in enumerate(ohlcv_list):
        ref = f"{ref_base}[{idx}]"
        if not isinstance(entry, list) or len(entry) != 6:
            raise NormalizationError("expected 6-element [ts, o, h, l, c, vol] candle", record_ref=ref, field="candle")

        raw_ts, raw_o, raw_h, raw_l, raw_c, raw_v = entry
        ts_int = to_int(raw_ts, record_ref=ref, field="open_time", required=True)
        assert ts_int is not None
        try:
            open_time = parse_utc_timestamp(ts_int, field_name="open_time")
        except ValueError as exc:
            raise NormalizationError(str(exc), record_ref=ref, field="open_time") from exc

        o = to_decimal(raw_o, record_ref=ref, field="open", required=True)
        h = to_decimal(raw_h, record_ref=ref, field="high", required=True)
        l = to_decimal(raw_l, record_ref=ref, field="low", required=True)
        c = to_decimal(raw_c, record_ref=ref, field="close", required=True)
        v = to_decimal(raw_v, record_ref=ref, field="pool_volume_usd", required=True)
        assert o is not None and h is not None and l is not None and c is not None and v is not None

        candles.append(
            NormalizedOhlcvCandle(
                pool_address=pool_addr,
                timeframe=timeframe,
                open_time=open_time,
                open=o,
                high=h,
                low=l,
                close=c,
                pool_volume_usd=v,
                source=source,
            )
        )

    return candles


def normalize_onchain_trades(
    payload: Any,
    *,
    pool_address: str,
    source: str = "onchain",
) -> list[NormalizedPoolTrade]:
    """Normalize GeckoTerminal/Onchain pool trades payload."""
    pool_addr = require_non_empty_str(pool_address, record_ref="pool_trades", field="pool_address")
    ref_base = f"pool_trades:{pool_addr}"

    items = _unwrap_onchain_data(payload, record_ref=ref_base)
    if not isinstance(items, list):
        raise NormalizationError("expected list of trade resources", record_ref=ref_base, field="data")

    trades: list[NormalizedPoolTrade] = []
    for idx, raw_trade in enumerate(items):
        ref = f"{ref_base}[{idx}]"
        trade = unwrap_model(raw_trade)
        if not isinstance(trade, dict):
            raise NormalizationError("expected trade dict", record_ref=ref, field="trade")

        external_id = require_non_empty_str(trade.get("id"), record_ref=ref, field="id")
        ref = f"pool_trade:{external_id}"

        attrs = trade.get("attributes")
        if not isinstance(attrs, dict):
            raise NormalizationError("missing or invalid 'attributes'", record_ref=ref, field="attributes")

        tx_hash = require_non_empty_str(attrs.get("tx_hash"), record_ref=ref, field="attributes.tx_hash")
        kind = require_non_empty_str(attrs.get("kind"), record_ref=ref, field="attributes.kind").lower()
        if kind not in ALLOWED_TRADE_KINDS:
            raise NormalizationError(
                f"invalid trade kind {kind!r}; expected one of {sorted(ALLOWED_TRADE_KINDS)}",
                record_ref=ref,
                field="attributes.kind",
            )

        block_ts = attrs.get("block_timestamp")
        if block_ts is None:
            raise NormalizationError("missing required block_timestamp", record_ref=ref, field="attributes.block_timestamp")
        try:
            traded_at = parse_utc_timestamp(block_ts, field_name="attributes.block_timestamp")
        except ValueError as exc:
            raise NormalizationError(str(exc), record_ref=ref, field="attributes.block_timestamp") from exc

        is_anomalous_raw = attrs.get("is_anomalous", False)
        if not isinstance(is_anomalous_raw, bool):
            raise NormalizationError("expected boolean for is_anomalous", record_ref=ref, field="attributes.is_anomalous")

        trades.append(
            NormalizedPoolTrade(
                pool_address=pool_addr,
                external_trade_id=external_id,
                tx_hash=tx_hash,
                block_number=to_int(attrs.get("block_number"), record_ref=ref, field="attributes.block_number"),
                tx_from_address=optional_str(attrs.get("tx_from_address"), record_ref=ref, field="attributes.tx_from_address"),
                kind=kind,
                from_token_address=optional_str(attrs.get("from_token_address"), record_ref=ref, field="attributes.from_token_address"),
                to_token_address=optional_str(attrs.get("to_token_address"), record_ref=ref, field="attributes.to_token_address"),
                from_token_amount=to_decimal(attrs.get("from_token_amount"), record_ref=ref, field="attributes.from_token_amount"),
                to_token_amount=to_decimal(attrs.get("to_token_amount"), record_ref=ref, field="attributes.to_token_amount"),
                price_from_usd=to_decimal(attrs.get("price_from_in_usd"), record_ref=ref, field="attributes.price_from_in_usd"),
                price_to_usd=to_decimal(attrs.get("price_to_in_usd"), record_ref=ref, field="attributes.price_to_in_usd"),
                pool_volume_usd=to_decimal(attrs.get("volume_in_usd"), record_ref=ref, field="attributes.volume_in_usd"),
                is_anomalous=is_anomalous_raw,
                traded_at=traded_at,
                source=source,
            )
        )

    return trades


def normalize_onchain_pool_details_bundle(
    bundle: Any,
    *,
    fetch_started_at: datetime,
    timeframe: str = "hour",
    aggregate: int = 1,
    network: str = "solana",
    source: str = "onchain",
) -> NormalizedPoolDetailsBundle:
    """Normalize `OnchainProvider.gt_get_pool_details` (`PoolDetailsBundle` or dict)."""
    data = unwrap_model(bundle)
    if not isinstance(data, dict):
        raise NormalizationError("expected dict or PoolDetailsBundle", record_ref="pool_details_bundle", field="bundle")

    pool_info_inner = _unwrap_onchain_data(data.get("pool_info"), record_ref="pool_details_bundle.pool_info")
    pool_resource = normalize_onchain_pool_resource(
        pool_info_inner,
        fetch_started_at=fetch_started_at,
        network=network,
        source=source,
    )
    pool_addr = pool_resource.pool.pool_address

    candles = normalize_onchain_ohlcv(
        data.get("ohlcv"),
        pool_address=pool_addr,
        timeframe=timeframe,
        aggregate=aggregate,
        source=source,
    )
    trades = normalize_onchain_trades(
        data.get("trades"),
        pool_address=pool_addr,
        source=source,
    )
    return NormalizedPoolDetailsBundle(
        pool_resource=pool_resource,
        candles=tuple(candles),
        trades=tuple(trades),
    )
