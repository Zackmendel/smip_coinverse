"""Pure normalizer for CoinGecko news items."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
import uuid

from backend.ingestion.normalizers.coercions import (
    optional_str,
    require_non_empty_str,
    unwrap_model,
)
from backend.ingestion.normalizers.errors import NormalizationError
from backend.ingestion.timestamps import parse_utc_timestamp


@dataclass(frozen=True, slots=True)
class NormalizedNewsItem:
    url: str
    title: str
    source_name: str | None
    author: str | None
    image_url: str | None
    item_type: str | None
    related_coin_ids: tuple[str, ...]
    published_at: datetime | None
    source: str = "coingecko"

    def to_repository_row(
        self,
        *,
        ingestion_run_id: uuid.UUID | None = None,
        raw_api_response_id: int | None = None,
    ) -> dict[str, Any]:
        return {
            "ingestion_run_id": ingestion_run_id,
            "raw_api_response_id": raw_api_response_id,
            "url": self.url,
            "title": self.title,
            "source_name": self.source_name,
            "author": self.author,
            "image_url": self.image_url,
            "item_type": self.item_type,
            "related_coin_ids": list(self.related_coin_ids),
            "published_at": self.published_at,
            "source": self.source,
        }


def normalize_coingecko_news(
    payload: Any,
    *,
    source: str = "coingecko",
) -> list[NormalizedNewsItem]:
    """Normalize `CoinGeckoProvider.get_news` response into `NormalizedNewsItem` list."""
    obj = unwrap_model(payload)
    if isinstance(obj, dict) and "data" in obj:
        items = obj["data"]
    elif isinstance(obj, list):
        items = obj
    else:
        raise NormalizationError("expected dict with 'data' list or list of news items", record_ref="news", field="payload")

    if not isinstance(items, list):
        raise NormalizationError("expected list of news articles", record_ref="news", field="data")

    results: list[NormalizedNewsItem] = []
    for idx, raw_item in enumerate(items):
        ref = f"news[{idx}]"
        if not isinstance(raw_item, dict):
            raise NormalizationError("expected news item dict", record_ref=ref, field="item")

        url = require_non_empty_str(raw_item.get("url"), record_ref=ref, field="url")
        if not (url.startswith("https://") or url.startswith("http://")):
            raise NormalizationError(f"invalid news URL scheme: {url!r}", record_ref=ref, field="url")

        title = require_non_empty_str(raw_item.get("title"), record_ref=ref, field="title")

        posted_raw = raw_item.get("posted_at")
        published_at: datetime | None = None
        if posted_raw is not None:
            try:
                published_at = parse_utc_timestamp(posted_raw, field_name="posted_at")
            except ValueError as exc:
                raise NormalizationError(str(exc), record_ref=ref, field="posted_at") from exc

        related_raw = raw_item.get("related_coin_ids")
        if related_raw is None:
            related_ids: list[str] = []
        elif isinstance(related_raw, list):
            related_ids = []
            for cid_idx, cid in enumerate(related_raw):
                if not isinstance(cid, str) or not cid.strip():
                    raise NormalizationError(
                        f"invalid related_coin_ids[{cid_idx}]: expected non-empty string",
                        record_ref=ref,
                        field="related_coin_ids",
                    )
                related_ids.append(cid.strip())
        else:
            raise NormalizationError("expected list for related_coin_ids", record_ref=ref, field="related_coin_ids")

        results.append(
            NormalizedNewsItem(
                url=url,
                title=title,
                source_name=optional_str(raw_item.get("source_name"), record_ref=ref, field="source_name"),
                author=optional_str(raw_item.get("author"), record_ref=ref, field="author"),
                image_url=optional_str(raw_item.get("image"), record_ref=ref, field="image"),
                item_type=optional_str(raw_item.get("type"), record_ref=ref, field="type"),
                related_coin_ids=tuple(related_ids),
                published_at=published_at,
                source=source,
            )
        )

    return results
