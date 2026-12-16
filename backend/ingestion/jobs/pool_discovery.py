"""V2.1 bounded pool discovery ingestion job (GeckoTerminal / CoinGecko Onchain).

Discovers Solana DEX pools across configured bounded GeckoTerminal discovery
endpoints (`trending_pools`, `new_pools`), persists raw page payloads for
provenance, normalizes pool/token metadata, registers newly discovered
assets/pools idempotently, and places structurally valid pools into bounded
Tier 3 probation without overwriting newer or more authoritative observations
or silently mutating existing lifecycle states.

Coverage limitation:
- `trending_pools` and `new_pools` (bounded by `max_pages` and `max_results`)
  provide bounded discovery coverage of currently trending and newly created
  pools reported by GeckoTerminal / CoinGecko Onchain. They do NOT prove
  exhaustive Solana DEX pool coverage.
"""

from dataclasses import dataclass
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import get_database_settings
from backend.ingestion.context import IngestionContext
from backend.ingestion.discovery_signals import run_coingecko_discovery_signals_job
from backend.ingestion.normalizers.errors import NormalizationError
from backend.ingestion.normalizers.pools import normalize_onchain_pool_resource
from backend.ingestion.pool_lifecycle import (
    PoolDiscoveryConfig,
    PoolLifecyclePolicy,
    apply_probation_entry,
    count_active_probation_pools,
    evaluate_pool_after_successful_observation,
    evict_expired_probation_pools,
    reactivate_inactive_pool,
    validate_pool_structure,
)
from backend.ingestion.runner import JobRunHandle, utc_now
from backend.models.registry import Pool
from backend.repositories.registry import (
    link_token_pool,
    upsert_asset,
    upsert_dex,
    upsert_pool,
)
from backend.repositories.snapshots import upsert_pool_snapshot


@dataclass(frozen=True, slots=True)
class PoolDiscoveryOutcome:
    """Structured counters for a single bounded pool discovery run."""

    pages_fetched: int = 0
    pools_seen: int = 0
    duplicates_skipped: int = 0
    new_pools_registered: int = 0
    existing_pools_updated: int = 0
    entered_probation: int = 0
    probation_capacity_full: int = 0
    probation_expired_evicted: int = 0
    structurally_excluded: int = 0
    reactivated_from_inactive: int = 0
    snapshots_written: int = 0
    snapshots_skipped_older: int = 0
    coingecko_trending_candidates: int = 0
    coingecko_gainers_losers_candidates: int = 0
    coingecko_signals_verified: int = 0
    coingecko_signals_excluded: int = 0
    coingecko_verified_without_pools: int = 0
    coingecko_matching_pools_discovered: int = 0


def _resolve_configs(ctx: IngestionContext) -> tuple[PoolDiscoveryConfig, PoolLifecyclePolicy]:
    disc_cfg = getattr(ctx, "pool_discovery_config", None)
    life_cfg = getattr(ctx, "pool_lifecycle_policy", None)
    if disc_cfg is not None and life_cfg is not None:
        return disc_cfg, life_cfg
    settings = get_database_settings()
    return (
        disc_cfg or PoolDiscoveryConfig.from_settings(settings),
        life_cfg or PoolLifecyclePolicy.from_settings(settings),
    )


def extract_token_symbol_from_pool_name(
    pool_name: str | None,
    *,
    token_position: int | None,
) -> str | None:
    """Strictly extract base (pos 0) or quote (pos 1) symbol from a GeckoTerminal pool name
    such as 'BONK / SOL' or 'BONK / SOL 0.25%'. Returns None if ambiguous or malformed.
    """
    if not pool_name or token_position not in (0, 1):
        return None
    parts = [p.strip() for p in pool_name.split("/") if p.strip()]
    if len(parts) != 2:
        return None
    raw_side = parts[token_position]
    # Strip trailing fee percentage token if present on quote side (e.g. "SOL 0.25%")
    tokens = raw_side.split()
    if not tokens:
        return None
    symbol = tokens[0].strip()
    if not symbol or len(symbol) > 24 or symbol.endswith("%"):
        return None
    return symbol


async def _find_existing_pool(session: AsyncSession, pool_address: str) -> Pool | None:
    return (
        await session.execute(select(Pool).where(Pool.pool_address == pool_address))
    ).scalar_one_or_none()


async def run_pool_discovery_job(
    ctx: IngestionContext,
    handle: JobRunHandle,
) -> PoolDiscoveryOutcome:
    """Run a bounded GeckoTerminal pool discovery sweep and register pools for probation."""
    if ctx.onchain is None:
        raise RuntimeError("OnchainProvider is not configured on IngestionContext")

    disc_cfg, policy = _resolve_configs(ctx)
    network = ctx.watchlist.network
    pacer = ctx.get_pacer("onchain")

    pages_fetched = 0
    pools_seen = 0
    duplicates_skipped = 0
    new_pools_registered = 0
    existing_pools_updated = 0
    entered_probation = 0
    probation_capacity_full = 0
    structurally_excluded = 0
    reactivated_from_inactive = 0
    snapshots_written = 0
    snapshots_skipped_older = 0

    run_started_at = utc_now()

    # 1. Evict expired probation pools first so stale entries free bounded slots.
    async with ctx.session_factory() as session:
        probation_expired_evicted = await evict_expired_probation_pools(
            session, now_utc=run_started_at
        )
        active_probation_count = await count_active_probation_pools(session)
        await session.commit()

    # Track pools already processed across multiple discovery endpoints in this run.
    processed_addresses: set[str] = set()

    for endpoint_type in disc_cfg.sources:
        fetch_started_at = utc_now()
        try:
            sweep = await ctx.onchain.gt_discover_pools_paginated(
                network=network,
                endpoint_type=endpoint_type,
                max_pages=disc_cfg.max_pages,
                max_results=disc_cfg.max_results,
                pacer=pacer,
            )
        except Exception as exc:
            handle.record_error(
                f"pool_discovery[{endpoint_type}]: {type(exc).__name__}: {exc}"
            )
            continue

        handle.requests_made += len(sweep.pages)
        pages_fetched += len(sweep.pages)
        duplicates_skipped += sweep.duplicates_skipped

        # Persist raw payload per page for exact provenance.
        page_to_raw_id: dict[int, int] = {}
        for page_res in sweep.pages:
            raw_id = await handle.persist_raw_response(
                endpoint=page_res.endpoint,
                payload=page_res.response,
                http_status=200,
                request_params=page_res.request_params,
            )
            page_to_raw_id[page_res.page] = raw_id

        discovery_source_label = f"geckoterminal_{endpoint_type}"

        async with ctx.session_factory() as session:
            for entry in sweep.entries:
                if entry.pool_address in processed_addresses:
                    duplicates_skipped += 1
                    continue
                processed_addresses.add(entry.pool_address)
                pools_seen += 1

                try:
                    res = normalize_onchain_pool_resource(
                        entry.resource,
                        fetch_started_at=fetch_started_at,
                        network=network,
                    )
                except NormalizationError as exc:
                    handle.record_error(f"pool_discovery[{entry.pool_address}]: {exc}")
                    continue

                base_tp = next((tp for tp in res.token_pools if tp.token_position == 0), None)
                quote_tp = next((tp for tp in res.token_pools if tp.token_position == 1), None)
                base_mint = base_tp.mint_address if base_tp is not None else None
                quote_mint = quote_tp.mint_address if quote_tp is not None else None

                struct_ok, struct_reason = validate_pool_structure(
                    pool_address=res.pool.pool_address,
                    base_mint=base_mint,
                    quote_mint=quote_mint,
                    dex_slug=res.pool.dex_slug,
                    policy=policy,
                )

                # Skip completely invalid addresses that cannot be persisted safely.
                if struct_reason == "invalid_pool_address":
                    structurally_excluded += 1
                    continue

                raw_id = page_to_raw_id.get(entry.page)
                existing_pool = await _find_existing_pool(session, res.pool.pool_address)

                dex_id = None
                if res.dex is not None:
                    dex = await upsert_dex(session, slug=res.dex.slug, name=res.dex.name)
                    dex_id = dex.id

                pool = await upsert_pool(
                    session,
                    pool_address=res.pool.pool_address,
                    dex_id=dex_id,
                    network=res.pool.network,
                    name=res.pool.name,
                    pool_fee_pct=res.pool.pool_fee_pct,
                    pool_created_at=res.pool.pool_created_at,
                    discovery_source=discovery_source_label,
                    discovered_at=fetch_started_at,
                    monitoring_status="discovered",
                    monitoring_tier=None,
                )

                # Persist valid constituent assets & token_pool links without overwriting
                # existing authoritative metadata or watchlist flags.
                for tp in res.token_pools:
                    if not tp.mint_address or len(tp.mint_address) > 64:
                        continue
                    inferred_symbol = extract_token_symbol_from_pool_name(
                        res.pool.name,
                        token_position=tp.token_position,
                    )
                    asset = await upsert_asset(
                        session,
                        mint_address=tp.mint_address,
                        symbol=inferred_symbol,
                        name=inferred_symbol,
                        discovery_source=discovery_source_label,
                        discovered_at=fetch_started_at,
                        is_watchlist=False,
                    )
                    await link_token_pool(
                        session,
                        asset_id=asset.id,
                        pool_id=pool.id,
                        token_position=tp.token_position,
                    )

                is_new = existing_pool is None
                prior_last_observed = pool.last_observed_at

                # Guard against overwriting newer observations with older discovery data,
                # and require a strictly newer observation (and post-failure fetch time)
                # before advancing lifecycle state or clearing failure/backoff state.
                should_write_snapshot = (
                    prior_last_observed is None or res.snapshot.observed_at >= prior_last_observed
                )
                is_strictly_newer_observation = (
                    prior_last_observed is None or res.snapshot.observed_at > prior_last_observed
                ) and (pool.last_failure_at is None or fetch_started_at > pool.last_failure_at)

                if is_new:
                    new_pools_registered += 1
                    if not struct_ok:
                        pool.monitoring_status = "excluded"
                        pool.monitoring_tier = None
                        pool.exclusion_reason = struct_reason
                        pool.last_attempted_at = fetch_started_at
                        if should_write_snapshot:
                            pool.last_observed_at = res.snapshot.observed_at
                        structurally_excluded += 1
                    elif active_probation_count < policy.max_probation_pools:
                        apply_probation_entry(
                            pool,
                            now_utc=fetch_started_at,
                            observed_at=res.snapshot.observed_at,
                            policy=policy,
                        )
                        active_probation_count += 1
                        entered_probation += 1
                    else:
                        # Probation cap reached: keep pool registered as `discovered`.
                        pool.monitoring_status = "discovered"
                        pool.monitoring_tier = None
                        pool.last_attempted_at = fetch_started_at
                        if should_write_snapshot:
                            pool.last_observed_at = res.snapshot.observed_at
                        probation_capacity_full += 1
                else:
                    existing_pools_updated += 1
                    if pool.monitoring_status == "discovered":
                        if not struct_ok:
                            pool.monitoring_status = "excluded"
                            pool.monitoring_tier = None
                            pool.exclusion_reason = struct_reason
                            structurally_excluded += 1
                        elif active_probation_count < policy.max_probation_pools:
                            apply_probation_entry(
                                pool,
                                now_utc=fetch_started_at,
                                observed_at=res.snapshot.observed_at if is_strictly_newer_observation else None,
                                policy=policy,
                            )
                            active_probation_count += 1
                            entered_probation += 1
                        else:
                            probation_capacity_full += 1
                    elif pool.monitoring_status == "probation" and is_strictly_newer_observation:
                        # Preserve existing probation_started_at / probation_expires_at; only
                        # accumulate observations & evaluate promotion on strictly newer data.
                        outcome_label = evaluate_pool_after_successful_observation(
                            pool,
                            observed_at=res.snapshot.observed_at,
                            attempted_at=fetch_started_at,
                            base_price_usd=res.snapshot.pool_base_price_usd,
                            liquidity_usd=res.snapshot.pool_liquidity_usd,
                            volume_24h_usd=res.snapshot.pool_volume_24h_usd,
                            buys_24h=res.snapshot.buys_24h,
                            sells_24h=res.snapshot.sells_24h,
                            policy=policy,
                        )
                        if outcome_label in ("promoted_to_eligible", "probation_expired"):
                            active_probation_count = max(0, active_probation_count - 1)
                    elif (
                        pool.monitoring_status == "inactive"
                        and struct_ok
                        and is_strictly_newer_observation
                        and active_probation_count < policy.max_probation_pools
                    ):
                        # Reactivation requires an explicit, strictly newer qualifying observation.
                        if reactivate_inactive_pool(
                            pool,
                            observed_at=res.snapshot.observed_at,
                            attempted_at=fetch_started_at,
                            base_price_usd=res.snapshot.pool_base_price_usd,
                            liquidity_usd=res.snapshot.pool_liquidity_usd,
                            volume_24h_usd=res.snapshot.pool_volume_24h_usd,
                            buys_24h=res.snapshot.buys_24h,
                            sells_24h=res.snapshot.sells_24h,
                            policy=policy,
                        ):
                            active_probation_count += 1
                            entered_probation += 1
                            reactivated_from_inactive += 1
                    elif (
                        pool.monitoring_status in ("eligible", "monitored")
                        and is_strictly_newer_observation
                    ):
                        # Preserve authoritative status; advance observation only on strictly newer data.
                        evaluate_pool_after_successful_observation(
                            pool,
                            observed_at=res.snapshot.observed_at,
                            attempted_at=fetch_started_at,
                            base_price_usd=res.snapshot.pool_base_price_usd,
                            liquidity_usd=res.snapshot.pool_liquidity_usd,
                            volume_24h_usd=res.snapshot.pool_volume_24h_usd,
                            buys_24h=res.snapshot.buys_24h,
                            sells_24h=res.snapshot.sells_24h,
                            policy=policy,
                        )
                    # Note: `excluded` pools are never silently un-excluded or reset by rediscovery.

                if should_write_snapshot:
                    await upsert_pool_snapshot(
                        session,
                        **res.snapshot.to_repository_kwargs(
                            pool_id=pool.id,
                            ingestion_run_id=handle.run_id,
                            raw_api_response_id=raw_id,
                        ),
                    )
                    snapshots_written += 1
                else:
                    snapshots_skipped_older += 1

                handle.records_written += 1

            await session.commit()

    coingecko_trending_candidates = 0
    coingecko_gainers_losers_candidates = 0
    coingecko_signals_verified = 0
    coingecko_signals_excluded = 0
    coingecko_verified_without_pools = 0
    coingecko_matching_pools_discovered = 0
    if ctx.coingecko is not None:
        try:
            signals_outcome = await run_coingecko_discovery_signals_job(ctx, handle)
            coingecko_trending_candidates = signals_outcome.trending_raw_count
            coingecko_gainers_losers_candidates = signals_outcome.gainers_losers_raw_count
            coingecko_signals_verified = signals_outcome.verified_solana_candidates
            coingecko_signals_excluded = signals_outcome.excluded_non_solana
            coingecko_verified_without_pools = signals_outcome.verified_tokens_without_pools
            coingecko_matching_pools_discovered = signals_outcome.matching_pools_discovered

            if signals_outcome.discovered_pool_resources:
                sig_fetch_at = utc_now()
                sig_source_label = "coingecko_discovery_signals"
                async with ctx.session_factory() as session:
                    for _verified_mint, pool_resource in signals_outcome.discovered_pool_resources:
                        pool_attrs = (
                            pool_resource.get("attributes")
                            if isinstance(pool_resource.get("attributes"), dict)
                            else {}
                        )
                        pool_addr = str(pool_attrs.get("address") or "").strip()
                        if not pool_addr:
                            res_id = str(pool_resource.get("id") or "")
                            if res_id.startswith("solana_"):
                                pool_addr = res_id.removeprefix("solana_").strip()
                        if not pool_addr:
                            continue
                        if pool_addr in processed_addresses:
                            duplicates_skipped += 1
                            continue
                        processed_addresses.add(pool_addr)
                        pools_seen += 1

                        try:
                            res = normalize_onchain_pool_resource(
                                pool_resource,
                                network=network,
                                fetch_started_at=sig_fetch_at,
                                source=sig_source_label,
                            )
                        except NormalizationError:
                            handle.records_failed += 1
                            continue

                        struct_ok, struct_reason = validate_pool_structure(
                            pool_address=res.pool.pool_address,
                            network=res.pool.network,
                            dex_slug=res.dex.slug if res.dex else None,
                            token_mints=[tp.mint_address for tp in res.token_pools],
                        )

                        existing_pool = await _find_existing_pool(session, res.pool.pool_address)
                        dex_id = None
                        if res.dex is not None:
                            dex = await upsert_dex(session, slug=res.dex.slug, name=res.dex.name)
                            dex_id = dex.id

                        pool = await upsert_pool(
                            session,
                            pool_address=res.pool.pool_address,
                            dex_id=dex_id,
                            network=res.pool.network,
                            name=res.pool.name,
                            pool_fee_pct=res.pool.pool_fee_pct,
                            pool_created_at=res.pool.pool_created_at,
                            discovery_source=sig_source_label,
                            discovered_at=sig_fetch_at,
                            monitoring_status="discovered",
                            monitoring_tier=None,
                        )

                        for tp in res.token_pools:
                            if not tp.mint_address or len(tp.mint_address) > 64:
                                continue
                            asset = await upsert_asset(
                                session,
                                mint_address=tp.mint_address,
                                discovery_source=sig_source_label,
                                discovered_at=sig_fetch_at,
                                is_watchlist=False,
                            )
                            await link_token_pool(
                                session,
                                asset_id=asset.id,
                                pool_id=pool.id,
                                token_position=tp.token_position,
                            )

                        is_new = existing_pool is None
                        prior_last_observed = pool.last_observed_at
                        should_write_snapshot = (
                            prior_last_observed is None
                            or res.snapshot.observed_at >= prior_last_observed
                        )
                        is_strictly_newer_observation = (
                            prior_last_observed is None
                            or res.snapshot.observed_at > prior_last_observed
                        ) and (
                            pool.last_failure_at is None or sig_fetch_at > pool.last_failure_at
                        )

                        if is_new:
                            new_pools_registered += 1
                            if not struct_ok:
                                pool.monitoring_status = "excluded"
                                pool.monitoring_tier = None
                                pool.exclusion_reason = struct_reason
                                pool.last_attempted_at = sig_fetch_at
                                if should_write_snapshot:
                                    pool.last_observed_at = res.snapshot.observed_at
                                structurally_excluded += 1
                            elif active_probation_count < policy.max_probation_pools:
                                apply_probation_entry(
                                    pool,
                                    now_utc=sig_fetch_at,
                                    observed_at=res.snapshot.observed_at,
                                    policy=policy,
                                )
                                active_probation_count += 1
                                entered_probation += 1
                            else:
                                pool.monitoring_status = "discovered"
                                pool.monitoring_tier = None
                                pool.last_attempted_at = sig_fetch_at
                                if should_write_snapshot:
                                    pool.last_observed_at = res.snapshot.observed_at
                                probation_capacity_full += 1
                        else:
                            existing_pools_updated += 1
                            if pool.monitoring_status == "discovered":
                                if not struct_ok:
                                    pool.monitoring_status = "excluded"
                                    pool.monitoring_tier = None
                                    pool.exclusion_reason = struct_reason
                                    structurally_excluded += 1
                                elif active_probation_count < policy.max_probation_pools:
                                    apply_probation_entry(
                                        pool,
                                        now_utc=sig_fetch_at,
                                        observed_at=(
                                            res.snapshot.observed_at
                                            if is_strictly_newer_observation
                                            else None
                                        ),
                                        policy=policy,
                                    )
                                    active_probation_count += 1
                                    entered_probation += 1
                                else:
                                    probation_capacity_full += 1
                            elif (
                                pool.monitoring_status == "probation"
                                and is_strictly_newer_observation
                            ):
                                outcome_label = evaluate_pool_after_successful_observation(
                                    pool,
                                    observed_at=res.snapshot.observed_at,
                                    attempted_at=sig_fetch_at,
                                    base_price_usd=res.snapshot.pool_base_price_usd,
                                    liquidity_usd=res.snapshot.pool_liquidity_usd,
                                    volume_24h_usd=res.snapshot.pool_volume_24h_usd,
                                    buys_24h=res.snapshot.buys_24h,
                                    sells_24h=res.snapshot.sells_24h,
                                    policy=policy,
                                )
                                if outcome_label in ("promoted_to_eligible", "probation_expired"):
                                    active_probation_count = max(0, active_probation_count - 1)
                            elif (
                                pool.monitoring_status == "inactive"
                                and struct_ok
                                and is_strictly_newer_observation
                            ):
                                reactivate_inactive_pool(
                                    pool,
                                    now_utc=sig_fetch_at,
                                    observed_at=res.snapshot.observed_at,
                                    policy=policy,
                                )
                                active_probation_count += 1
                                reactivated_from_inactive += 1

                        if should_write_snapshot:
                            await upsert_pool_snapshot(
                                session,
                                **res.snapshot.to_repository_kwargs(
                                    pool_id=pool.id,
                                    ingestion_run_id=handle.run_id,
                                    raw_api_response_id=None,
                                ),
                            )
                            snapshots_written += 1
                        else:
                            snapshots_skipped_older += 1

                        handle.records_written += 1

                    await session.commit()
        except Exception:
            # Isolate optional CoinGecko candidate-signal enrichment from core pool discovery
            pass

    return PoolDiscoveryOutcome(
        pages_fetched=pages_fetched,
        pools_seen=pools_seen,
        duplicates_skipped=duplicates_skipped,
        new_pools_registered=new_pools_registered,
        existing_pools_updated=existing_pools_updated,
        entered_probation=entered_probation,
        probation_capacity_full=probation_capacity_full,
        probation_expired_evicted=probation_expired_evicted,
        structurally_excluded=structurally_excluded,
        reactivated_from_inactive=reactivated_from_inactive,
        snapshots_written=snapshots_written,
        snapshots_skipped_older=snapshots_skipped_older,
        coingecko_trending_candidates=coingecko_trending_candidates,
        coingecko_gainers_losers_candidates=coingecko_gainers_losers_candidates,
        coingecko_signals_verified=coingecko_signals_verified,
        coingecko_signals_excluded=coingecko_signals_excluded,
        coingecko_verified_without_pools=coingecko_verified_without_pools,
        coingecko_matching_pools_discovered=coingecko_matching_pools_discovered,
    )
