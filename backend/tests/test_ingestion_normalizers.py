from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import uuid
import pytest
from pydantic import ValidationError

from backend.ingestion import (
    WatchlistConfig,
    floor_utc_minute,
    load_watchlist,
    parse_utc_timestamp,
    require_utc_datetime,
    to_jsonb_safe,
)
from backend.ingestion.normalizers import (
    NormalizationError,
    WRAPPED_SOL_MINT,
    normalize_coingecko_coin_markets,
    normalize_coingecko_news,
    normalize_coingecko_simple_token_price,
    normalize_onchain_multi_pools,
    normalize_onchain_ohlcv,
    normalize_onchain_pool_details_bundle,
    normalize_onchain_top_holders,
    normalize_onchain_trades,
    normalize_solana_largest_accounts,
    normalize_solana_token_supply,
)
from backend.providers.coingecko import CoinMarket, SimplePriceResponse
from backend.providers.http import parse_json_decimal

FIXTURES_DIR = Path("data/fixtures")
SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SOL_USDC_POOL = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"


# ---------------------------------------------------------------------------
# JSONB Decimal-safe serialization tests
# ---------------------------------------------------------------------------


def test_to_jsonb_safe_preserves_high_precision_decimal_as_string() -> None:
    exact = Decimal("34.771540146680833525664661607187742492")
    uid = uuid.uuid4()
    ts = datetime(2026, 12, 9, 13, 30, 15, tzinfo=timezone(timedelta(hours=2)))

    payload = {
        "volume": exact,
        "id": uid,
        "observed_at": ts,
        "nested": [Decimal("0.000000000000000001"), None, True, 42],
    }
    safe = to_jsonb_safe(payload)

    assert safe["volume"] == "34.771540146680833525664661607187742492"
    assert safe["id"] == str(uid)
    assert safe["observed_at"] == "2026-12-09T11:30:15+00:00"
    assert safe["nested"] == ["1E-18", None, True, 42]
    # Must serialize cleanly via stdlib json.dumps with zero float conversion
    dumped = json.dumps(safe)
    assert "34.771540146680833525664661607187742492" in dumped


def test_to_jsonb_safe_rejects_raw_float_and_naive_datetime() -> None:
    with pytest.raises(TypeError, match="Raw float"):
        to_jsonb_safe({"price": 59.21})

    with pytest.raises(ValueError, match="Naive datetime"):
        to_jsonb_safe({"ts": datetime(2026, 12, 9, 13, 0, 0)})


def test_to_jsonb_safe_accepts_pydantic_models() -> None:
    model = SimplePriceResponse(prices={USDC_MINT: {"usd": Decimal("0.999711")}})
    safe = to_jsonb_safe(model)
    assert safe == {"prices": {USDC_MINT: {"usd": "0.999711"}}}


# ---------------------------------------------------------------------------
# UTC timestamp validation & minute-floor policy tests
# ---------------------------------------------------------------------------


def test_utc_timestamp_accepts_aware_converts_offset_and_floors_minute() -> None:
    plus_two = datetime(2026, 12, 9, 15, 42, 37, 999123, tzinfo=timezone(timedelta(hours=2)))
    utc = require_utc_datetime(plus_two)
    assert utc == datetime(2026, 12, 9, 13, 42, 37, 999123, tzinfo=timezone.utc)
    assert floor_utc_minute(plus_two) == datetime(2026, 12, 9, 13, 42, 0, tzinfo=timezone.utc)

    assert parse_utc_timestamp("2026-12-08T17:16:18.100Z") == datetime(
        2026, 12, 8, 17, 16, 18, 100000, tzinfo=timezone.utc
    )
    assert parse_utc_timestamp(1796749200) == datetime.fromtimestamp(1796749200, tz=timezone.utc)


def test_utc_timestamp_rejects_naive_datetimes_and_naive_iso_strings() -> None:
    naive = datetime(2026, 12, 9, 13, 42, 0)
    with pytest.raises(ValueError, match="timezone-aware"):
        require_utc_datetime(naive)
    with pytest.raises(ValueError, match="timezone-aware"):
        floor_utc_minute(naive)
    with pytest.raises(ValueError, match="timezone-aware"):
        parse_utc_timestamp("2026-12-09T13:42:00")


# ---------------------------------------------------------------------------
# Asset supply normalizer tests
# ---------------------------------------------------------------------------


def test_normalize_solana_token_supply_from_fixture_and_wsol_semantics() -> None:
    fixture = parse_json_decimal((FIXTURES_DIR / "solana_get_token_supply.json").read_text())
    usdc_supply = normalize_solana_token_supply(fixture, mint_address=USDC_MINT)

    assert usdc_supply.mint_address == USDC_MINT
    assert usdc_supply.decimals == 6
    assert usdc_supply.slot == 479074771
    assert usdc_supply.raw_amount == "8216229036091415"
    assert usdc_supply.total_supply == Decimal("8216229036.091415")
    assert usdc_supply.is_wrapped_native is False
    assert usdc_supply.supply_scope == "spl_mint"

    # Wrapped SOL must be explicitly distinguished from native/circulating SOL supply
    wsol_supply = normalize_solana_token_supply(fixture, mint_address=WRAPPED_SOL_MINT)
    assert wsol_supply.is_wrapped_native is True
    assert wsol_supply.supply_scope == "wrapped_mint_only"


def test_normalize_solana_token_supply_rejects_rpc_error() -> None:
    with pytest.raises(NormalizationError, match="field 'error'"):
        normalize_solana_token_supply({"error": {"code": -32602, "message": "bad mint"}}, mint_address=USDC_MINT)


# ---------------------------------------------------------------------------
# Aggregated CoinGecko token market normalizer tests
# ---------------------------------------------------------------------------


def test_normalize_coingecko_simple_token_price_reuses_single_fetch_minute_and_preserves_nulls() -> None:
    fixture = parse_json_decimal((FIXTURES_DIR / "coingecko_simple_token_price_solana.json").read_text())
    # Add second token to verify single fetch_started_at is reused across all records
    fixture["prices"][SOL_MINT] = {"usd": Decimal("59.14")}
    fetch_started = datetime(2026, 12, 9, 13, 15, 49, 123456, tzinfo=timezone.utc)

    rows = normalize_coingecko_simple_token_price(fixture, fetch_started_at=fetch_started)
    assert len(rows) == 2

    expected_bucket = datetime(2026, 12, 9, 13, 15, 0, tzinfo=timezone.utc)
    assert {r.observed_at for r in rows} == {expected_bucket}

    by_mint = {r.mint_address: r for r in rows}
    assert by_mint[USDC_MINT].aggregated_price_usd == Decimal("0.999711")
    assert by_mint[USDC_MINT].aggregated_market_cap_usd is None
    assert by_mint[USDC_MINT].aggregated_fdv_usd is None
    assert by_mint[USDC_MINT].aggregated_volume_24h_usd is None
    assert by_mint[USDC_MINT].price_change_24h_pct is None


def test_normalize_coingecko_simple_token_price_rejects_naive_fetch_time_and_float() -> None:
    with pytest.raises(NormalizationError, match="fetch_started_at"):
        normalize_coingecko_simple_token_price(
            {"prices": {USDC_MINT: {"usd": Decimal("1.0")}}},
            fetch_started_at=datetime(2026, 12, 9, 13, 0, 0),
        )

    with pytest.raises(NormalizationError, match="raw float"):
        normalize_coingecko_simple_token_price(
            {"prices": {USDC_MINT: {"usd": 0.9997}}},
            fetch_started_at=datetime(2026, 12, 9, 13, 0, 0, tzinfo=timezone.utc),
        )


def test_normalize_coingecko_coin_markets_uses_provider_timestamp_and_preserves_none() -> None:
    model = CoinMarket.model_validate(
        {
            "id": "solana",
            "symbol": "sol",
            "name": "Solana",
            "current_price": Decimal("59.14"),
            "market_cap": Decimal("28000000000"),
            "total_volume": None,
            "price_change_percentage_24h": Decimal("-2.15"),
            "last_updated": "2026-12-08T17:20:11.500Z",
        }
    )
    rows = normalize_coingecko_coin_markets([model])
    assert len(rows) == 1
    row = rows[0]
    assert row.coingecko_id == "solana"
    assert row.aggregated_price_usd == Decimal("59.14")
    assert row.aggregated_market_cap_usd == Decimal("28000000000")
    assert row.aggregated_volume_24h_usd is None
    assert row.aggregated_fdv_usd is None
    assert row.observed_at == datetime(2026, 12, 8, 17, 20, 11, 500000, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# On-chain pool, OHLCV, and trade normalizer tests
# ---------------------------------------------------------------------------


def test_normalize_onchain_multi_pools_from_fixture_maps_base_quote_and_nulls() -> None:
    fixture = parse_json_decimal((FIXTURES_DIR / "onchain_multi_pools.json").read_text())
    fetch_started = datetime(2026, 12, 9, 13, 22, 58, tzinfo=timezone.utc)

    resources = normalize_onchain_multi_pools(fixture, fetch_started_at=fetch_started)
    assert len(resources) == 1
    res = resources[0]

    assert res.dex is not None
    assert res.dex.slug == "raydium"
    assert res.dex.name == "Raydium"

    assert res.pool.pool_address == SOL_USDC_POOL
    assert res.pool.name == "SOL / USDC"
    assert res.pool.pool_fee_pct is None  # missing stays None, never 0
    assert res.pool.pool_created_at == datetime(2026, 5, 1, 0, 0, 0, tzinfo=timezone.utc)

    # Base (0) and quote (1) mint addresses stripped of 'solana_' prefix
    assert [(tp.mint_address, tp.token_position) for tp in res.token_pools] == [
        (SOL_MINT, 0),
        (USDC_MINT, 1),
    ]

    snap = res.snapshot
    assert snap.observed_at == datetime(2026, 12, 9, 13, 22, 0, tzinfo=timezone.utc)
    assert snap.pool_base_price_usd == Decimal("59.2155447695182")
    assert snap.pool_quote_price_usd == Decimal("0.999991865444639860431380362404")
    assert snap.pool_liquidity_usd == Decimal("9599717.9026")
    assert snap.pool_volume_24h_usd == Decimal("1922310.06673539")
    assert snap.pool_volume_1h_usd == Decimal("79240.1507339738")
    assert snap.buys_24h == 16843
    assert snap.sells_24h == 16122
    assert snap.unique_traders_24h == 5851
    assert snap.locked_liquidity_pct is None


def test_normalize_onchain_pool_details_bundle_ohlcv_and_trades_precision() -> None:
    fixture = parse_json_decimal((FIXTURES_DIR / "onchain_pool_details_and_trades.json").read_text())
    fetch_started = datetime(2026, 12, 9, 13, 25, 44, tzinfo=timezone.utc)

    bundle = normalize_onchain_pool_details_bundle(
        fixture,
        fetch_started_at=fetch_started,
        timeframe="hour",
        aggregate=1,
    )

    assert bundle.pool_resource.pool.pool_address == SOL_USDC_POOL
    assert bundle.pool_resource.snapshot.observed_at == datetime(2026, 12, 9, 13, 25, 0, tzinfo=timezone.utc)

    # OHLCV candles
    assert len(bundle.candles) > 0
    first_candle = bundle.candles[0]
    assert first_candle.timeframe == "hour"
    assert first_candle.open_time == datetime.fromtimestamp(1796749200, tz=timezone.utc)
    assert first_candle.open == Decimal("58.928394006811175")
    assert first_candle.pool_volume_usd == Decimal("31677.064533638477")

    # Trades: verify 88-char Solana tx_hash and 36-decimal volume preserved exactly
    assert len(bundle.trades) > 0
    first_trade = bundle.trades[0]
    assert first_trade.external_trade_id.startswith("solana_479074475_")
    assert len(first_trade.tx_hash) == 88
    assert first_trade.kind == "buy"
    assert first_trade.pool_volume_usd == Decimal("34.771540146680833525664661607187742492")
    assert first_trade.traded_at == datetime(2026, 12, 8, 17, 22, 41, tzinfo=timezone.utc)
    assert first_trade.is_anomalous is False


def test_normalize_onchain_ohlcv_and_trades_validation_errors() -> None:
    with pytest.raises(NormalizationError, match="field 'aggregate'"):
        normalize_onchain_ohlcv({"data": {}}, pool_address=SOL_USDC_POOL, timeframe="hour", aggregate=4)

    with pytest.raises(NormalizationError, match="field 'timeframe'"):
        normalize_onchain_ohlcv({"data": {}}, pool_address=SOL_USDC_POOL, timeframe="week", aggregate=1)

    with pytest.raises(NormalizationError, match="field 'attributes.kind'"):
        normalize_onchain_trades(
            {
                "data": [
                    {
                        "id": "t1",
                        "attributes": {
                            "tx_hash": "abc",
                            "kind": "swap",
                            "block_timestamp": "2026-12-08T17:22:41Z",
                        },
                    }
                ]
            },
            pool_address=SOL_USDC_POOL,
        )


# ---------------------------------------------------------------------------
# Holder & largest-account classification tests
# ---------------------------------------------------------------------------


def test_normalize_onchain_top_holders_preserves_unclassified_and_does_not_infer_lp_ownership() -> None:
    fixture = parse_json_decimal((FIXTURES_DIR / "onchain_top_holders.json").read_text())
    holders = normalize_onchain_top_holders(fixture, mint_address=SOL_MINT)

    assert len(holders) == 10
    expected_ts = datetime(2026, 12, 8, 17, 16, 18, 100000, tzinfo=timezone.utc)
    assert {h.observed_at for h in holders} == {expected_ts}

    # Rank 1 has provider label="LP" -> preserve label, but do NOT promote to verified is_lp_or_program=True
    assert holders[0].subject_type == "provider_unclassified"
    assert holders[0].token_account_address is None
    assert holders[0].owner_address is None
    assert holders[0].label == "LP"
    assert holders[0].is_lp_or_program is None
    assert holders[0].amount == Decimal("4214706.811870312")
    assert holders[0].pct_supply == Decimal("30.3426")

    # Rank 2 has label=null -> remains unclassified with is_lp_or_program=None
    assert holders[1].subject_type == "provider_unclassified"
    assert holders[1].owner_address is None
    assert holders[1].label is None
    assert holders[1].is_lp_or_program is None


def test_normalize_solana_largest_accounts_marks_token_account_without_assuming_owner() -> None:
    synthetic_rpc = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "context": {"slot": 479075000},
            "value": [
                {"address": "TokenAccount1111111111111111111111111111111", "amount": "5000000", "decimals": 6, "uiAmountString": "5.0"},
                {"address": "TokenAccount2222222222222222222222222222222", "amount": "2500000", "decimals": 6, "uiAmountString": "2.5"},
            ],
        },
        "error": None,
    }
    fetch_started = datetime(2026, 12, 9, 13, 40, 52, tzinfo=timezone.utc)
    rows = normalize_solana_largest_accounts(synthetic_rpc, mint_address=USDC_MINT, fetch_started_at=fetch_started)

    assert len(rows) == 2
    assert {r.observed_at for r in rows} == {datetime(2026, 12, 9, 13, 40, 0, tzinfo=timezone.utc)}
    for idx, row in enumerate(rows, start=1):
        assert row.subject_type == "token_account"
        assert row.token_account_address == row.subject_address
        assert row.owner_address is None
        assert row.rank == idx
        assert row.slot == 479075000


# ---------------------------------------------------------------------------
# News normalizer tests
# ---------------------------------------------------------------------------


def test_normalize_coingecko_news_from_fixture_and_validation() -> None:
    fixture = json.loads((FIXTURES_DIR / "coingecko_news.json").read_text())
    items = normalize_coingecko_news(fixture)

    assert len(items) == 10
    assert items[0].url == "https://cryptobriefing.com/sec-chair-paul-atkins-investor-freedom-agenda/"
    assert items[0].published_at == datetime(2026, 12, 8, 17, 19, 49, tzinfo=timezone.utc)
    assert items[3].related_coin_ids == ("bitcoin",)

    with pytest.raises(NormalizationError, match="field 'url'"):
        normalize_coingecko_news({"data": [{"url": "ftp://bad.example.com", "title": "Bad"}]})

    with pytest.raises(NormalizationError, match="field 'posted_at'"):
        normalize_coingecko_news(
            {"data": [{"url": "https://example.com/a", "title": "Naive", "posted_at": "2026-12-08T17:19:49"}]}
        )


# ---------------------------------------------------------------------------
# Declarative watchlist schema & verified identifiers tests
# ---------------------------------------------------------------------------


def test_watchlist_seed_contains_only_verified_identifiers_and_wsol_semantics() -> None:
    wl = load_watchlist()
    assert wl.schema_version == 1
    assert wl.network == "solana"
    assert [a.symbol for a in wl.assets] == ["SOL", "USDC"]

    by_symbol = {a.symbol: a for a in wl.assets}
    sol = by_symbol["SOL"]
    assert sol.mint_address == SOL_MINT
    assert sol.coingecko_id == "solana"
    assert sol.is_wrapped_native is True
    assert sol.supply_semantics == "wrapped_mint_only"

    usdc = by_symbol["USDC"]
    assert usdc.mint_address == USDC_MINT
    assert usdc.decimals == 6
    assert usdc.coingecko_id is None
    assert usdc.is_wrapped_native is False
    assert usdc.supply_semantics == "spl_mint"

    assert len(wl.pools) == 1
    pool = wl.pools[0]
    assert pool.pool_address == SOL_USDC_POOL
    assert pool.dex_slug == "raydium"
    assert pool.base_mint == SOL_MINT
    assert pool.quote_mint == USDC_MINT


def test_watchlist_schema_rejects_invalid_references_and_wsol_mislabeling() -> None:
    with pytest.raises(ValidationError, match="wrapped_mint_only"):
        WatchlistConfig.model_validate(
            {
                "schema_version": 1,
                "assets": [
                    {
                        "mint_address": SOL_MINT,
                        "symbol": "SOL",
                        "name": "Wrapped SOL",
                        "is_wrapped_native": True,
                        "supply_semantics": "spl_mint",
                    }
                ],
                "pools": [],
            }
        )

    with pytest.raises(ValidationError, match="unknown quote_mint"):
        WatchlistConfig.model_validate(
            {
                "schema_version": 1,
                "assets": [{"mint_address": SOL_MINT, "symbol": "SOL", "name": "Wrapped SOL"}],
                "pools": [
                    {
                        "pool_address": SOL_USDC_POOL,
                        "dex_slug": "raydium",
                        "dex_name": "Raydium",
                        "name": "SOL / USDC",
                        "base_mint": SOL_MINT,
                        "quote_mint": USDC_MINT,
                    }
                ],
            }
        )
