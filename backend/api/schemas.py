"""Pydantic v2 response schemas for SMIP read-only REST API.

All financial quantities use Python `Decimal` (serialized as exact decimal
strings in JSON by Pydantic v2 — never converted to float). All timestamps are
timezone-aware UTC datetimes.
"""

from datetime import datetime
from decimal import Decimal
import re
from typing import Any, Generic, Literal, TypeVar
import uuid
from pydantic import BaseModel, ConfigDict, Field, field_validator

_LEGACY_TELEGRAM_REF_RE = re.compile(r"^telegram:(-?\d+|@[^:]+):(\d+)$")

T = TypeVar("T")


class PaginationMeta(BaseModel):
    total: int
    limit: int
    offset: int


class PaginatedResponse(BaseModel, Generic[T]):
    items: list[T]
    pagination: PaginationMeta


class HealthResponse(BaseModel):
    status: str
    database: str
    latency_ms: float
    timestamp: datetime


class TokenMarketSnapshotOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    asset_id: uuid.UUID
    ingestion_run_id: uuid.UUID | None = None
    raw_api_response_id: int | None = None
    aggregated_price_usd: Decimal | None = None
    aggregated_market_cap_usd: Decimal | None = None
    aggregated_fdv_usd: Decimal | None = None
    aggregated_volume_24h_usd: Decimal | None = None
    price_change_24h_pct: Decimal | None = None
    source: str
    observed_at: datetime
    ingested_at: datetime


class PoolSnapshotOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    pool_id: uuid.UUID
    ingestion_run_id: uuid.UUID | None = None
    raw_api_response_id: int | None = None
    pool_base_price_usd: Decimal | None = None
    pool_quote_price_usd: Decimal | None = None
    pool_liquidity_usd: Decimal | None = None
    pool_volume_24h_usd: Decimal | None = None
    pool_volume_1h_usd: Decimal | None = None
    pool_fdv_usd: Decimal | None = None
    pool_market_cap_usd: Decimal | None = None
    buys_24h: int | None = None
    sells_24h: int | None = None
    unique_traders_24h: int | None = None
    price_change_24h_pct: Decimal | None = None
    locked_liquidity_pct: Decimal | None = None
    source: str
    observed_at: datetime
    ingested_at: datetime


class DexOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    name: str


class AssetSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    mint_address: str
    coingecko_id: str | None = None
    symbol: str | None = None
    name: str | None = None
    decimals: int | None = None
    total_supply: Decimal | None = None
    is_active: bool
    latest_market_snapshot: TokenMarketSnapshotOut | None = None


class AssetPoolLinkOut(BaseModel):
    pool_id: uuid.UUID
    pool_address: str
    name: str | None = None
    network: str
    dex: DexOut | None = None
    token_position: int | None = None
    latest_snapshot: PoolSnapshotOut | None = None


class PoolAssetLinkOut(BaseModel):
    asset_id: uuid.UUID
    mint_address: str
    symbol: str | None = None
    name: str | None = None
    decimals: int | None = None
    token_position: int | None = None


class PoolSummaryOut(BaseModel):
    id: uuid.UUID
    pool_address: str
    network: str
    name: str | None = None
    pool_fee_pct: Decimal | None = None
    pool_created_at: datetime | None = None
    dex: DexOut | None = None
    latest_snapshot: PoolSnapshotOut | None = None


class PoolDetailResponse(PoolSummaryOut):
    assets: list[PoolAssetLinkOut]


class OhlcvCandleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    pool_id: uuid.UUID
    raw_api_response_id: int | None = None
    timeframe: str
    open_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    pool_volume_usd: Decimal
    source: str
    ingested_at: datetime


class PoolTradeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    pool_id: uuid.UUID
    raw_api_response_id: int | None = None
    external_trade_id: str
    tx_hash: str
    block_number: int | None = None
    tx_from_address: str | None = None
    kind: str
    from_token_address: str | None = None
    to_token_address: str | None = None
    from_token_amount: Decimal | None = None
    to_token_amount: Decimal | None = None
    price_from_usd: Decimal | None = None
    price_to_usd: Decimal | None = None
    pool_volume_usd: Decimal | None = None
    is_anomalous: bool
    traded_at: datetime
    source: str
    ingested_at: datetime


class IntelligenceEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    asset_id: uuid.UUID | None = None
    pool_id: uuid.UUID | None = None
    event_type: str
    severity: str
    title: str
    summary: str | None = None
    metrics_json: dict[str, Any]
    source: str
    dedupe_key: str
    detected_at: datetime
    significance_score: Decimal | None = None
    significance_tier: str | None = None
    rule_version: str = "v1"
    observation_window_start: datetime | None = None
    observation_window_end: datetime | None = None
    event_group_key: str | None = None
    confidence_meta: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class NewsItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    raw_api_response_id: int | None = None
    url: str
    title: str
    source_name: str | None = None
    author: str | None = None
    image_url: str | None = None
    item_type: str | None = None
    related_coin_ids: list[str]
    published_at: datetime | None = None
    source: str
    ingested_at: datetime


class AssetDetailResponse(AssetSummaryOut):
    pools: list[AssetPoolLinkOut]
    recent_events: list[IntelligenceEventOut]
    recent_news: list[NewsItemOut]


class MarketOverviewResponse(BaseModel):
    as_of: datetime
    assets: list[AssetSummaryOut]
    pools: list[PoolSummaryOut]
    recent_events: list[IntelligenceEventOut]


class ReportEvidenceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    report_id: uuid.UUID
    evidence_type: str
    source: str
    record_id: str | None = None
    observed_at: datetime | None = None
    ingested_at: datetime | None = None
    ingestion_run_id: uuid.UUID | None = None
    evidence_snapshot: dict[str, Any]
    source_url: str | None = None
    created_at: datetime


class AiReportSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    scope_type: str
    asset_id: uuid.UUID | None = None
    pool_id: uuid.UUID | None = None
    status: str
    report_type: str = "legacy_v1"
    visibility: str = "internal"
    publication_status: str = "unpublished"
    validation_status: str = "legacy_unverified"
    slug: str | None = None
    version: int = 1
    coverage_start_at: datetime | None = None
    coverage_end_at: datetime | None = None
    published_at: datetime | None = None
    title: str
    model_name: str
    prompt_version: str | None = None
    generated_at: datetime
    updated_at: datetime


class ReportRelationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    report_id: uuid.UUID
    relation_type: str
    related_report_id: uuid.UUID | None = None
    related_report_slug: str | None = None
    related_report_title: str | None = None
    related_report_type: str | None = None
    intelligence_event_id: uuid.UUID | None = None
    asset_id: uuid.UUID | None = None
    pool_id: uuid.UUID | None = None
    news_item_id: int | None = None
    created_at: datetime


class ReportApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    report_id: uuid.UUID
    reviewer: str
    decision: str
    notes: str | None = None
    decided_at: datetime


class ReportPublicationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    report_id: uuid.UUID
    channel: str
    destination: str
    status: str
    external_ref: str | None = None
    published_at: datetime | None = None
    error_message: str | None = None
    created_at: datetime

    @field_validator("external_ref", mode="before")
    @classmethod
    def _sanitize_legacy_chat_id(cls, value: Any) -> Any:
        if isinstance(value, str):
            match = _LEGACY_TELEGRAM_REF_RE.match(value)
            if match:
                return f"telegram:msg:{match.group(2)}"
        return value


class AiReportDetailOut(AiReportSummaryOut):
    report_json: dict[str, Any]
    validation_errors_json: list[Any] = Field(default_factory=list)
    evidence: list[ReportEvidenceOut]
    approvals: list[ReportApprovalOut] = Field(default_factory=list)
    publications: list[ReportPublicationOut] = Field(default_factory=list)
    relations: list[ReportRelationOut] = Field(default_factory=list)


class TelegramStatusResponse(BaseModel):
    channel: str = "telegram"
    configured: bool
    bot_token_configured: bool
    destination_configured: bool
    channel_configured: bool
    private_chat_configured: bool


class TelegramPublishRequest(BaseModel):
    destination: Literal["channel", "private_chat"] = "channel"


class ReportPublishResponse(BaseModel):
    report: AiReportDetailOut
    publication: ReportPublicationOut


class ReportApproveRequest(BaseModel):
    """Temporary local/trusted-network reviewer payload for approving a report.

    NOTE: `reviewer` is a client-supplied local identifier, NOT authenticated identity.
    """

    reviewer: str = Field(min_length=1, max_length=128)
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("reviewer")
    @classmethod
    def _strip_reviewer(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("reviewer must not be blank")
        return cleaned

    @field_validator("notes")
    @classmethod
    def _strip_optional_notes(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class ReportReviewFeedbackRequest(BaseModel):
    """Temporary local/trusted-network reviewer payload requiring non-empty notes.

    Used for `request-changes` and `reject` so every non-approval decision
    preserves an explicit rationale in `report_approvals`.
    NOTE: `reviewer` is a client-supplied local identifier, NOT authenticated identity.
    """

    reviewer: str = Field(min_length=1, max_length=128)
    notes: str = Field(min_length=1, max_length=2000)

    @field_validator("reviewer")
    @classmethod
    def _strip_reviewer(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("reviewer must not be blank")
        return cleaned

    @field_validator("notes")
    @classmethod
    def _strip_required_notes(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("notes must not be blank")
        return cleaned


class ReportReviewActionResponse(BaseModel):
    report: AiReportDetailOut
    approval: ReportApprovalOut | None = None


class PoolLifecycleCountsOut(BaseModel):
    total_pools: int
    discovered: int
    probation: int
    eligible: int
    monitored: int
    inactive: int
    excluded: int


class PoolTierCountsOut(BaseModel):
    tier_1: int
    tier_2: int
    tier_3: int
    unassigned: int


class PoolDiscoveryCoverageOut(BaseModel):
    by_source: dict[str, int]
    associated_assets_count: int
    watchlist_assets_count: int
    watchlist_pools_count: int
    non_watchlist_discovered_pools_count: int


class PoolFreshnessAndHealthOut(BaseModel):
    freshness_tolerance_multiplier: float
    tier_sla_minutes: dict[str, int]
    operational_pools_count: int
    operational_statuses: list[str]
    excluded_from_freshness_statuses: list[str]
    observed_within_sla: int
    stale_pools: int
    never_observed_pools: int
    under_retry_backoff: int
    with_consecutive_failures: int
    latest_observation_at: datetime | None = None
    latest_discovery_at: datetime | None = None
    multi_pool_requests_last_1h: int
    pool_details_bundles_last_1h: int


class PoolConfiguredLimitsOut(BaseModel):
    discovery_sources: list[str]
    discovery_max_pages: int
    discovery_max_results: int
    probation_max_pools: int
    max_multi_pool_requests_per_cycle: int
    max_deep_details_per_cycle: int
    tier1_reserved_slots: int
    tier2_reserved_slots: int
    tier3_reserved_slots: int
    tier1_cadence_minutes: int
    tier2_cadence_minutes: int
    tier3_cadence_minutes: int


class PoolCoverageResponse(BaseModel):
    as_of: datetime
    lifecycle: PoolLifecycleCountsOut
    tiers: PoolTierCountsOut
    discovery: PoolDiscoveryCoverageOut
    freshness_and_health: PoolFreshnessAndHealthOut
    configured_limits: PoolConfiguredLimitsOut
    is_exhaustive: bool
    coverage_note: str

