"""Manual ingestion job: On-Chain / GeckoTerminal multi-pool metadata and snapshots."""

from backend.ingestion.context import IngestionContext
from backend.ingestion.jobs.registry import ensure_watchlist_registry
from backend.ingestion.normalizers.pools import normalize_onchain_multi_pools
from backend.ingestion.runner import JobRunHandle, utc_now
from backend.repositories.registry import (
    link_token_pool,
    upsert_asset,
    upsert_dex,
    upsert_pool,
)
from backend.repositories.snapshots import upsert_pool_snapshot


async def run_pools_job(ctx: IngestionContext, handle: JobRunHandle) -> None:
    """Fetch batched pool snapshots via `gt_get_multi_pools` and persist with raw traceability."""
    if ctx.onchain is None:
        raise RuntimeError("OnchainProvider is not configured on IngestionContext")

    if not ctx.watchlist.pools:
        return

    from backend.pipeline.locks import acquire_pool_ingestion_lock

    async with acquire_pool_ingestion_lock(ctx.session_factory) as acquired:
        if not acquired:
            handle.record_error("pools: skipped because pool ingestion lock is held by another job")
            return

        async with ctx.session_factory() as session:
            mint_to_id, _, _ = await ensure_watchlist_registry(session, ctx)
            await session.commit()

        pool_addresses = [p.pool_address for p in ctx.watchlist.pools]
        pacer = ctx.get_pacer("onchain")

        fetch_started_at = utc_now()
        async with pacer.slot():
            handle.requests_made += 1
            response = await ctx.onchain.gt_get_multi_pools(
                network=ctx.watchlist.network,
                pool_addresses=pool_addresses,
            )

        raw_id = await handle.persist_raw_response(
            endpoint=f"GET /onchain/networks/{ctx.watchlist.network}/pools/multi/{{addresses}}",
            payload=response,
            http_status=200,
            request_params={"network": ctx.watchlist.network, "pool_addresses": pool_addresses},
        )

        normalized_resources = normalize_onchain_multi_pools(
            response,
            fetch_started_at=fetch_started_at,
            network=ctx.watchlist.network,
        )

        async with ctx.session_factory() as session:
            written = 0
            for res in normalized_resources:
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
                )

                for tp in res.token_pools:
                    asset_id = mint_to_id.get(tp.mint_address)
                    if asset_id is None:
                        asset = await upsert_asset(session, mint_address=tp.mint_address)
                        asset_id = asset.id
                        mint_to_id[tp.mint_address] = asset_id
                    await link_token_pool(
                        session,
                        asset_id=asset_id,
                        pool_id=pool.id,
                        token_position=tp.token_position,
                    )

                await upsert_pool_snapshot(
                    session,
                    **res.snapshot.to_repository_kwargs(
                        pool_id=pool.id,
                        ingestion_run_id=handle.run_id,
                        raw_api_response_id=raw_id,
                    ),
                )
                written += 1

            await session.commit()

        handle.records_written += written
