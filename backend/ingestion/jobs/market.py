"""Manual ingestion job: CoinGecko aggregated token market snapshots."""

from backend.ingestion.context import IngestionContext
from backend.ingestion.jobs.registry import ensure_watchlist_registry
from backend.ingestion.normalizers.market import (
    normalize_coingecko_coin_markets,
    normalize_coingecko_simple_token_price,
)
from backend.ingestion.runner import JobRunHandle, utc_now
from backend.repositories.snapshots import upsert_token_market_snapshot


async def run_market_job(ctx: IngestionContext, handle: JobRunHandle) -> None:
    """Fetch aggregated token market data from CoinGecko and persist `token_market_snapshots`.

    - Assets with a verified `coingecko_id` use verified `get_coin_markets`.
    - Assets without a `coingecko_id` use verified `get_simple_token_price`
      (price-only fallback; missing market_cap/fdv/volume/change stay NULL).
    """
    if ctx.coingecko is None:
        raise RuntimeError("CoinGeckoProvider is not configured on IngestionContext")

    async with ctx.session_factory() as session:
        mint_to_id, cg_to_id, _ = await ensure_watchlist_registry(session, ctx)
        await session.commit()

    pacer = ctx.get_pacer("coingecko")

    # 1. Verified /coins/markets for assets with coingecko_id
    cg_ids = [a.coingecko_id for a in ctx.watchlist.assets if a.coingecko_id]
    if cg_ids:
        try:
            ids_param = ",".join(cg_ids)
            fetch_started_at = utc_now()
            async with pacer.slot():
                handle.requests_made += 1
                response = await ctx.coingecko.get_coin_markets(vs_currency="usd", ids=ids_param)

            raw_id = await handle.persist_raw_response(
                endpoint="GET /coins/markets",
                payload=response,
                http_status=200,
                request_params={"vs_currency": "usd", "ids": ids_param},
            )

            normalized_rows = normalize_coingecko_coin_markets(
                response,
                fetch_started_at=fetch_started_at,
                coingecko_id_to_asset_id=cg_to_id,
            )

            async with ctx.session_factory() as session:
                written = 0
                for row in normalized_rows:
                    if row.asset_id is None:
                        continue
                    await upsert_token_market_snapshot(
                        session,
                        **row.to_repository_kwargs(
                            ingestion_run_id=handle.run_id,
                            raw_api_response_id=raw_id,
                        ),
                    )
                    written += 1
                await session.commit()
            handle.records_written += written
        except Exception as exc:
            handle.record_error(f"market[coins/markets]: {type(exc).__name__}: {exc}")

    # 2. Verified /simple/token_price/solana price-only fallback for assets without coingecko_id
    fallback_mints = [a.mint_address for a in ctx.watchlist.assets if not a.coingecko_id]
    if fallback_mints:
        try:
            addrs_param = ",".join(fallback_mints)
            fetch_started_at = utc_now()
            async with pacer.slot():
                handle.requests_made += 1
                response = await ctx.coingecko.get_simple_token_price(
                    platform_id="solana",
                    contract_addresses=addrs_param,
                    vs_currencies="usd",
                )

            raw_id = await handle.persist_raw_response(
                endpoint="GET /simple/token_price/solana",
                payload=response,
                http_status=200,
                request_params={"platform_id": "solana", "contract_addresses": addrs_param, "vs_currencies": "usd"},
            )

            normalized_rows = normalize_coingecko_simple_token_price(
                response,
                fetch_started_at=fetch_started_at,
                mint_to_asset_id=mint_to_id,
            )

            async with ctx.session_factory() as session:
                written = 0
                for row in normalized_rows:
                    if row.asset_id is None:
                        continue
                    await upsert_token_market_snapshot(
                        session,
                        **row.to_repository_kwargs(
                            ingestion_run_id=handle.run_id,
                            raw_api_response_id=raw_id,
                        ),
                    )
                    written += 1
                await session.commit()
            handle.records_written += written
        except Exception as exc:
            handle.record_error(f"market[simple/token_price]: {type(exc).__name__}: {exc}")
