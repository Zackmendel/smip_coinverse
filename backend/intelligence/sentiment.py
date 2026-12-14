"""Deterministic Composite Market Sentiment Engine (`smip-sentiment-v1.0`, V2.5).

Computes a reproducible, Decimal-only composite sentiment score in [0.00, 100.00]
from five orthogonal persisted PostgreSQL pillars plus non-scoring news context:
  - 1a. SOL Momentum (0.15)
  - 1b. Volume-Weighted Market Breadth (0.20)
  - 2.  DEX Buy Transaction Share (0.25)
  - 3.  Matched-Cohort Liquidity Conditions (0.25)
  - 4.  Orthogonal Intelligence Signals (0.15)
  - 5.  External News Context (0.00, metadata only)

Zero binary floats, zero LLM intuition, zero social-sentiment fabrication.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from typing import Any, Literal
import uuid

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ingestion.timestamps import require_utc_datetime
from backend.models.intelligence import IntelligenceEvent
from backend.models.metrics import (
    DEFAULT_SENTIMENT_METHODOLOGY_VERSION,
    MarketSentimentSnapshot,
)
from backend.models.onchain import NewsItem
from backend.models.provenance import PipelineRun
from backend.models.registry import Asset, Pool
from backend.models.snapshots import PoolSnapshot, TokenMarketSnapshot
from backend.repositories.metrics import persist_market_sentiment_snapshot

SentimentStatus = Literal["computed", "insufficient_data"]
SentimentClassification = Literal[
    "bearish",
    "moderately_bearish",
    "neutral",
    "moderately_bullish",
    "bullish",
]
SentimentConfidence = Literal["low", "medium", "high"]

_ZERO = Decimal("0")
_ONE = Decimal("1")
_FIFTY = Decimal("50")
_HUNDRED = Decimal("100")
_TWO_DP = Decimal("0.01")
_FOUR_DP = Decimal("0.0001")

# Canonical base weights (sum == 1.00)
WEIGHT_SOL_MOMENTUM = Decimal("0.15")
WEIGHT_MARKET_BREADTH = Decimal("0.20")
WEIGHT_DEX_BUY_TX_SHARE = Decimal("0.25")
WEIGHT_LIQUIDITY_CONDITIONS = Decimal("0.25")
WEIGHT_ORTHOGONAL_INTELLIGENCE = Decimal("0.15")

# Freshness SLAs & sample floors (§11.1)
MARKET_FRESHNESS_SLA = timedelta(minutes=60)
POOL_FRESHNESS_SLA = timedelta(minutes=60)
DETECTION_FRESHNESS_SLA = timedelta(minutes=120)
NEWS_FRESHNESS_SLA = timedelta(minutes=180)
LIQUIDITY_ANCHOR_TARGET = timedelta(hours=24)
LIQUIDITY_ANCHOR_TOLERANCE = timedelta(hours=2)

MIN_BREADTH_VOLUME_USD = Decimal("10000")
MIN_BREADTH_ASSETS = 3
MIN_DEX_TX_POOLS = 3
MIN_DEX_TOTAL_TXNS = 50
MIN_MATCHED_LIQUIDITY_POOLS = 3
MIN_MATCHED_BASELINE_LIQUIDITY_USD = Decimal("10000")
MIN_EMERGING_POOL_TXNS = 50
MIN_EMERGING_POOL_BUY_SHARE = Decimal("0.55")
MIN_PILLAR_COMPLETENESS = Decimal("0.50")

# SOL wrapped/native mint address
SOL_MINT_ADDRESS = "So11111111111111111111111111111111111111112"

# Event types strictly excluded from Pillar 4 directional scoring
OVERLAPPING_PILLAR_1_TO_3_EVENTS: frozenset[str] = frozenset(
    {
        "aggregated_price_move_1h",
        "aggregated_price_move_24h",
        "aggregated_price_move_7d",
        "aggregated_volatility_spike",
        "pool_volume_spike",
        "pool_snapshot_volume_spike",
        "orderflow_imbalance",
        "liquidity_shift",
    }
)

CONTEXTUAL_NON_DIRECTIONAL_EVENTS: frozenset[str] = frozenset(
    {
        "price_dislocation",
        "tracked_pool_price_divergence",
        "token_multi_pool_activity",
        "wallet_owner_concentration",
        "unclassified_holder_concentration",
        "tracked_pool_liquidity_comparison",
    }
)


def _q2(value: Decimal) -> Decimal:
    return value.quantize(_TWO_DP, rounding=ROUND_HALF_EVEN)


def _q4(value: Decimal) -> Decimal:
    return value.quantize(_FOUR_DP, rounding=ROUND_HALF_EVEN)


def _clamp(value: Decimal, low: Decimal, high: Decimal) -> Decimal:
    return max(low, min(high, value))


def _parse_optional_decimal(raw: Any) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw if raw.is_finite() else None
    if isinstance(raw, int):
        return Decimal(raw)
    if isinstance(raw, str):
        try:
            d = Decimal(raw.strip())
            return d if d.is_finite() else None
        except (InvalidOperation, ValueError):
            return None
    return None


def _parse_optional_non_neg_int(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return None


def classify_sentiment_score(score: Decimal) -> SentimentClassification:
    """Map a bounded [0.00, 100.00] composite score to its canonical PRD §9.2 band."""
    if score < Decimal("25.00"):
        return "bearish"
    if score < Decimal("42.00"):
        return "moderately_bearish"
    if score < Decimal("58.00"):
        return "neutral"
    if score < Decimal("75.00"):
        return "moderately_bullish"
    return "bullish"


@dataclass(frozen=True, slots=True)
class AssetMarketObservation:
    asset_id: uuid.UUID
    symbol: str | None
    mint_address: str
    coingecko_id: str | None
    price_change_24h_pct: Decimal | None
    aggregated_volume_24h_usd: Decimal | None
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class PoolSentimentObservation:
    pool_id: uuid.UUID
    buys_24h: int | None
    sells_24h: int | None
    pool_liquidity_usd: Decimal | None
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class PoolLiquidityAnchor:
    pool_id: uuid.UUID
    pool_liquidity_usd: Decimal
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class IntelligenceEventInput:
    event_id: uuid.UUID
    event_type: str
    significance_score: Decimal | None
    significance_tier: str | None
    event_group_key: str | None
    dedupe_key: str
    metrics_json: dict[str, Any]
    detected_at: datetime


@dataclass(frozen=True, slots=True)
class NewsContextInput:
    news_count_24h: int
    publishers: tuple[str, ...]
    sample_headlines: tuple[str, ...]
    latest_ingested_at: datetime | None


@dataclass(frozen=True, slots=True)
class SentimentInputs:
    """Structured deterministic inputs for `compute_market_sentiment`."""

    as_of: datetime
    tracked_assets_total: int
    asset_observations: tuple[AssetMarketObservation, ...]
    monitored_eligible_pools_total: int
    fresh_pool_observations: tuple[PoolSentimentObservation, ...]
    liquidity_anchors_24h: tuple[PoolLiquidityAnchor, ...]
    deep_detail_pools_observed_count: int
    detection_run_fresh: bool
    latest_detection_completed_at: datetime | None
    intelligence_events: tuple[IntelligenceEventInput, ...]
    news_context: NewsContextInput


@dataclass(frozen=True, slots=True)
class SentimentResult:
    """Deterministic output ready for immutable persistence via C1 repository."""

    computed_at: datetime
    window_start: datetime
    window_end: datetime
    methodology_version: str
    status: SentimentStatus
    composite_score: Decimal | None
    classification: SentimentClassification | None
    pillar_completeness: Decimal
    confidence: SentimentConfidence
    contributing_indicators: dict[str, Any]
    coverage_metadata: dict[str, Any]
    limitations: list[str]


def _dedupe_latest_assets(
    observations: tuple[AssetMarketObservation, ...],
) -> list[AssetMarketObservation]:
    latest_by_asset: dict[uuid.UUID, AssetMarketObservation] = {}
    for obs in observations:
        existing = latest_by_asset.get(obs.asset_id)
        if existing is None or obs.observed_at > existing.observed_at:
            latest_by_asset[obs.asset_id] = obs
    return sorted(latest_by_asset.values(), key=lambda o: str(o.asset_id))


def _dedupe_latest_pools(
    observations: tuple[PoolSentimentObservation, ...],
) -> list[PoolSentimentObservation]:
    latest_by_pool: dict[uuid.UUID, PoolSentimentObservation] = {}
    for obs in observations:
        existing = latest_by_pool.get(obs.pool_id)
        if existing is None or obs.observed_at > existing.observed_at:
            latest_by_pool[obs.pool_id] = obs
    return sorted(latest_by_pool.values(), key=lambda o: str(o.pool_id))


def _evaluate_pillar_4_event_direction(ev: IntelligenceEventInput) -> tuple[int, str]:
    """Return `(direction, reason)` where direction is +1, -1, or 0 (contextual/excluded)."""
    etype = ev.event_type
    if etype in OVERLAPPING_PILLAR_1_TO_3_EVENTS:
        return 0, "excluded_overlap_pillars_1_to_3"
    if etype in CONTEXTUAL_NON_DIRECTIONAL_EVENTS:
        return 0, "contextual_non_directional"

    metrics = ev.metrics_json or {}

    if etype == "emerging_pool_activity":
        buys = _parse_optional_non_neg_int(metrics.get("buys_24h"))
        sells = _parse_optional_non_neg_int(metrics.get("sells_24h"))
        if buys is None or sells is None:
            return 0, "emerging_pool_missing_buy_sell_counts"
        total = buys + sells
        if total < MIN_EMERGING_POOL_TXNS:
            return 0, "emerging_pool_below_min_txns"
        buy_share = Decimal(buys) / Decimal(total)
        if buy_share >= MIN_EMERGING_POOL_BUY_SHARE:
            return 1, "emerging_pool_constructive_buy_participation"
        return 0, "emerging_pool_neutral_buy_share"

    if etype == "anomalous_trade":
        kind_raw = metrics.get("kind")
        kind = kind_raw.strip().lower() if isinstance(kind_raw, str) else ""
        vol = _parse_optional_decimal(metrics.get("pool_volume_usd"))
        if vol is None or vol <= _ZERO:
            return 0, "anomalous_trade_missing_positive_usd"
        if kind == "buy":
            return 1, "anomalous_trade_buy"
        if kind == "sell":
            return -1, "anomalous_trade_sell"
        return 0, "anomalous_trade_unknown_kind"

    return 0, "unmapped_contextual_event"


def compute_market_sentiment(
    inputs: SentimentInputs,
    *,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
) -> SentimentResult:
    """Deterministically compute `smip-sentiment-v1.0` from pre-loaded observations."""
    as_of = require_utc_datetime(inputs.as_of, field_name="as_of")
    win_end = require_utc_datetime(window_end, field_name="window_end") if window_end else as_of
    win_start = (
        require_utc_datetime(window_start, field_name="window_start")
        if window_start
        else win_end - timedelta(hours=24)
    )

    limitations: list[str] = ["bounded_tracked_universe_not_exhaustive_solana"]
    pillars: dict[str, dict[str, Any]] = {}
    available_scores: dict[str, tuple[Decimal, Decimal]] = {}  # key -> (base_weight, score)

    # Deduplicate latest snapshots per asset / pool and filter strictly within freshness SLAs.
    deduped_assets = _dedupe_latest_assets(inputs.asset_observations)
    fresh_assets = [
        a for a in deduped_assets if (as_of - MARKET_FRESHNESS_SLA) <= a.observed_at <= as_of
    ]
    deduped_pools = _dedupe_latest_pools(inputs.fresh_pool_observations)
    fresh_pools = [
        p for p in deduped_pools if (as_of - POOL_FRESHNESS_SLA) <= p.observed_at <= as_of
    ]

    # --- Pillar 1a: SOL Momentum (0.15) ---
    sol_obs = next(
        (
            a
            for a in fresh_assets
            if a.mint_address == SOL_MINT_ADDRESS
            or (a.coingecko_id or "").lower() == "solana"
            or (a.symbol or "").upper() == "SOL"
        ),
        None,
    )
    if sol_obs is not None and sol_obs.price_change_24h_pct is not None:
        clamped_sol = _clamp(sol_obs.price_change_24h_pct, Decimal("-15"), Decimal("15"))
        sol_score = _q2(_FIFTY + (clamped_sol / Decimal("15")) * _FIFTY)
        available_scores["sol_momentum"] = (WEIGHT_SOL_MOMENTUM, sol_score)
        pillars["sol_momentum"] = {
            "status": "available",
            "base_weight": str(WEIGHT_SOL_MOMENTUM),
            "score": str(sol_score),
            "price_change_24h_pct": str(sol_obs.price_change_24h_pct),
            "observed_at": sol_obs.observed_at.isoformat(),
        }
    else:
        limitations.append("pillar_1a_sol_momentum_missing_or_stale")
        pillars["sol_momentum"] = {
            "status": "missing_or_stale",
            "base_weight": str(WEIGHT_SOL_MOMENTUM),
            "score": None,
        }

    # --- Pillar 1b: Volume-Weighted Market Breadth (0.20) ---
    breadth_eligible = [
        a
        for a in fresh_assets
        if a.price_change_24h_pct is not None
        and a.aggregated_volume_24h_usd is not None
        and a.aggregated_volume_24h_usd >= MIN_BREADTH_VOLUME_USD
    ]
    v_up = _ZERO
    v_down = _ZERO
    v_total = _ZERO
    advancing_count = 0
    declining_count = 0
    flat_count = 0
    for a in breadth_eligible:
        assert a.price_change_24h_pct is not None and a.aggregated_volume_24h_usd is not None
        vol = a.aggregated_volume_24h_usd
        v_total += vol
        if a.price_change_24h_pct > _ZERO:
            v_up += vol
            advancing_count += 1
        elif a.price_change_24h_pct < _ZERO:
            v_down += vol
            declining_count += 1
        else:
            flat_count += 1

    if len(breadth_eligible) >= MIN_BREADTH_ASSETS and v_total > _ZERO:
        breadth_ratio = (v_up - v_down) / v_total
        breadth_score = _q2(_FIFTY + _FIFTY * breadth_ratio)
        available_scores["market_breadth"] = (WEIGHT_MARKET_BREADTH, breadth_score)
        pillars["market_breadth"] = {
            "status": "available",
            "base_weight": str(WEIGHT_MARKET_BREADTH),
            "score": str(breadth_score),
            "eligible_assets_count": len(breadth_eligible),
            "volume_up_usd": str(_q2(v_up)),
            "volume_down_usd": str(_q2(v_down)),
            "volume_total_usd": str(_q2(v_total)),
            "unweighted_advancing_count": advancing_count,
            "unweighted_declining_count": declining_count,
            "unweighted_flat_count": flat_count,
        }
    else:
        limitations.append("pillar_1b_insufficient_breadth_cohort")
        pillars["market_breadth"] = {
            "status": "insufficient_breadth_cohort",
            "base_weight": str(WEIGHT_MARKET_BREADTH),
            "score": None,
            "eligible_assets_count": len(breadth_eligible),
        }

    # --- Pillar 2: DEX Buy Transaction Share (0.25) ---
    tx_pools = [
        p
        for p in fresh_pools
        if p.buys_24h is not None and p.sells_24h is not None and p.buys_24h >= 0 and p.sells_24h >= 0
    ]
    missing_tx_pool_count = len(fresh_pools) - len(tx_pools)
    total_buys = sum(p.buys_24h for p in tx_pools if p.buys_24h is not None)
    total_sells = sum(p.sells_24h for p in tx_pools if p.sells_24h is not None)
    total_txns = total_buys + total_sells

    if len(tx_pools) >= MIN_DEX_TX_POOLS and total_txns >= MIN_DEX_TOTAL_TXNS:
        buy_tx_share = Decimal(total_buys) / Decimal(total_txns)
        mapped = _clamp((buy_tx_share - Decimal("0.35")) / Decimal("0.30"), _ZERO, _ONE)
        dex_score = _q2(mapped * _HUNDRED)
        available_scores["dex_buy_transaction_share"] = (WEIGHT_DEX_BUY_TX_SHARE, dex_score)
        pillars["dex_buy_transaction_share"] = {
            "status": "available",
            "base_weight": str(WEIGHT_DEX_BUY_TX_SHARE),
            "score": str(dex_score),
            "metric_semantics": "transaction_count_share_not_usd_orderflow",
            "buy_transaction_share": str(_q4(buy_tx_share)),
            "buys_24h_count": total_buys,
            "sells_24h_count": total_sells,
            "total_txns_24h_count": total_txns,
            "contributing_pool_count": len(tx_pools),
            "missing_field_pool_count": missing_tx_pool_count,
        }
    else:
        limitations.append("pillar_2_insufficient_dex_tx_sample")
        pillars["dex_buy_transaction_share"] = {
            "status": "insufficient_dex_tx_sample",
            "base_weight": str(WEIGHT_DEX_BUY_TX_SHARE),
            "score": None,
            "contributing_pool_count": len(tx_pools),
            "total_txns_24h_count": total_txns,
            "missing_field_pool_count": missing_tx_pool_count,
        }

    # --- Pillar 3: Matched-Cohort Liquidity Conditions (0.25) ---
    anchor_by_pool: dict[uuid.UUID, PoolLiquidityAnchor] = {
        a.pool_id: a for a in inputs.liquidity_anchors_24h if a.pool_liquidity_usd > _ZERO
    }
    matched_now = _ZERO
    matched_24h = _ZERO
    matched_pool_count = 0
    for p in fresh_pools:
        if p.pool_liquidity_usd is None or p.pool_liquidity_usd <= _ZERO:
            continue
        anchor = anchor_by_pool.get(p.pool_id)
        if anchor is None:
            continue
        matched_now += p.pool_liquidity_usd
        matched_24h += anchor.pool_liquidity_usd
        matched_pool_count += 1

    if (
        matched_pool_count >= MIN_MATCHED_LIQUIDITY_POOLS
        and matched_24h >= MIN_MATCHED_BASELINE_LIQUIDITY_USD
    ):
        net_liq_pct = ((matched_now - matched_24h) / matched_24h) * _HUNDRED
        clamped_liq = _clamp(net_liq_pct, Decimal("-20"), Decimal("20"))
        liq_score = _q2(_FIFTY + (clamped_liq / Decimal("20")) * _FIFTY)
        available_scores["liquidity_conditions"] = (WEIGHT_LIQUIDITY_CONDITIONS, liq_score)
        pillars["liquidity_conditions"] = {
            "status": "available",
            "base_weight": str(WEIGHT_LIQUIDITY_CONDITIONS),
            "score": str(liq_score),
            "matched_cohort_pool_count": matched_pool_count,
            "matched_liquidity_now_usd": str(_q2(matched_now)),
            "matched_liquidity_24h_usd": str(_q2(matched_24h)),
            "net_liquidity_change_pct": str(_q2(net_liq_pct)),
        }
    else:
        limitations.append("pillar_3_insufficient_matched_cohort")
        pillars["liquidity_conditions"] = {
            "status": "insufficient_matched_cohort",
            "base_weight": str(WEIGHT_LIQUIDITY_CONDITIONS),
            "score": None,
            "matched_cohort_pool_count": matched_pool_count,
            "matched_liquidity_24h_usd": str(_q2(matched_24h)),
        }

    # --- Pillar 4: Orthogonal Intelligence Signals (0.15) ---
    if not inputs.detection_run_fresh:
        limitations.append("pillar_4_detection_stale_or_unavailable")
        pillars["orthogonal_intelligence"] = {
            "status": "stale_or_unavailable",
            "base_weight": str(WEIGHT_ORTHOGONAL_INTELLIGENCE),
            "score": None,
            "latest_detection_completed_at": (
                inputs.latest_detection_completed_at.isoformat()
                if inputs.latest_detection_completed_at
                else None
            ),
        }
    else:
        qualifying_events = [
            ev
            for ev in inputs.intelligence_events
            if ev.significance_tier in ("meaningful_event", "report_worthy")
            and ev.significance_score is not None
            and ev.significance_score.is_finite()
            and (as_of - timedelta(hours=24)) <= ev.detected_at <= as_of
        ]
        grouped: dict[str, list[tuple[IntelligenceEventInput, int, str]]] = defaultdict(list)
        contextual_counts: dict[str, int] = defaultdict(int)
        for ev in qualifying_events:
            direction, reason = _evaluate_pillar_4_event_direction(ev)
            if direction == 0:
                contextual_counts[ev.event_type] += 1
                continue
            grp_key = ev.event_group_key or ev.dedupe_key
            grouped[grp_key].append((ev, direction, reason))

        s_pos = _ZERO
        s_neg = _ZERO
        pos_groups = 0
        neg_groups = 0
        neutral_groups = 0
        for grp_key in sorted(grouped.keys()):
            members = grouped[grp_key]
            group_weight = max(
                ev.significance_score for ev, _, _ in members if ev.significance_score is not None
            )
            group_net = sum(
                (
                    Decimal(direction) * ev.significance_score
                    for ev, direction, _ in members
                    if ev.significance_score is not None
                ),
                _ZERO,
            )
            if group_net > _ZERO:
                s_pos += group_weight
                pos_groups += 1
            elif group_net < _ZERO:
                s_neg += group_weight
                neg_groups += 1
            else:
                neutral_groups += 1

        s_total = s_pos + s_neg
        if pos_groups == 0 and neg_groups == 0:
            p4_score = _q2(_FIFTY)
            p4_status = "available_zero_events"
        else:
            denom = max(s_total, _HUNDRED)
            normalized_net = _clamp((s_pos - s_neg) / denom, Decimal("-1"), _ONE)
            p4_score = _q2(_FIFTY + normalized_net * _FIFTY)
            p4_status = "available"

        available_scores["orthogonal_intelligence"] = (WEIGHT_ORTHOGONAL_INTELLIGENCE, p4_score)
        pillars["orthogonal_intelligence"] = {
            "status": p4_status,
            "base_weight": str(WEIGHT_ORTHOGONAL_INTELLIGENCE),
            "score": str(p4_score),
            "positive_event_groups": pos_groups,
            "negative_event_groups": neg_groups,
            "neutral_balanced_groups": neutral_groups,
            "positive_weight_sum": str(_q2(s_pos)),
            "negative_weight_sum": str(_q2(s_neg)),
            "contextual_excluded_event_counts": dict(sorted(contextual_counts.items())),
        }

    # --- Pillar 5: External News Context (0.00, metadata only) ---
    news_stale = (
        inputs.news_context.latest_ingested_at is None
        or (as_of - inputs.news_context.latest_ingested_at) > NEWS_FRESHNESS_SLA
    )
    pillars["external_news_context"] = {
        "status": "contextual_only",
        "base_weight": "0.00",
        "score": None,
        "news_count_24h": inputs.news_context.news_count_24h,
        "publishers": list(inputs.news_context.publishers),
        "sample_headlines": list(inputs.news_context.sample_headlines),
        "is_stale": news_stale,
    }

    # --- Completeness, Re-weighting, Coverage, and Confidence ---
    pillar_completeness = _q2(
        sum((weight for weight, _ in available_scores.values()), _ZERO)
    )

    tracked_assets_total = max(inputs.tracked_assets_total, 0)
    monitored_pools_total = max(inputs.monitored_eligible_pools_total, 0)
    breadth_coverage_ratio = (
        _q4(Decimal(len(breadth_eligible)) / Decimal(tracked_assets_total))
        if tracked_assets_total > 0
        else _ZERO
    )
    dex_pool_coverage_ratio = (
        _q4(Decimal(len(fresh_pools)) / Decimal(monitored_pools_total))
        if monitored_pools_total > 0
        else _ZERO
    )
    matched_cohort_ratio = (
        _q4(Decimal(matched_pool_count) / Decimal(len(fresh_pools)))
        if len(fresh_pools) > 0
        else _ZERO
    )

    coverage_disclosure = (
        f"Computed across {len(breadth_eligible)} of {tracked_assets_total} tracked active assets "
        f"and {len(fresh_pools)} of {monitored_pools_total} monitored/eligible Solana DEX pools "
        f"({matched_pool_count} matched 24h liquidity cohort pools); "
        f"does not represent exhaustive Solana ecosystem coverage."
    )
    coverage_metadata: dict[str, Any] = {
        "tracked_assets_total": tracked_assets_total,
        "eligible_breadth_assets_count": len(breadth_eligible),
        "breadth_coverage_ratio": str(breadth_coverage_ratio),
        "monitored_eligible_pools_total": monitored_pools_total,
        "fresh_pools_observed_count": len(fresh_pools),
        "dex_pool_coverage_ratio": str(dex_pool_coverage_ratio),
        "matched_liquidity_cohort_pools_count": matched_pool_count,
        "matched_cohort_ratio": str(matched_cohort_ratio),
        "deep_detail_pools_observed_count": inputs.deep_detail_pools_observed_count,
        "is_exhaustive": False,
        "coverage_disclosure": coverage_disclosure,
    }

    if pillar_completeness < MIN_PILLAR_COMPLETENESS:
        limitations.append("pillar_completeness_below_0_50")
        return SentimentResult(
            computed_at=as_of,
            window_start=win_start,
            window_end=win_end,
            methodology_version=DEFAULT_SENTIMENT_METHODOLOGY_VERSION,
            status="insufficient_data",
            composite_score=None,
            classification=None,
            pillar_completeness=pillar_completeness,
            confidence="low",
            contributing_indicators={"pillars": pillars},
            coverage_metadata=coverage_metadata,
            limitations=limitations,
        )

    weighted_sum = _ZERO
    for name, (base_weight, score) in available_scores.items():
        eff_weight = base_weight / pillar_completeness
        pillars[name]["effective_weight"] = str(_q4(eff_weight))
        weighted_sum += score * eff_weight

    composite_score = _q2(_clamp(weighted_sum, _ZERO, _HUNDRED))
    classification = classify_sentiment_score(composite_score)

    # Confidence gates (§11.1 — strictly separate from pillar_completeness alone)
    if (
        pillar_completeness < Decimal("0.80")
        or len(breadth_eligible) < 5
        or len(fresh_pools) < 5
        or matched_pool_count < 3
        or dex_pool_coverage_ratio < Decimal("0.50")
    ):
        confidence: SentimentConfidence = "low"
    elif (
        pillar_completeness == Decimal("1.00")
        and len(breadth_eligible) >= 10
        and len(fresh_pools) >= 10
        and dex_pool_coverage_ratio >= Decimal("0.80")
        and matched_pool_count >= 5
        and matched_cohort_ratio >= Decimal("0.50")
    ):
        confidence = "high"
    else:
        confidence = "medium"

    return SentimentResult(
        computed_at=as_of,
        window_start=win_start,
        window_end=win_end,
        methodology_version=DEFAULT_SENTIMENT_METHODOLOGY_VERSION,
        status="computed",
        composite_score=composite_score,
        classification=classification,
        pillar_completeness=pillar_completeness,
        confidence=confidence,
        contributing_indicators={"pillars": pillars},
        coverage_metadata=coverage_metadata,
        limitations=limitations,
    )


async def load_sentiment_inputs(
    session: AsyncSession,
    *,
    as_of: datetime,
    current_cycle_detection_succeeded: bool = False,
) -> SentimentInputs:
    """Load deduplicated PostgreSQL observations required for `smip-sentiment-v1.0`."""
    as_of_utc = require_utc_datetime(as_of, field_name="as_of")
    market_cutoff = as_of_utc - MARKET_FRESHNESS_SLA
    pool_cutoff = as_of_utc - POOL_FRESHNESS_SLA
    anchor_target = as_of_utc - LIQUIDITY_ANCHOR_TARGET
    anchor_low = anchor_target - LIQUIDITY_ANCHOR_TOLERANCE
    anchor_high = anchor_target + LIQUIDITY_ANCHOR_TOLERANCE
    events_cutoff = as_of_utc - timedelta(hours=24)

    # 1. Active tracked assets with CoinGecko IDs
    tracked_assets_total = int(
        (
            await session.execute(
                select(func.count())
                .select_from(Asset)
                .where(Asset.is_active.is_(True), Asset.coingecko_id.is_not(None))
            )
        ).scalar_one()
    )

    latest_asset_stmt = (
        select(
            TokenMarketSnapshot.asset_id,
            Asset.symbol,
            Asset.mint_address,
            Asset.coingecko_id,
            TokenMarketSnapshot.price_change_24h_pct,
            TokenMarketSnapshot.aggregated_volume_24h_usd,
            TokenMarketSnapshot.observed_at,
        )
        .join(Asset, Asset.id == TokenMarketSnapshot.asset_id)
        .where(
            Asset.is_active.is_(True),
            Asset.coingecko_id.is_not(None),
            TokenMarketSnapshot.observed_at >= market_cutoff,
            TokenMarketSnapshot.observed_at <= as_of_utc,
        )
        .distinct(TokenMarketSnapshot.asset_id)
        .order_by(
            TokenMarketSnapshot.asset_id,
            desc(TokenMarketSnapshot.observed_at),
            desc(TokenMarketSnapshot.id),
        )
    )
    asset_rows = (await session.execute(latest_asset_stmt)).all()
    asset_observations = tuple(
        AssetMarketObservation(
            asset_id=row.asset_id,
            symbol=row.symbol,
            mint_address=row.mint_address,
            coingecko_id=row.coingecko_id,
            price_change_24h_pct=row.price_change_24h_pct,
            aggregated_volume_24h_usd=row.aggregated_volume_24h_usd,
            observed_at=row.observed_at,
        )
        for row in asset_rows
    )

    # 2. Monitored & eligible pools + strictly one latest fresh PoolSnapshot per pool
    monitored_eligible_pools_total = int(
        (
            await session.execute(
                select(func.count())
                .select_from(Pool)
                .where(Pool.monitoring_status.in_(("eligible", "monitored")))
            )
        ).scalar_one()
    )
    deep_detail_pools_observed_count = int(
        (
            await session.execute(
                select(func.count())
                .select_from(Pool)
                .where(
                    Pool.monitoring_status.in_(("eligible", "monitored")),
                    Pool.last_deep_detail_attempted_at.is_not(None),
                    Pool.last_deep_detail_attempted_at >= as_of_utc - timedelta(hours=2),
                )
            )
        ).scalar_one()
    )

    latest_pool_stmt = (
        select(
            PoolSnapshot.pool_id,
            PoolSnapshot.buys_24h,
            PoolSnapshot.sells_24h,
            PoolSnapshot.pool_liquidity_usd,
            PoolSnapshot.observed_at,
        )
        .join(Pool, Pool.id == PoolSnapshot.pool_id)
        .where(
            Pool.monitoring_status.in_(("eligible", "monitored")),
            PoolSnapshot.observed_at >= pool_cutoff,
            PoolSnapshot.observed_at <= as_of_utc,
        )
        .distinct(PoolSnapshot.pool_id)
        .order_by(
            PoolSnapshot.pool_id,
            desc(PoolSnapshot.observed_at),
            desc(PoolSnapshot.id),
        )
    )
    pool_rows = (await session.execute(latest_pool_stmt)).all()
    fresh_pool_observations = tuple(
        PoolSentimentObservation(
            pool_id=row.pool_id,
            buys_24h=row.buys_24h,
            sells_24h=row.sells_24h,
            pool_liquidity_usd=row.pool_liquidity_usd,
            observed_at=row.observed_at,
        )
        for row in pool_rows
    )

    # 3. Historical 24h liquidity anchors (closest to T-24h within ±2h per pool)
    fresh_pool_ids = [p.pool_id for p in fresh_pool_observations]
    anchors: list[PoolLiquidityAnchor] = []
    if fresh_pool_ids:
        anchor_rows = (
            await session.execute(
                select(
                    PoolSnapshot.pool_id,
                    PoolSnapshot.pool_liquidity_usd,
                    PoolSnapshot.observed_at,
                    PoolSnapshot.id,
                ).where(
                    PoolSnapshot.pool_id.in_(fresh_pool_ids),
                    PoolSnapshot.observed_at >= anchor_low,
                    PoolSnapshot.observed_at <= anchor_high,
                    PoolSnapshot.pool_liquidity_usd.is_not(None),
                    PoolSnapshot.pool_liquidity_usd > _ZERO,
                )
            )
        ).all()
        best_by_pool: dict[uuid.UUID, tuple[float, datetime, int, Decimal]] = {}
        for row in anchor_rows:
            skew = abs((row.observed_at - anchor_target).total_seconds())
            existing = best_by_pool.get(row.pool_id)
            if existing is None or (
                skew < existing[0]
                or (skew == existing[0] and (row.observed_at, row.id) > (existing[1], existing[2]))
            ):
                best_by_pool[row.pool_id] = (skew, row.observed_at, row.id, row.pool_liquidity_usd)
        for pid, (_, obs_at, _, liq) in best_by_pool.items():
            anchors.append(
                PoolLiquidityAnchor(pool_id=pid, pool_liquidity_usd=liq, observed_at=obs_at)
            )

    # 4. Detection freshness & preceding 24h intelligence events
    latest_det_completed_at = (
        await session.execute(
            select(func.max(PipelineRun.completed_at)).where(
                PipelineRun.detection_status == "success",
                PipelineRun.completed_at.is_not(None),
                PipelineRun.completed_at <= as_of_utc,
            )
        )
    ).scalar_one()
    detection_run_fresh = current_cycle_detection_succeeded or (
        latest_det_completed_at is not None
        and (as_of_utc - latest_det_completed_at) <= DETECTION_FRESHNESS_SLA
    )

    event_rows = (
        await session.execute(
            select(IntelligenceEvent).where(
                IntelligenceEvent.detected_at >= events_cutoff,
                IntelligenceEvent.detected_at <= as_of_utc,
                IntelligenceEvent.significance_tier.in_(("meaningful_event", "report_worthy")),
                IntelligenceEvent.significance_score.is_not(None),
            )
        )
    ).scalars().all()
    intelligence_events = tuple(
        IntelligenceEventInput(
            event_id=ev.id,
            event_type=ev.event_type,
            significance_score=ev.significance_score,  # type: ignore[arg-type]
            significance_tier=ev.significance_tier,  # type: ignore[arg-type]
            event_group_key=ev.event_group_key,
            dedupe_key=ev.dedupe_key,
            metrics_json=ev.metrics_json or {},
            detected_at=ev.detected_at,
        )
        for ev in event_rows
    )

    # 5. External news context (preceding 24h, metadata only)
    news_rows = (
        await session.execute(
            select(NewsItem.title, NewsItem.source_name, NewsItem.ingested_at)
            .where(
                func.coalesce(NewsItem.published_at, NewsItem.ingested_at) >= events_cutoff,
                func.coalesce(NewsItem.published_at, NewsItem.ingested_at) <= as_of_utc,
            )
            .order_by(desc(func.coalesce(NewsItem.published_at, NewsItem.ingested_at)))
            .limit(20)
        )
    ).all()
    news_count_24h = int(
        (
            await session.execute(
                select(func.count())
                .select_from(NewsItem)
                .where(
                    func.coalesce(NewsItem.published_at, NewsItem.ingested_at) >= events_cutoff,
                    func.coalesce(NewsItem.published_at, NewsItem.ingested_at) <= as_of_utc,
                )
            )
        ).scalar_one()
    )
    latest_news_ingested_at = (
        await session.execute(select(func.max(NewsItem.ingested_at)))
    ).scalar_one()
    publishers = tuple(sorted({r.source_name for r in news_rows if r.source_name}))
    sample_headlines = tuple(r.title for r in news_rows[:5] if r.title)

    return SentimentInputs(
        as_of=as_of_utc,
        tracked_assets_total=tracked_assets_total,
        asset_observations=asset_observations,
        monitored_eligible_pools_total=monitored_eligible_pools_total,
        fresh_pool_observations=fresh_pool_observations,
        liquidity_anchors_24h=tuple(anchors),
        deep_detail_pools_observed_count=deep_detail_pools_observed_count,
        detection_run_fresh=detection_run_fresh,
        latest_detection_completed_at=latest_det_completed_at,
        intelligence_events=intelligence_events,
        news_context=NewsContextInput(
            news_count_24h=news_count_24h,
            publishers=publishers,
            sample_headlines=sample_headlines,
            latest_ingested_at=latest_news_ingested_at,
        ),
    )


def floor_to_hour_utc(ts: datetime) -> datetime:
    """Floor a timezone-aware UTC timestamp to the start of its hour for deterministic windows."""
    utc_ts = require_utc_datetime(ts, field_name="ts").astimezone(timezone.utc)
    return utc_ts.replace(minute=0, second=0, microsecond=0)


async def compute_and_persist_market_sentiment(
    session: AsyncSession,
    *,
    as_of: datetime,
    current_cycle_detection_succeeded: bool = False,
) -> tuple[MarketSentimentSnapshot, bool]:
    """Compute `smip-sentiment-v1.0` and idempotently persist the immutable snapshot."""
    as_of_utc = require_utc_datetime(as_of, field_name="as_of")
    win_end = floor_to_hour_utc(as_of_utc)
    win_start = win_end - timedelta(hours=24)

    inputs = await load_sentiment_inputs(
        session,
        as_of=as_of_utc,
        current_cycle_detection_succeeded=current_cycle_detection_succeeded,
    )
    result = compute_market_sentiment(inputs, window_start=win_start, window_end=win_end)
    return await persist_market_sentiment_snapshot(
        session,
        computed_at=result.computed_at,
        window_start=result.window_start,
        window_end=result.window_end,
        methodology_version=result.methodology_version,
        status=result.status,
        composite_score=result.composite_score,
        classification=result.classification,
        pillar_completeness=result.pillar_completeness,
        confidence=result.confidence,
        contributing_indicators=result.contributing_indicators,
        coverage_metadata=result.coverage_metadata,
        limitations=result.limitations,
    )
