"""Manual ingestion job: CoinGecko crypto news items."""

from backend.ingestion.context import IngestionContext
from backend.ingestion.normalizers.news import normalize_coingecko_news
from backend.ingestion.runner import JobRunHandle
from backend.repositories.snapshots import upsert_news_items


async def run_news_job(ctx: IngestionContext, handle: JobRunHandle) -> None:
    """Fetch CoinGecko news page 1, persist raw response, and upsert `news_items`."""
    if ctx.coingecko is None:
        raise RuntimeError("CoinGeckoProvider is not configured on IngestionContext")

    pacer = ctx.get_pacer("coingecko")
    async with pacer.slot():
        handle.requests_made += 1
        response = await ctx.coingecko.get_news(page=1)

    raw_id = await handle.persist_raw_response(
        endpoint="GET /news",
        payload=response,
        http_status=200,
        request_params={"page": 1},
    )

    normalized = normalize_coingecko_news(response)
    async with ctx.session_factory() as session:
        written = await upsert_news_items(
            session,
            [
                item.to_repository_row(
                    ingestion_run_id=handle.run_id,
                    raw_api_response_id=raw_id,
                )
                for item in normalized
            ],
        )
        await session.commit()

    handle.records_written += written
