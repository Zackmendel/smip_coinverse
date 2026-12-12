"""Manual ingestion job: On-Chain pool details bundle (pool snapshot + OHLCV + trades).

Runs conservatively 1 pool bundle at a time (`onchain_pool_details` pacer,
max_concurrency=1) because `gt_get_pool_details` internally makes 3 concurrent
HTTP requests per pool.
"""

from backend.ingestion.context import IngestionContext
from backend.ingestion.jobs.registry import ensure_watchlist_registry
from backend.ingestion.normalizers.pools import normalize_onchain_pool_details_bundle
from backend.ingestion.runner import JobRunHandle, utc_now
from backend.repositories.registry import upsert_dex, upsert_pool
from backend.repositories.snapshots import (
    upsert_ohlcv_candles,
    upsert_pool_snapshot,
    upsert_pool_trades,
)


async def run_pool_details_job(ctx: IngestionContext, handle: JobRunHandle) -> None:
    """Fetch pool_info + OHLCV (aggregate=1) + trades per tracked pool sequentially."""
    if ctx.onchain is None:
        raise RuntimeError("OnchainProvider is not configured on IngestionContext")

    if not ctx.watchlist.pools:
        return

    from backend.pipeline.locks import acquire_pool_ingestion_lock

    async with acquire_pool_ingestion_lock(ctx.session_factory) as acquired:
        if not acquired:
            handle.record_error("pool_details: skipped because pool ingestion lock is held by another job")
            return

        async with ctx.session_factory() as session:
            await ensure_watchlist_registry(session, ctx)
            await session.commit()

        pacer = ctx.get_pacer("onchain_pool_details")
        network = ctx.watchlist.network

        for pool_cfg in ctx.watchlist.pools:
            try:
                fetch_started_at = utc_now()
                async with pacer.slot():
                    # gt_get_pool_details issues 3 underlying HTTP calls internally
                    handle.requests_made += 3
                    bundle = await ctx.onchain.gt_get_pool_details(
                        network=network,
                        pool_address=pool_cfg.pool_address,
                        timeframe="hour",
                        aggregate=1,
                    )

                pool_info_raw_id = await handle.persist_raw_response(
                    endpoint=f"GET /onchain/networks/{network}/pools/{{address}}",
                    payload=bundle.pool_info,
                    http_status=200,
                    request_params={"network": network, "pool_address": pool_cfg.pool_address},
                )
                ohlcv_raw_id = await handle.persist_raw_response(
                    endpoint=f"GET /onchain/networks/{network}/pools/{{address}}/ohlcv/hour",
                    payload=bundle.ohlcv,
                    http_status=200,
                    request_params={"network": network, "pool_address": pool_cfg.pool_address, "timeframe": "hour", "aggregate": 1},
                )
                trades_raw_id = await handle.persist_raw_response(
                    endpoint=f"GET /onchain/networks/{network}/pools/{{address}}/trades",
                    payload=bundle.trades,
                    http_status=200,
                    request_params={"network": network, "pool_address": pool_cfg.pool_address},
                )

                normalized = normalize_onchain_pool_details_bundle(
                    bundle,
                    fetch_started_at=fetch_started_at,
                    timeframe="hour",
                    aggregate=1,
                    network=network,
                )

                async with ctx.session_factory() as session:
                    res = normalized.pool_resource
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
                    pool.last_deep_detail_attempted_at = fetch_started_at

                    await upsert_pool_snapshot(
                        session,
                        **res.snapshot.to_repository_kwargs(
                            pool_id=pool.id,
                            ingestion_run_id=handle.run_id,
                            raw_api_response_id=pool_info_raw_id,
                        ),
                    )
                    candles_written = await upsert_ohlcv_candles(
                        session,
                        [
                            c.to_repository_row(
                                pool_id=pool.id,
                                ingestion_run_id=handle.run_id,
                                raw_api_response_id=ohlcv_raw_id,
                            )
                            for c in normalized.candles
                        ],
                    )
                    trades_written = await upsert_pool_trades(
                        session,
                        [
                            t.to_repository_row(
                                pool_id=pool.id,
                                ingestion_run_id=handle.run_id,
                                raw_api_response_id=trades_raw_id,
                            )
                            for t in normalized.trades
                        ],
                    )
                    await session.commit()

                handle.records_written += 1 + candles_written + trades_written
            except Exception as exc:
                handle.record_error(f"pool_details[{pool_cfg.pool_address}]: {type(exc).__name__}: {exc}")
