"""Focused unit tests for CoinGecko trending & top gainers/losers discovery enrichment."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.ingestion.discovery_signals import (
    DiscoverySignalCandidate,
    deduplicate_discovery_candidates,
    extract_matching_solana_pools_from_search,
    is_valid_solana_mint,
    normalize_top_gainers_losers_candidates,
    normalize_trending_search_candidates,
    resolve_verified_solana_candidates,
)

SOL_MINT = "So11111111111111111111111111111111111111112"
BONK_MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
NOW = datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc)


def test_normalize_trending_search_preserves_decimal_and_deduplicates() -> None:
    payload = {
        "coins": [
            {
                "item": {
                    "id": "solana",
                    "symbol": "sol",
                    "name": "Solana",
                    "market_cap_rank": 5,
                    "data": {
                        "price": "182.456789",
                        "price_change_percentage_24h": {"usd": "4.25"},
                    },
                }
            },
            # Duplicate coingecko_id in same payload should be skipped
            {
                "item": {
                    "id": "SOLANA",
                    "symbol": "SOL",
                    "name": "Solana",
                    "data": {"price": "182.00"},
                }
            },
            {
                "item": {
                    "id": "ethereum",
                    "symbol": "eth",
                    "name": "Ethereum",
                    "market_cap_rank": 2,
                    "data": {"price": "3200.50"},
                }
            },
        ]
    }
    candidates = normalize_trending_search_candidates(payload, observed_at=NOW)
    assert len(candidates) == 2
    assert candidates[0].coingecko_id == "solana"
    assert candidates[0].symbol == "SOL"
    assert candidates[0].signal_sources == ("coingecko_trending",)
    assert candidates[0].price_usd == Decimal("182.456789")
    assert candidates[0].price_change_24h_pct == Decimal("4.25")
    assert candidates[0].observed_at == NOW


def test_normalize_top_gainers_losers_preserves_provenance_and_decimals() -> None:
    payload = {
        "top_gainers": [
            {
                "id": "bonk",
                "symbol": "bonk",
                "name": "Bonk",
                "usd": "0.00002451",
                "usd_24h_change": "18.75",
                "market_cap_rank": 55,
            }
        ],
        "top_losers": [
            {
                "id": "bitcoin",
                "symbol": "btc",
                "name": "Bitcoin",
                "usd": "91000.12",
                "usd_24h_change": "-3.40",
                "market_cap_rank": 1,
            }
        ],
    }
    candidates = normalize_top_gainers_losers_candidates(payload, observed_at=NOW)
    assert len(candidates) == 2
    assert candidates[0].coingecko_id == "bonk"
    assert candidates[0].signal_sources == ("coingecko_top_gainers",)
    assert candidates[0].price_usd == Decimal("0.00002451")
    assert candidates[0].price_change_24h_pct == Decimal("18.75")
    assert candidates[1].coingecko_id == "bitcoin"
    assert candidates[1].signal_sources == ("coingecko_top_losers",)
    assert candidates[1].price_change_24h_pct == Decimal("-3.40")


def test_deduplicate_candidates_merges_signal_sources() -> None:
    c1 = DiscoverySignalCandidate(
        coingecko_id="bonk",
        symbol="BONK",
        name="Bonk",
        signal_sources=("coingecko_trending",),
        observed_at=NOW,
        price_usd=Decimal("0.00002451"),
    )
    c2 = DiscoverySignalCandidate(
        coingecko_id="bonk",
        symbol="BONK",
        name="Bonk",
        signal_sources=("coingecko_top_gainers",),
        observed_at=NOW,
        price_change_24h_pct=Decimal("18.75"),
    )
    deduped, merged_count = deduplicate_discovery_candidates([c1, c2])
    assert len(deduped) == 1
    assert merged_count == 1
    assert deduped[0].signal_sources == ("coingecko_trending", "coingecko_top_gainers")
    assert deduped[0].price_usd == Decimal("0.00002451")
    assert deduped[0].price_change_24h_pct == Decimal("18.75")


def test_is_valid_solana_mint() -> None:
    assert is_valid_solana_mint(SOL_MINT) is True
    assert is_valid_solana_mint(BONK_MINT) is True
    assert is_valid_solana_mint("0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48") is False
    assert is_valid_solana_mint("short") is False
    assert is_valid_solana_mint(None) is False


@pytest.mark.asyncio
async def test_resolve_verified_solana_candidates_excludes_non_solana_and_bounds_lookups() -> None:
    # Mock DB session returning SOL as already registered
    existing_sol = SimpleNamespace(
        id="asset-sol-1",
        coingecko_id="solana",
        mint_address=SOL_MINT,
    )
    mock_scalars = SimpleNamespace(all=lambda: [existing_sol])
    mock_result = SimpleNamespace(scalars=lambda: mock_scalars)
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=mock_result)

    # Mock OnchainProvider returning BONK on solana, and no solana match for ethereum
    async def fake_get(path: str, params: dict | None = None):
        query = (params or {}).get("query")
        if query == "BONK":
            return SimpleNamespace(
                data={
                    "included": [
                        {
                            "id": f"solana_{BONK_MINT}",
                            "type": "token",
                            "attributes": {
                                "address": BONK_MINT,
                                "coingecko_coin_id": "bonk",
                            },
                        }
                    ]
                }
            )
        return SimpleNamespace(
            data={
                "included": [
                    {
                        "id": "eth_0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",
                        "type": "token",
                        "attributes": {
                            "address": "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",
                            "coingecko_coin_id": "ethereum",
                        },
                    }
                ]
            }
        )

    mock_onchain = SimpleNamespace(_get=fake_get)

    candidates = [
        DiscoverySignalCandidate(
            coingecko_id="solana",
            symbol="SOL",
            name="Solana",
            signal_sources=("coingecko_trending",),
            observed_at=NOW,
        ),
        DiscoverySignalCandidate(
            coingecko_id="bonk",
            symbol="BONK",
            name="Bonk",
            signal_sources=("coingecko_top_gainers",),
            observed_at=NOW,
        ),
        DiscoverySignalCandidate(
            coingecko_id="ethereum",
            symbol="ETH",
            name="Ethereum",
            signal_sources=("coingecko_trending",),
            observed_at=NOW,
        ),
    ]

    verified, excluded, lookups = await resolve_verified_solana_candidates(
        mock_session,
        candidates,
        onchain_provider=mock_onchain,
        max_onchain_lookups=5,
    )

    assert len(verified) == 2
    assert {v.mint_address for v in verified} == {SOL_MINT, BONK_MINT}
    assert verified[0].verification_method == "registry_coingecko_id"
    assert verified[1].verification_method == "onchain_solana_search"
    assert excluded == 1  # ethereum excluded
    assert lookups == 3  # SOL token-pools + BONK search + ETH search (bounded)


def test_extract_matching_solana_pools_requires_verified_mint() -> None:
    pool_match = {
        "id": "solana_PoolAddrMatch111111111111111111111111111111",
        "type": "pool",
        "attributes": {"address": "PoolAddrMatch111111111111111111111111111111", "name": "BONK / SOL"},
        "relationships": {
            "base_token": {"data": {"id": f"solana_{BONK_MINT}"}},
            "quote_token": {"data": {"id": f"solana_{SOL_MINT}"}},
        },
    }
    pool_wrong_mint = {
        "id": "solana_PoolAddrWrong111111111111111111111111111111",
        "type": "pool",
        "attributes": {"address": "PoolAddrWrong111111111111111111111111111111", "name": "BONK / SOL"},
        "relationships": {
            "base_token": {"data": {"id": "solana_FakeMint111111111111111111111111111111111"}},
            "quote_token": {"data": {"id": f"solana_{SOL_MINT}"}},
        },
    }
    pool_eth = {
        "id": "eth_0x1234",
        "type": "pool",
        "attributes": {"address": "0x1234"},
        "relationships": {
            "base_token": {"data": {"id": f"solana_{BONK_MINT}"}},
        },
    }
    matched = extract_matching_solana_pools_from_search(
        {"data": [pool_wrong_mint, pool_eth, pool_match]},
        verified_mint=BONK_MINT,
    )
    assert len(matched) == 1
    assert matched[0]["id"] == pool_match["id"]


@pytest.mark.asyncio
async def test_resolve_candidates_provider_failure_is_isolated() -> None:
    mock_scalars = SimpleNamespace(all=lambda: [])
    mock_result = SimpleNamespace(scalars=lambda: mock_scalars)
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=mock_result)

    async def failing_get(path: str, params: dict | None = None):
        raise RuntimeError("upstream 429")

    mock_onchain = SimpleNamespace(_get=failing_get)
    candidates = [
        DiscoverySignalCandidate(
            coingecko_id="bonk",
            symbol="BONK",
            name="Bonk",
            signal_sources=("coingecko_trending",),
            observed_at=NOW,
        )
    ]

    verified, excluded, lookups = await resolve_verified_solana_candidates(
        mock_session,
        candidates,
        onchain_provider=mock_onchain,
        max_onchain_lookups=2,
    )
    assert verified == []
    assert excluded == 1
    assert lookups == 1


def test_extract_token_symbol_from_pool_name_base_and_quote() -> None:
    from backend.ingestion.jobs.pool_discovery import extract_token_symbol_from_pool_name

    assert extract_token_symbol_from_pool_name("BONK / SOL 0.25%", token_position=0) == "BONK"
    assert extract_token_symbol_from_pool_name("BONK / SOL 0.25%", token_position=1) == "SOL"
    assert extract_token_symbol_from_pool_name("WIF / USDC", token_position=0) == "WIF"
    assert extract_token_symbol_from_pool_name("WIF / USDC", token_position=1) == "USDC"
    assert extract_token_symbol_from_pool_name("AMBIGUOUS", token_position=0) is None
    assert extract_token_symbol_from_pool_name("BONK / SOL", token_position=None) is None
