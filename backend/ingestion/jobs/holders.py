"""Manual ingestion job: On-Chain top holder snapshots (provider_unclassified).

Preserves `subject_type='provider_unclassified'`, `owner_address=None`,
`token_account_address=None`, and `is_lp_or_program=None` (retaining raw
provider `label` without inferring LP/program or wallet ownership).
"""

from backend.ingestion.context import IngestionContext
from backend.ingestion.jobs.registry import ensure_watchlist_registry
from backend.ingestion.normalizers.holders import normalize_onchain_top_holders
from backend.ingestion.runner import JobRunHandle
from backend.repositories.snapshots import upsert_token_holder_snapshots


async def run_holders_job(ctx: IngestionContext, handle: JobRunHandle) -> None:
    """Fetch `gt_get_token_top_holders` for each watchlist asset and upsert snapshots."""
    if ctx.onchain is None:
        raise RuntimeError("OnchainProvider is not configured on IngestionContext")

    async with ctx.session_factory() as session:
        mint_to_id, _, _ = await ensure_watchlist_registry(session, ctx)
        await session.commit()

    pacer = ctx.get_pacer("onchain")
    network = ctx.watchlist.network

    for asset_cfg in ctx.watchlist.assets:
        try:
            async with pacer.slot():
                handle.requests_made += 1
                response = await ctx.onchain.gt_get_token_top_holders(
                    network=network,
                    token_address=asset_cfg.mint_address,
                )

            raw_id = await handle.persist_raw_response(
                endpoint=f"GET /onchain/networks/{network}/tokens/{{address}}/top_holders",
                payload=response,
                http_status=200,
                request_params={"network": network, "token_address": asset_cfg.mint_address},
            )

            normalized = normalize_onchain_top_holders(
                response,
                mint_address=asset_cfg.mint_address,
            )

            asset_id = mint_to_id[asset_cfg.mint_address]
            async with ctx.session_factory() as session:
                written = await upsert_token_holder_snapshots(
                    session,
                    [
                        row.to_repository_row(
                            asset_id=asset_id,
                            ingestion_run_id=handle.run_id,
                            raw_api_response_id=raw_id,
                        )
                        for row in normalized
                    ],
                )
                await session.commit()
            handle.records_written += written
        except Exception as exc:
            handle.record_error(f"holders[{asset_cfg.symbol}]: {type(exc).__name__}: {exc}")
