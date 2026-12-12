"""Canonical V2.3 report taxonomy, reporting windows, deterministic trigger keys, and permanent slugs."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from typing import Literal
import uuid

from backend.ingestion.timestamps import require_utc_datetime

ReportScope = Literal["ecosystem", "market", "asset", "pool"]
ReportType = Literal[
    "daily_brief",
    "market_update_6h",
    "weekly_review",
    "volume_anomalies",
    "liquidity_watch",
    "market_movers",
    "emerging_tokens",
    "price_movement",
    "onchain_activity",
    "token_research",
    "legacy_v1",
]
ReportTier = Literal["primary", "secondary", "legacy"]
ReportVisibility = Literal["public", "internal", "private"]
PublicationStatus = Literal["unpublished", "published", "withheld"]
ValidationStatus = Literal["pending", "passed", "failed", "legacy_unverified"]
ReportRelationType = Literal[
    "synthesises_report",
    "references_event",
    "covers_asset",
    "covers_pool",
    "references_news",
]

PRIMARY_REPORT_TYPES: frozenset[str] = frozenset(
    {"daily_brief", "market_update_6h", "weekly_review"}
)
SECONDARY_REPORT_TYPES: frozenset[str] = frozenset(
    {
        "volume_anomalies",
        "liquidity_watch",
        "market_movers",
        "emerging_tokens",
        "price_movement",
        "onchain_activity",
        "token_research",
    }
)
V2_PUBLIC_REPORT_TYPES: frozenset[str] = PRIMARY_REPORT_TYPES | SECONDARY_REPORT_TYPES

V2_PROMPT_VERSION = "smip-report-v2.0"

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True, slots=True)
class ReportTemplateSpec:
    """Declarative specification for a canonical SMIP report type."""

    report_type: ReportType
    tier: ReportTier
    default_scope: ReportScope
    allowed_scopes: tuple[ReportScope, ...]
    window_hours: int | None
    cadence_hours: int | None
    synthesises_secondary_reports: bool
    relevant_event_types: tuple[str, ...]
    editorial_focus: str
    prompt_version: str = V2_PROMPT_VERSION


REPORT_TEMPLATES: dict[ReportType, ReportTemplateSpec] = {
    "daily_brief": ReportTemplateSpec(
        report_type="daily_brief",
        tier="primary",
        default_scope="ecosystem",
        allowed_scopes=("ecosystem",),
        window_hours=24,
        cadence_hours=24,
        synthesises_secondary_reports=True,
        relevant_event_types=(),
        editorial_focus=(
            "Write the flagship Solana Daily Brief synthesising the preceding 24-hour UTC period. "
            "Integrate validated observations, high-significance intelligence events, and the "
            "persisted secondary intelligence reports supplied in the evidence package into a "
            "coherent ecosystem narrative covering SOL performance, market movers, volume and "
            "liquidity developments, emerging pools, external news, and explicit data limitations. "
            "Cite secondary reports by their evidence_id when synthesising their findings."
        ),
    ),
    "market_update_6h": ReportTemplateSpec(
        report_type="market_update_6h",
        tier="primary",
        default_scope="ecosystem",
        allowed_scopes=("ecosystem",),
        window_hours=6,
        cadence_hours=6,
        synthesises_secondary_reports=True,
        relevant_event_types=(),
        editorial_focus=(
            "Write a concise Six-Hour Solana Market Update for the preceding 6-hour UTC window. "
            "Highlight what changed in the period: significant token movements, volume and "
            "liquidity shifts, newly detected intelligence events, and relevant external news."
        ),
    ),
    "weekly_review": ReportTemplateSpec(
        report_type="weekly_review",
        tier="primary",
        default_scope="ecosystem",
        allowed_scopes=("ecosystem",),
        window_hours=168,
        cadence_hours=168,
        synthesises_secondary_reports=True,
        relevant_event_types=(),
        editorial_focus=(
            "Write the Weekly Ecosystem Review synthesising the preceding 7-day UTC window. "
            "Identify multi-day token and liquidity trends, recurring anomalies, and persistent "
            "structural developments by synthesising the supplied secondary/primary reports and "
            "validated ecosystem observations."
        ),
    ),
    "volume_anomalies": ReportTemplateSpec(
        report_type="volume_anomalies",
        tier="secondary",
        default_scope="ecosystem",
        allowed_scopes=("ecosystem",),
        window_hours=4,
        cadence_hours=4,
        synthesises_secondary_reports=False,
        relevant_event_types=("pool_volume_spike", "anomalous_trade", "orderflow_imbalance"),
        editorial_focus=(
            "Write a focused Volume Anomalies mini-report covering unusual DEX trading volume "
            "and orderflow developments across monitored eligible Solana pools in the preceding "
            "4-hour UTC window, comparing against deterministic baselines where supplied."
        ),
    ),
    "liquidity_watch": ReportTemplateSpec(
        report_type="liquidity_watch",
        tier="secondary",
        default_scope="ecosystem",
        allowed_scopes=("ecosystem",),
        window_hours=6,
        cadence_hours=6,
        synthesises_secondary_reports=False,
        relevant_event_types=("liquidity_shift", "pool_concentration"),
        editorial_focus=(
            "Write a focused Liquidity Watch mini-report covering material liquidity additions, "
            "withdrawals, and pool-depth risks across monitored eligible Solana pools in the "
            "preceding 6-hour UTC window."
        ),
    ),
    "market_movers": ReportTemplateSpec(
        report_type="market_movers",
        tier="secondary",
        default_scope="ecosystem",
        allowed_scopes=("ecosystem",),
        window_hours=6,
        cadence_hours=6,
        synthesises_secondary_reports=False,
        relevant_event_types=(
            "aggregated_price_movement",
            "price_dislocation",
            "cross_pool_price_divergence",
            "token_aggregate_move",
        ),
        editorial_focus=(
            "Write a focused Market Movers mini-report highlighting significant token price "
            "gainers, decliners, and cross-pool price divergences in the preceding 6-hour UTC "
            "window, strictly separating CoinGecko aggregated prices from DEX pool prices."
        ),
    ),
    "emerging_tokens": ReportTemplateSpec(
        report_type="emerging_tokens",
        tier="secondary",
        default_scope="ecosystem",
        allowed_scopes=("ecosystem",),
        window_hours=24,
        cadence_hours=24,
        synthesises_secondary_reports=False,
        relevant_event_types=("emerging_pool_activity",),
        editorial_focus=(
            "Write a focused Emerging Tokens mini-report covering newly discovered eligible "
            "or probation Solana pools showing notable early liquidity and trading activity "
            "in the preceding 24-hour UTC window, with explicit early-stage risk disclosures."
        ),
    ),
    "price_movement": ReportTemplateSpec(
        report_type="price_movement",
        tier="secondary",
        default_scope="asset",
        allowed_scopes=("asset", "pool"),
        window_hours=6,
        cadence_hours=None,
        synthesises_secondary_reports=False,
        relevant_event_types=(
            "aggregated_price_movement",
            "price_dislocation",
            "cross_pool_price_divergence",
            "token_aggregate_move",
        ),
        editorial_focus=(
            "Write an event-driven Significant Price Movement mini-report explaining the "
            "qualifying price movement event, supporting market and pool metrics, and key "
            "risks/uncertainties without price predictions."
        ),
    ),
    "onchain_activity": ReportTemplateSpec(
        report_type="onchain_activity",
        tier="secondary",
        default_scope="ecosystem",
        allowed_scopes=("ecosystem", "pool"),
        window_hours=6,
        cadence_hours=6,
        synthesises_secondary_reports=False,
        relevant_event_types=("anomalous_trade", "orderflow_imbalance", "holder_concentration"),
        editorial_focus=(
            "Write a focused On-chain Activity mini-report strictly distinguishing DEX-level "
            "pool trade/orderflow activity from total Solana network activity, and strictly "
            "distinguishing token_account/provider_unclassified holders from verified wallet owners."
        ),
    ),
    "token_research": ReportTemplateSpec(
        report_type="token_research",
        tier="secondary",
        default_scope="asset",
        allowed_scopes=("asset",),
        window_hours=24,
        cadence_hours=None,
        synthesises_secondary_reports=False,
        relevant_event_types=(),
        editorial_focus=(
            "Write a deeper Token Research report examining the target Solana asset's "
            "aggregated market performance, DEX pool liquidity and activity, holder structure "
            "(respecting subject_type distinctions), recent intelligence events, and news."
        ),
    ),
    "legacy_v1": ReportTemplateSpec(
        report_type="legacy_v1",
        tier="legacy",
        default_scope="market",
        allowed_scopes=("market", "asset", "pool"),
        window_hours=None,
        cadence_hours=None,
        synthesises_secondary_reports=False,
        relevant_event_types=(),
        editorial_focus="",
        prompt_version="smip-report-v1.2",
    ),
}


def get_report_template(report_type: ReportType) -> ReportTemplateSpec:
    spec = REPORT_TEMPLATES.get(report_type)
    if spec is None:
        raise ValueError(f"Unsupported report_type: {report_type!r}")
    return spec


def slugify_segment(raw: str, *, max_len: int = 32) -> str:
    """Normalize a string into a lowercase URL-safe hyphenated slug segment."""
    cleaned = _SLUG_CLEAN_RE.sub("-", raw.strip().lower()).strip("-")
    if not cleaned:
        return "item"
    return cleaned[:max_len].rstrip("-") or "item"


def compute_reporting_window(
    report_type: ReportType,
    *,
    now: datetime,
    daily_cutoff_hour_utc: int = 0,
    weekly_review_weekday: int = 0,
    weekly_review_hour_utc: int = 8,
    event_time: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Compute deterministic UTC [coverage_start_at, coverage_end_at] for a report type.

    Periodic schedules align `coverage_end_at` to the most recent completed UTC slot boundary
    at or before `now` so retries within the same slot produce identical windows and keys.
    """
    now_utc = require_utc_datetime(now, field_name="now")

    if report_type in ("daily_brief", "emerging_tokens"):
        candidate_end = now_utc.replace(
            hour=daily_cutoff_hour_utc, minute=0, second=0, microsecond=0
        )
        if now_utc < candidate_end:
            candidate_end -= timedelta(days=1)
        return candidate_end - timedelta(hours=24), candidate_end

    if report_type in ("market_update_6h", "liquidity_watch", "market_movers", "onchain_activity"):
        slot_hour = (now_utc.hour // 6) * 6
        end = now_utc.replace(hour=slot_hour, minute=0, second=0, microsecond=0)
        return end - timedelta(hours=6), end

    if report_type == "volume_anomalies":
        slot_hour = (now_utc.hour // 4) * 4
        end = now_utc.replace(hour=slot_hour, minute=0, second=0, microsecond=0)
        return end - timedelta(hours=4), end

    if report_type == "weekly_review":
        days_since_target = (now_utc.weekday() - weekly_review_weekday) % 7
        candidate_end = (now_utc - timedelta(days=days_since_target)).replace(
            hour=weekly_review_hour_utc, minute=0, second=0, microsecond=0
        )
        if now_utc < candidate_end:
            candidate_end -= timedelta(days=7)
        return candidate_end - timedelta(days=7), candidate_end

    if report_type == "price_movement":
        end = require_utc_datetime(event_time, field_name="event_time") if event_time else now_utc
        return end - timedelta(hours=6), end

    if report_type == "token_research":
        end = require_utc_datetime(event_time, field_name="event_time") if event_time else now_utc
        return end - timedelta(hours=24), end

    return now_utc - timedelta(hours=24), now_utc


def build_v2_trigger_key(
    report_type: ReportType,
    *,
    coverage_end_at: datetime,
    event_id: uuid.UUID | None = None,
    mint_address: str | None = None,
) -> str:
    """Build deterministic V2 trigger_key matching Section 4.2 of the architecture baseline."""
    end_utc = require_utc_datetime(coverage_end_at, field_name="coverage_end_at")

    if report_type in ("daily_brief", "emerging_tokens"):
        return f"pub:{report_type}:{end_utc.strftime('%Y-%m-%d')}"

    if report_type in ("market_update_6h", "volume_anomalies", "liquidity_watch", "market_movers"):
        return f"pub:{report_type}:{end_utc.strftime('%Y-%m-%dT%H')}"

    if report_type == "weekly_review":
        iso_year, iso_week, _ = end_utc.isocalendar()
        return f"pub:weekly_review:{iso_year}-W{iso_week:02d}"

    if report_type == "price_movement":
        if event_id is None:
            raise ValueError("event_id is required for price_movement trigger_key")
        return f"pub:price_movement:event:{event_id}"

    if report_type == "onchain_activity":
        if event_id is not None:
            return f"pub:onchain_activity:event:{event_id}"
        return f"pub:onchain_activity:{end_utc.strftime('%Y-%m-%dT%H')}"

    if report_type == "token_research":
        if event_id is not None:
            return f"pub:token_research:event:{event_id}"
        if not mint_address:
            raise ValueError("mint_address or event_id is required for token_research trigger_key")
        return f"pub:token_research:{mint_address}:{end_utc.strftime('%Y-%m-%d')}"

    raise ValueError(f"Unsupported V2 trigger report_type: {report_type!r}")


def build_report_slug(
    report_type: ReportType,
    *,
    coverage_end_at: datetime,
    subject_label: str | None = None,
    report_id: uuid.UUID | None = None,
    version: int = 1,
) -> str:
    """Build a deterministic, immutable URL-safe permanent slug matching Section 4.3."""
    if version < 1:
        raise ValueError(f"version must be >= 1, got {version}")
    end_utc = require_utc_datetime(coverage_end_at, field_name="coverage_end_at")
    type_slug = slugify_segment(report_type.replace("_", "-"), max_len=40)

    if report_type in ("daily_brief", "emerging_tokens"):
        base = f"{type_slug}-{end_utc.strftime('%Y-%m-%d')}"
    elif report_type in ("market_update_6h", "volume_anomalies", "liquidity_watch", "market_movers"):
        base = f"{type_slug}-{end_utc.strftime('%Y-%m-%d-%H')}00utc"
    elif report_type == "weekly_review":
        iso_year, iso_week, _ = end_utc.isocalendar()
        base = f"{type_slug}-{iso_year}-w{iso_week:02d}"
    elif report_type == "onchain_activity" and subject_label is None and report_id is None:
        base = f"{type_slug}-{end_utc.strftime('%Y-%m-%d-%H')}00utc"
    else:
        subj = slugify_segment(subject_label or "solana", max_len=24)
        short_id = (str(report_id).split("-")[0] if report_id is not None else uuid.uuid4().hex[:8]).lower()
        base = f"{type_slug}-{subj}-{end_utc.strftime('%Y-%m-%d')}-{short_id}"

    if version > 1:
        return f"{base}-v{version}"
    return base
