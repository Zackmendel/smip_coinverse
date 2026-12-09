"""Manual ingestion job: Solana RPC token supply metadata."""

from backend.ingestion.context import IngestionContext
from backend.ingestion.jobs.registry import ensure_watchlist_registry
from backend.ingestion.normalizers.supply import normalize_solana_token_supply
from backend.ingestion.runner import JobRunHandle
from backend.repositories.registry import upsert_asset


async def run_supply_job(ctx: IngestionContext, handle: JobRunHandle) -> None:
    """Fetch Solana RPC `getTokenSupply` for each watchlist asset and update `assets`.

    Note: For wrapped SOL (WSOL, `So111111...`), `normalize_solana_token_supply`
    explicitly flags `supply_scope='wrapped_mint_only'` so wrapped mint supply
    is never confused with native/circulating SOL supply.
    """
    if ctx.solana is None:
        raise RuntimeError("SolanaRPCProvider is not configured on IngestionContext")

    async with ctx.session_factory() as session:
        await ensure_watchlist_registry(session, ctx)
        await session.commit()

    pacer = ctx.get_pacer("solana_rpc")
    for asset_cfg in ctx.watchlist.assets:
        try:
            async with pacer.slot():
                handle.requests_made += 1
                response = await ctx.solana.sol_get_token_supply(asset_cfg.mint_address)

            await handle.persist_raw_response(
                endpoint="POST getTokenSupply",
                payload=response,
                http_status=200,
                request_params={
                    "mint_address": asset_cfg.mint_address,
                    "supply_semantics": asset_cfg.supply_semantics,
                },
            )

            normalized = normalize_solana_token_supply(
                response,
                mint_address=asset_cfg.mint_address,
                is_wrapped_native=asset_cfg.is_wrapped_native,
            )

            async with ctx.session_factory() as session:
                await upsert_asset(
                    session,
                    mint_address=normalized.mint_address,
                    decimals=normalized.decimals,
                    total_supply=normalized.total_supply,
                )
                await session.commit()
            handle.records_written += 1
        except Exception as exc:
            handle.record_error(f"supply[{asset_cfg.symbol}]: {type(exc).__name__}: {exc}")
