"""Focused tests for C1 (market table default ranking) and C2 (homepage lead & Daily Brief)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

from backend.repositories.editorial import _select_primary_editions
from backend.repositories.read import asset_market_rank_key


def test_c1_priced_assets_rank_above_unpriced_and_sort_by_volume_then_liquidity() -> None:
    rows = [
        {
            "symbol": "UNPRICED_HIGH_LIQ",
            "mint_address": "Mint111",
            "price_usd": None,
            "volume_24h_usd": Decimal("9999999"),
            "liquidity_usd": Decimal("5000000"),
        },
        {
            "symbol": "UNPRICED_LOW_LIQ",
            "mint_address": "Mint222",
            "price_usd": None,
            "volume_24h_usd": Decimal("1000"),
            "liquidity_usd": Decimal("10000"),
        },
        {
            "symbol": "PRICED_LOW_VOL",
            "mint_address": "Mint333",
            "price_usd": Decimal("1.50"),
            "volume_24h_usd": Decimal("50000"),
            "liquidity_usd": Decimal("200000"),
        },
        {
            "symbol": "PRICED_HIGH_VOL_LOW_LIQ",
            "mint_address": "Mint444",
            "price_usd": Decimal("2.00"),
            "volume_24h_usd": Decimal("1000000"),
            "liquidity_usd": Decimal("100000"),
        },
        {
            "symbol": "PRICED_HIGH_VOL_HIGH_LIQ",
            "mint_address": "Mint555",
            "price_usd": Decimal("180.00"),
            "volume_24h_usd": Decimal("1000000"),
            "liquidity_usd": Decimal("9000000"),
        },
        {
            "symbol": "PRICED_NULL_VOL",
            "mint_address": "Mint666",
            "price_usd": Decimal("0.01"),
            "volume_24h_usd": None,
            "liquidity_usd": None,
        },
        {
            "symbol": "UNPRICED_ALL_NULL",
            "mint_address": "Mint777",
            "price_usd": None,
            "volume_24h_usd": None,
            "liquidity_usd": None,
        },
    ]

    ordered = sorted(rows, key=lambda r: asset_market_rank_key(**r))
    symbols = [r["symbol"] for r in ordered]

    assert symbols == [
        "PRICED_HIGH_VOL_HIGH_LIQ",  # priced, highest vol, higher liq tie-breaker
        "PRICED_HIGH_VOL_LOW_LIQ",   # priced, highest vol, lower liq tie-breaker
        "PRICED_LOW_VOL",            # priced, lower vol
        "PRICED_NULL_VOL",           # priced, NULL vol/liq sorts after present values
        "UNPRICED_HIGH_LIQ",         # unpriced, higher liq first
        "UNPRICED_LOW_LIQ",          # unpriced, lower liq second
        "UNPRICED_ALL_NULL",         # unpriced, NULL liq/vol last
    ]


def test_c2_newer_6h_update_leads_while_preserving_latest_daily_brief() -> None:
    daily = SimpleNamespace(
        report_type="daily_brief",
        published_at=datetime(2026, 12, 16, 0, 30, tzinfo=timezone.utc),
    )
    update_6h = SimpleNamespace(
        report_type="market_update_6h",
        published_at=datetime(2026, 12, 16, 6, 15, tzinfo=timezone.utc),
    )
    lead, previous = _select_primary_editions(daily, update_6h)
    assert lead is update_6h
    assert previous is daily


def test_c2_newer_daily_brief_leads_over_older_6h_update() -> None:
    daily = SimpleNamespace(
        report_type="daily_brief",
        published_at=datetime(2026, 12, 16, 12, 30, tzinfo=timezone.utc),
    )
    update_6h = SimpleNamespace(
        report_type="market_update_6h",
        published_at=datetime(2026, 12, 16, 6, 15, tzinfo=timezone.utc),
    )
    lead, previous = _select_primary_editions(daily, update_6h)
    assert lead is daily
    assert previous is update_6h


def test_c2_only_daily_brief_or_only_6h_or_empty() -> None:
    daily = SimpleNamespace(
        report_type="daily_brief",
        published_at=datetime(2026, 12, 16, 0, 30, tzinfo=timezone.utc),
    )
    assert _select_primary_editions(daily, None) == (daily, None)
    assert _select_primary_editions(None, None) == (None, None)
