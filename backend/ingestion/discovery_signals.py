"""CoinGecko candidate discovery enrichment (`get_trending_search` & `get_top_gainers_losers`).

Treats CoinGecko global trending search and top gainers/losers strictly as
*candidate-discovery inputs*, never assuming results are Solana tokens:

1. Normalizes and preserves exact `Decimal` values, source provenance, and UTC
   observation timestamps.
2. Deduplicates candidates across trending, gainers, and losers by canonical
   `coingecko_id` so the same token is never processed repeatedly in a cycle.
3. Verifies each candidate against Solana:
   - First checks PostgreSQL `assets` (`coingecko_id` -> verified `mint_address`).
   - Optionally resolves unverified candidates via bounded CoinGecko Onchain /
     GeckoTerminal Solana search, requiring an explicit `coingecko_coin_id`
     match and valid Solana mint address.
   - Excludes any candidate that cannot be reliably verified as a Solana asset.
4. Feeds verified candidates into the existing bounded pool-discovery/probation
   workflow without bypassing eligibility, probation capacity, or Gemini budgets.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ingestion.context import IngestionContext
from backend.ingestion.runner import JobRunHandle, utc_now
from backend.models.registry import Asset

# Base58 alphabet used by Solana public keys / SPL mint addresses
_BASE58_CHARS = frozenset("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")
DEFAULT_MAX_SOLANA_RESOLUTION_LOOKUPS = 5


def is_valid_solana_mint(address: str | None) -> bool:
    """Return True if `address` is a plausible Base58 Solana mint address (32-44 chars)."""
    if not address or not isinstance(address, str):
        return False
    stripped = address.strip()
    return 32 <= len(stripped) <= 44 and all(ch in _BASE58_CHARS for ch in stripped)


def _to_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    try:
        parsed = Decimal(str(value).strip())
        return parsed if parsed.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


@dataclass(frozen=True, slots=True)
class DiscoverySignalCandidate:
    """Normalized candidate from CoinGecko trending search or top gainers/losers."""

    coingecko_id: str
    symbol: str
    name: str
    signal_sources: tuple[str, ...]
    observed_at: datetime
    price_usd: Decimal | None = None
    price_change_24h_pct: Decimal | None = None
    market_cap_rank: int | None = None
    rank_position: int | None = None


@dataclass(frozen=True, slots=True)
class VerifiedSolanaCandidate:
    """Discovery candidate verified to correspond to a Solana SPL mint address."""

    candidate: DiscoverySignalCandidate
    mint_address: str
    verification_method: str  # "registry_coingecko_id" | "onchain_solana_search"
    asset_id: Any | None = None
    pool_resources: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class DiscoverySignalsOutcome:
    """Structured counters for a CoinGecko trending + gainers/losers discovery pass."""

    trending_raw_count: int = 0
    gainers_losers_raw_count: int = 0
    deduplicated_candidates: int = 0
    duplicates_merged: int = 0
    verified_solana_candidates: int = 0
    excluded_non_solana: int = 0
    verified_tokens_without_pools: int = 0
    matching_pools_discovered: int = 0
    onchain_lookups_performed: int = 0
    verified_mints: tuple[str, ...] = ()
    discovered_pool_resources: tuple[tuple[str, dict[str, Any]], ...] = ()


def normalize_trending_search_candidates(
    payload: Any,
    *,
    observed_at: datetime,
) -> list[DiscoverySignalCandidate]:
    """Normalize CoinGecko `GET /search/trending` payload into discovery candidates."""
    raw = payload.data if hasattr(payload, "data") else payload
    if not isinstance(raw, dict):
        return []
    coins = raw.get("coins")
    if not isinstance(coins, list):
        return []

    results: list[DiscoverySignalCandidate] = []
    seen_ids: set[str] = set()

    for idx, entry in enumerate(coins, start=1):
        if not isinstance(entry, dict):
            continue
        item = entry.get("item") if isinstance(entry.get("item"), dict) else entry
        cg_id = str(item.get("id") or "").strip().lower()
        symbol = str(item.get("symbol") or "").strip().upper()
        name = str(item.get("name") or "").strip()
        if not cg_id or not symbol or cg_id in seen_ids:
            continue
        seen_ids.add(cg_id)

        item_data = item.get("data") if isinstance(item.get("data"), dict) else {}
        price_usd = _to_decimal(item_data.get("price"))
        pct_map = item_data.get("price_change_percentage_24h")
        pct_24h = (
            _to_decimal(pct_map.get("usd"))
            if isinstance(pct_map, dict)
            else _to_decimal(pct_map)
        )

        results.append(
            DiscoverySignalCandidate(
                coingecko_id=cg_id,
                symbol=symbol,
                name=name or symbol,
                signal_sources=("coingecko_trending",),
                observed_at=observed_at,
                price_usd=price_usd,
                price_change_24h_pct=pct_24h,
                market_cap_rank=_to_int(item.get("market_cap_rank")),
                rank_position=idx,
            )
        )
    return results


def normalize_top_gainers_losers_candidates(
    payload: Any,
    *,
    observed_at: datetime,
) -> list[DiscoverySignalCandidate]:
    """Normalize CoinGecko `GET /coins/top_gainers_losers` payload into discovery candidates."""
    raw = payload.data if hasattr(payload, "data") else payload
    if not isinstance(raw, dict):
        return []

    results: list[DiscoverySignalCandidate] = []
    seen_ids: set[str] = set()

    for bucket_key, source_tag in (
        ("top_gainers", "coingecko_top_gainers"),
        ("top_losers", "coingecko_top_losers"),
    ):
        entries = raw.get(bucket_key)
        if not isinstance(entries, list):
            continue
        for idx, item in enumerate(entries, start=1):
            if not isinstance(item, dict):
                continue
            cg_id = str(item.get("id") or "").strip().lower()
            symbol = str(item.get("symbol") or "").strip().upper()
            name = str(item.get("name") or "").strip()
            if not cg_id or not symbol or cg_id in seen_ids:
                continue
            seen_ids.add(cg_id)

            results.append(
                DiscoverySignalCandidate(
                    coingecko_id=cg_id,
                    symbol=symbol,
                    name=name or symbol,
                    signal_sources=(source_tag,),
                    observed_at=observed_at,
                    price_usd=_to_decimal(item.get("usd")),
                    price_change_24h_pct=_to_decimal(item.get("usd_24h_change")),
                    market_cap_rank=_to_int(item.get("market_cap_rank")),
                    rank_position=idx,
                )
            )
    return results


def deduplicate_discovery_candidates(
    candidates: list[DiscoverySignalCandidate],
) -> tuple[list[DiscoverySignalCandidate], int]:
    """Deduplicate candidates by lowercase `coingecko_id`, merging signal provenance tags."""
    by_id: dict[str, DiscoverySignalCandidate] = {}
    duplicates_merged = 0

    for cand in candidates:
        key = cand.coingecko_id.strip().lower()
        existing = by_id.get(key)
        if existing is None:
            by_id[key] = cand
            continue
        duplicates_merged += 1
        merged_sources = tuple(dict.fromkeys((*existing.signal_sources, *cand.signal_sources)))
        by_id[key] = DiscoverySignalCandidate(
            coingecko_id=existing.coingecko_id,
            symbol=existing.symbol,
            name=existing.name,
            signal_sources=merged_sources,
            observed_at=max(existing.observed_at, cand.observed_at),
            price_usd=existing.price_usd if existing.price_usd is not None else cand.price_usd,
            price_change_24h_pct=(
                existing.price_change_24h_pct
                if existing.price_change_24h_pct is not None
                else cand.price_change_24h_pct
            ),
            market_cap_rank=(
                existing.market_cap_rank
                if existing.market_cap_rank is not None
                else cand.market_cap_rank
            ),
            rank_position=existing.rank_position,
        )

    return list(by_id.values()), duplicates_merged


def _extract_verified_solana_mint_from_search(
    payload: Any,
    *,
    expected_coingecko_id: str,
) -> str | None:
    """Extract a Solana SPL mint from a GeckoTerminal/Onchain search response ONLY if
    an included token explicitly matches `expected_coingecko_id` and is on `solana`.
    """
    raw = payload.data if hasattr(payload, "data") else payload
    if not isinstance(raw, dict):
        return None
    included = raw.get("included")
    if not isinstance(included, list):
        return None

    target_cg_id = expected_coingecko_id.strip().lower()
    for resource in included:
        if not isinstance(resource, dict) or resource.get("type") != "token":
            continue
        res_id = str(resource.get("id") or "")
        attrs = resource.get("attributes") if isinstance(resource.get("attributes"), dict) else {}
        cg_coin_id = str(attrs.get("coingecko_coin_id") or "").strip().lower()
        if cg_coin_id != target_cg_id:
            continue
        address = str(attrs.get("address") or "").strip()
        if not address and res_id.startswith("solana_"):
            address = res_id.removeprefix("solana_").strip()
        if res_id.startswith("solana_") and is_valid_solana_mint(address):
            return address
    return None


DEFAULT_MAX_POOLS_PER_CANDIDATE = 3


def extract_matching_solana_pools_from_search(
    payload: Any,
    *,
    verified_mint: str,
    max_pools: int = DEFAULT_MAX_POOLS_PER_CANDIDATE,
) -> list[dict[str, Any]]:
    """Extract Solana pool resources from a GeckoTerminal/Onchain search or token-pools response
    that reference `verified_mint` as base or quote token. Never matches by symbol alone.
    """
    if not is_valid_solana_mint(verified_mint):
        return []
    raw = payload.data if hasattr(payload, "data") else payload
    if not isinstance(raw, dict):
        return []
    data = raw.get("data")
    if not isinstance(data, list):
        return []

    expected_token_id = f"solana_{verified_mint.strip()}"
    matched: list[dict[str, Any]] = []
    seen_pool_ids: set[str] = set()

    for resource in data:
        if len(matched) >= max_pools:
            break
        if not isinstance(resource, dict) or resource.get("type") != "pool":
            continue
        res_id = str(resource.get("id") or "")
        if not res_id.startswith("solana_") or res_id in seen_pool_ids:
            continue
        rels = resource.get("relationships") if isinstance(resource.get("relationships"), dict) else {}
        base_id = (
            rels.get("base_token", {}).get("data", {}).get("id")
            if isinstance(rels.get("base_token"), dict)
            else None
        )
        quote_id = (
            rels.get("quote_token", {}).get("data", {}).get("id")
            if isinstance(rels.get("quote_token"), dict)
            else None
        )
        if base_id == expected_token_id or quote_id == expected_token_id:
            seen_pool_ids.add(res_id)
            matched.append(resource)

    return matched


async def resolve_verified_solana_candidates(
    session: AsyncSession,
    candidates: list[DiscoverySignalCandidate],
    *,
    onchain_provider: Any | None = None,
    max_onchain_lookups: int = DEFAULT_MAX_SOLANA_RESOLUTION_LOOKUPS,
) -> tuple[list[VerifiedSolanaCandidate], int, int]:
    """Resolve discovery candidates to verified Solana mints and extract matching pool resources.

    Returns `(verified_candidates, excluded_non_solana_count, onchain_lookups_performed)`.
    """
    if not candidates:
        return [], 0, 0

    cg_ids = [c.coingecko_id for c in candidates]
    rows = (
        await session.execute(
            select(Asset).where(Asset.coingecko_id.in_(cg_ids))
        )
    ).scalars().all()
    by_cg_id = {
        str(asset.coingecko_id).strip().lower(): asset
        for asset in rows
        if asset.coingecko_id and is_valid_solana_mint(asset.mint_address)
    }

    verified: list[VerifiedSolanaCandidate] = []
    seen_mints: set[str] = set()
    excluded = 0
    lookups = 0

    for cand in candidates:
        existing_asset = by_cg_id.get(cand.coingecko_id)
        if existing_asset is not None:
            if existing_asset.mint_address not in seen_mints:
                seen_mints.add(existing_asset.mint_address)
                pool_resources: list[dict[str, Any]] = []
                if (
                    onchain_provider is not None
                    and lookups < max_onchain_lookups
                    and hasattr(onchain_provider, "_get")
                ):
                    lookups += 1
                    try:
                        resp = await onchain_provider._get(
                            f"networks/solana/tokens/{existing_asset.mint_address}/pools",
                            params={"page": 1},
                        )
                        pool_resources = extract_matching_solana_pools_from_search(
                            resp,
                            verified_mint=existing_asset.mint_address,
                        )
                    except Exception:
                        pool_resources = []
                verified.append(
                    VerifiedSolanaCandidate(
                        candidate=cand,
                        mint_address=existing_asset.mint_address,
                        verification_method="registry_coingecko_id",
                        asset_id=existing_asset.id,
                        pool_resources=tuple(pool_resources),
                    )
                )
            continue

        resolved_mint: str | None = None
        matched_pools: list[dict[str, Any]] = []
        if (
            onchain_provider is not None
            and lookups < max_onchain_lookups
            and hasattr(onchain_provider, "_get")
        ):
            lookups += 1
            try:
                resp = await onchain_provider._get(
                    "search/pools",
                    params={
                        "query": cand.symbol,
                        "network": "solana",
                        "include": "base_token,quote_token",
                        "page": 1,
                    },
                )
                resolved_mint = _extract_verified_solana_mint_from_search(
                    resp,
                    expected_coingecko_id=cand.coingecko_id,
                )
                if resolved_mint:
                    matched_pools = extract_matching_solana_pools_from_search(
                        resp,
                        verified_mint=resolved_mint,
                    )
            except Exception:
                resolved_mint = None
                matched_pools = []

        if resolved_mint and resolved_mint not in seen_mints:
            seen_mints.add(resolved_mint)
            verified.append(
                VerifiedSolanaCandidate(
                    candidate=cand,
                    mint_address=resolved_mint,
                    verification_method="onchain_solana_search",
                    pool_resources=tuple(matched_pools),
                )
            )
        else:
            excluded += 1

    return verified, excluded, lookups


async def run_coingecko_discovery_signals_job(
    ctx: IngestionContext,
    handle: JobRunHandle,
    *,
    max_onchain_lookups: int = DEFAULT_MAX_SOLANA_RESOLUTION_LOOKUPS,
) -> DiscoverySignalsOutcome:
    """Fetch CoinGecko trending search & top gainers/losers and resolve verified Solana candidates."""
    if ctx.coingecko is None:
        raise RuntimeError("CoinGeckoProvider is not configured on IngestionContext")

    observed_at = utc_now()
    pacer = ctx.get_pacer("coingecko")

    trending_candidates: list[DiscoverySignalCandidate] = []
    gainers_losers_candidates: list[DiscoverySignalCandidate] = []

    try:
        async with pacer.slot():
            handle.requests_made += 1
            trending_resp = await ctx.coingecko.get_trending_search()
        await handle.persist_raw_response(
            endpoint="GET /search/trending",
            payload=trending_resp,
            http_status=200,
            request_params={},
        )
        trending_candidates = normalize_trending_search_candidates(
            trending_resp,
            observed_at=observed_at,
        )
    except Exception as exc:
        handle.record_error(f"coingecko_discovery[search/trending]: {type(exc).__name__}: {exc}")
        trending_candidates = []

    try:
        async with pacer.slot():
            handle.requests_made += 1
            movers_resp = await ctx.coingecko.get_top_gainers_losers(
                vs_currency="usd",
                duration="24h",
            )
        await handle.persist_raw_response(
            endpoint="GET /coins/top_gainers_losers",
            payload=movers_resp,
            http_status=200,
            request_params={"vs_currency": "usd", "duration": "24h"},
        )
        gainers_losers_candidates = normalize_top_gainers_losers_candidates(
            movers_resp,
            observed_at=observed_at,
        )
    except Exception as exc:
        handle.record_error(
            f"coingecko_discovery[coins/top_gainers_losers]: {type(exc).__name__}: {exc}"
        )
        gainers_losers_candidates = []

    deduped, duplicates_merged = deduplicate_discovery_candidates(
        [*trending_candidates, *gainers_losers_candidates]
    )

    async with ctx.session_factory() as session:
        verified, excluded, lookups = await resolve_verified_solana_candidates(
            session,
            deduped,
            onchain_provider=ctx.onchain,
            max_onchain_lookups=max_onchain_lookups,
        )

    verified_without_pools = sum(1 for v in verified if len(v.pool_resources) == 0)
    discovered_pools: list[tuple[str, dict[str, Any]]] = []
    for v in verified:
        for pool_res in v.pool_resources:
            discovered_pools.append((v.mint_address, pool_res))

    return DiscoverySignalsOutcome(
        trending_raw_count=len(trending_candidates),
        gainers_losers_raw_count=len(gainers_losers_candidates),
        deduplicated_candidates=len(deduped),
        duplicates_merged=duplicates_merged,
        verified_solana_candidates=len(verified),
        excluded_non_solana=excluded,
        verified_tokens_without_pools=verified_without_pools,
        matching_pools_discovered=len(discovered_pools),
        onchain_lookups_performed=lookups,
        verified_mints=tuple(v.mint_address for v in verified),
        discovered_pool_resources=tuple(discovered_pools),
    )
