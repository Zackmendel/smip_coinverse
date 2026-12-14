"""Deterministic On-Chain Activity & Network Telemetry Engine (V2.5).

Strictly separates:
  - `activity_scope = 'dex_aggregate'` (`source_provider = 'geckoterminal'`):
      * Tracked DEX aggregate (`pool_snapshots`, 1 latest fresh snapshot per eligible/monitored pool)
      * Observed pool trades (`pool_trades` deep-detail subset + exact trade-ID join to SMIP `anomalous_trade` events)
      * Token holder & supply summaries (`token_holder_snapshots` + `assets` with strict `subject_type` guards)
  - `activity_scope = 'network'` (`source_provider = 'solana_rpc'`):
      * Current Solana RPC throughput telemetry (`getRecentPerformanceSamples(limit=5)` duration-weighted Total TPS)
      * Current epoch telemetry (`getEpochInfo`)

Explicitly defers non-vote TPS, network-wide DAA, total transfer volume, notable wallet
transfers, unique economic trader counts, whale attribution, wash-trading detection,
and exhaustive DEX volume.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_EVEN
from typing import Any
import uuid

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ingestion.timestamps import require_utc_datetime
from backend.intelligence.sentiment import (
    LIQUIDITY_ANCHOR_TARGET,
    LIQUIDITY_ANCHOR_TOLERANCE,
    MIN_MATCHED_BASELINE_LIQUIDITY_USD,
    MIN_MATCHED_LIQUIDITY_POOLS,
    POOL_FRESHNESS_SLA,
    SOL_MINT_ADDRESS,
    PoolLiquidityAnchor,
    floor_to_hour_utc,
)
from backend.models.intelligence import IntelligenceEvent
from backend.models.metrics import OnchainActivitySnapshot
from backend.models.onchain import PoolTrade, TokenHolderSnapshot
from backend.models.registry import Asset, Pool
from backend.models.snapshots import PoolSnapshot
from backend.providers.solana_rpc import SolanaRPCProvider
from backend.repositories.metrics import persist_onchain_activity_snapshot

_ZERO = Decimal("0")
_HUNDRED = Decimal("100")
_TWO_DP = Decimal("0.01")
_FOUR_DP = Decimal("0.0001")

DEX_SOURCE_PROVIDER = "geckoterminal"
NETWORK_SOURCE_PROVIDER = "solana_rpc"
DEFAULT_PERFORMANCE_SAMPLE_LIMIT = 5


def _q2(value: Decimal) -> Decimal:
    return value.quantize(_TWO_DP, rounding=ROUND_HALF_EVEN)


def _q4(value: Decimal) -> Decimal:
    return value.quantize(_FOUR_DP, rounding=ROUND_HALF_EVEN)


def _is_non_neg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_pos_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


# ---------------------------------------------------------------------------
# Pure deterministic data structures & calculators
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DexPoolSnapshotInput:
    pool_id: uuid.UUID
    pool_volume_24h_usd: Decimal | None
    pool_volume_1h_usd: Decimal | None
    pool_liquidity_usd: Decimal | None
    buys_24h: int | None
    sells_24h: int | None
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class ObservedTradeInput:
    trade_id: int
    pool_id: uuid.UUID
    kind: str  # 'buy' | 'sell'
    pool_volume_usd: Decimal | None
    is_anomalous: bool  # provider-reported flag only
    tx_from_address: str | None
    traded_at: datetime


@dataclass(frozen=True, slots=True)
class HolderRowInput:
    asset_id: uuid.UUID
    symbol: str | None
    subject_type: str  # 'wallet_owner' | 'token_account' | 'provider_unclassified'
    rank: int | None
    pct_supply: Decimal | None
    is_lp_or_program: bool | None
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class AssetSupplyInput:
    asset_id: uuid.UUID
    mint_address: str
    symbol: str | None
    total_supply: Decimal | None


@dataclass(frozen=True, slots=True)
class DexAggregateInputs:
    as_of: datetime
    monitored_eligible_pools_total: int
    pool_snapshots: tuple[DexPoolSnapshotInput, ...]
    liquidity_anchors_24h: tuple[PoolLiquidityAnchor, ...]
    observed_trades_24h: tuple[ObservedTradeInput, ...]
    smip_anomalous_trade_ids_24h: frozenset[int]
    holder_rows: tuple[HolderRowInput, ...]
    asset_supplies: tuple[AssetSupplyInput, ...]
    deep_detail_pools_observed_count: int


@dataclass(frozen=True, slots=True)
class OnchainActivityResult:
    computed_at: datetime
    window_start: datetime
    window_end: datetime
    activity_scope: str
    source_provider: str
    is_exhaustive: bool
    is_stale: bool
    metrics_json: dict[str, Any]
    coverage_metadata: dict[str, Any]
    limitations: list[str]


def _summarize_trades_window(
    trades: list[ObservedTradeInput],
    smip_anomalous_ids: frozenset[int],
) -> dict[str, Any]:
    buy_count = 0
    sell_count = 0
    buy_vol = _ZERO
    sell_vol = _ZERO
    missing_usd_count = 0
    provider_anom_count = 0
    smip_anom_count = 0
    smip_anom_vol = _ZERO
    signers: set[str] = set()
    observed_pool_ids: set[uuid.UUID] = set()

    for t in trades:
        observed_pool_ids.add(t.pool_id)
        if t.kind == "buy":
            buy_count += 1
        elif t.kind == "sell":
            sell_count += 1

        if t.pool_volume_usd is not None and t.pool_volume_usd > _ZERO:
            if t.kind == "buy":
                buy_vol += t.pool_volume_usd
            elif t.kind == "sell":
                sell_vol += t.pool_volume_usd
        else:
            missing_usd_count += 1

        if t.is_anomalous:
            provider_anom_count += 1

        if t.trade_id in smip_anomalous_ids:
            smip_anom_count += 1
            if t.pool_volume_usd is not None and t.pool_volume_usd > _ZERO:
                smip_anom_vol += t.pool_volume_usd

        if t.tx_from_address:
            signers.add(t.tx_from_address)

    total_vol = buy_vol + sell_vol
    return {
        "observed_trade_count": len(trades),
        "observed_pool_count": len(observed_pool_ids),
        "buy_trade_count": buy_count,
        "sell_trade_count": sell_count,
        "buy_volume_usd": str(_q2(buy_vol)),
        "sell_volume_usd": str(_q2(sell_vol)),
        "total_observed_trade_volume_usd": str(_q2(total_vol)),
        "trades_missing_usd_count": missing_usd_count,
        "provider_flagged_anomalous_trade_count": provider_anom_count,
        "smip_anomalous_trade_count": smip_anom_count,
        "smip_anomalous_volume_usd": str(_q2(smip_anom_vol)),
        "distinct_observed_tx_signers": len(signers),
        "tx_signer_semantics": "transaction_signer_or_fee_payer_not_unique_economic_traders",
    }


def _summarize_holders_and_supply(
    holder_rows: tuple[HolderRowInput, ...],
    asset_supplies: tuple[AssetSupplyInput, ...],
) -> dict[str, Any]:
    """Summarize holder concentration and token supply strictly preserving `subject_type`."""
    by_asset_and_type: dict[tuple[uuid.UUID, str], list[HolderRowInput]] = defaultdict(list)
    for row in holder_rows:
        by_asset_and_type[(row.asset_id, row.subject_type)].append(row)

    subject_type_summary: dict[str, dict[str, Any]] = {
        "wallet_owner": {
            "assets_covered_count": 0,
            "lp_or_program_flagged_rows": 0,
            "top_10_pct_by_symbol": {},
        },
        "token_account": {
            "assets_covered_count": 0,
            "lp_or_program_flagged_rows": 0,
            "top_10_pct_by_symbol": {},
            "semantic_caveat": "spl_token_accounts_not_verified_unique_wallet_owners",
        },
        "provider_unclassified": {
            "assets_covered_count": 0,
            "lp_or_program_flagged_rows": 0,
            "top_10_pct_by_symbol": {},
            "semantic_caveat": "provider_unclassified_may_include_lp_vaults_or_programs",
        },
    }

    for (_, subject_type), rows in sorted(by_asset_and_type.items(), key=lambda kv: (kv[0][1], str(kv[0][0]))):
        if subject_type not in subject_type_summary:
            continue
        latest_ts = max(r.observed_at for r in rows)
        latest_batch = sorted(
            [r for r in rows if r.observed_at == latest_ts],
            key=lambda r: (r.rank if r.rank is not None else 9999),
        )
        top_10 = latest_batch[:10]
        bucket = subject_type_summary[subject_type]
        bucket["assets_covered_count"] += 1
        bucket["lp_or_program_flagged_rows"] += sum(1 for r in top_10 if r.is_lp_or_program is True)
        pct_vals = [r.pct_supply for r in top_10 if r.pct_supply is not None]
        if pct_vals:
            symbol_label = top_10[0].symbol or str(top_10[0].asset_id)[:8]
            bucket["top_10_pct_by_symbol"][symbol_label] = str(_q2(sum(pct_vals, _ZERO)))

    assets_with_supply = [a for a in asset_supplies if a.total_supply is not None and a.total_supply > _ZERO]
    wsol_present = any(a.mint_address == SOL_MINT_ADDRESS for a in assets_with_supply)

    return {
        "by_subject_type": subject_type_summary,
        "supply": {
            "tracked_assets_count": len(asset_supplies),
            "assets_with_verified_supply_count": len(assets_with_supply),
            "wsol_mint_is_wrapped_supply_only": wsol_present,
        },
    }


def compute_dex_aggregate_activity(
    inputs: DexAggregateInputs,
    *,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
) -> OnchainActivityResult:
    """Deterministically compute Tracked DEX Aggregate, Observed Pool Trades, and Holder/Supply metrics."""
    as_of = require_utc_datetime(inputs.as_of, field_name="as_of")
    win_end = require_utc_datetime(window_end, field_name="window_end") if window_end else as_of
    win_start = (
        require_utc_datetime(window_start, field_name="window_start")
        if window_start
        else win_end - timedelta(hours=24)
    )

    # Strictly one latest fresh snapshot per pool_id.
    latest_by_pool: dict[uuid.UUID, DexPoolSnapshotInput] = {}
    for snap in inputs.pool_snapshots:
        if not ((as_of - POOL_FRESHNESS_SLA) <= snap.observed_at <= as_of):
            continue
        existing = latest_by_pool.get(snap.pool_id)
        if existing is None or snap.observed_at > existing.observed_at:
            latest_by_pool[snap.pool_id] = snap
    fresh_pools = sorted(latest_by_pool.values(), key=lambda p: str(p.pool_id))

    vol_24h_vals = [p.pool_volume_24h_usd for p in fresh_pools if p.pool_volume_24h_usd is not None]
    vol_1h_vals = [p.pool_volume_1h_usd for p in fresh_pools if p.pool_volume_1h_usd is not None]
    liq_vals = [
        p.pool_liquidity_usd
        for p in fresh_pools
        if p.pool_liquidity_usd is not None and p.pool_liquidity_usd > _ZERO
    ]
    tx_pools = [
        p
        for p in fresh_pools
        if p.buys_24h is not None and p.sells_24h is not None and p.buys_24h >= 0 and p.sells_24h >= 0
    ]

    total_vol_24h = sum(vol_24h_vals, _ZERO) if vol_24h_vals else None
    total_vol_1h = sum(vol_1h_vals, _ZERO) if vol_1h_vals else None
    total_liq = sum(liq_vals, _ZERO) if liq_vals else None
    total_buys = sum(p.buys_24h for p in tx_pools if p.buys_24h is not None)
    total_sells = sum(p.sells_24h for p in tx_pools if p.sells_24h is not None)
    total_txns = total_buys + total_sells
    buy_tx_share = (
        _q4(Decimal(total_buys) / Decimal(total_txns)) if total_txns > 0 else None
    )

    # Matched-cohort 24h liquidity comparison
    anchor_by_pool = {
        a.pool_id: a for a in inputs.liquidity_anchors_24h if a.pool_liquidity_usd > _ZERO
    }
    matched_now = _ZERO
    matched_24h = _ZERO
    matched_count = 0
    for p in fresh_pools:
        if p.pool_liquidity_usd is None or p.pool_liquidity_usd <= _ZERO:
            continue
        anchor = anchor_by_pool.get(p.pool_id)
        if anchor is None:
            continue
        matched_now += p.pool_liquidity_usd
        matched_24h += anchor.pool_liquidity_usd
        matched_count += 1

    matched_change_pct: Decimal | None = None
    if matched_count >= MIN_MATCHED_LIQUIDITY_POOLS and matched_24h >= MIN_MATCHED_BASELINE_LIQUIDITY_USD:
        matched_change_pct = _q2(((matched_now - matched_24h) / matched_24h) * _HUNDRED)

    # Observed pool trades (24h and 6h rolling windows)
    trades_24h = [
        t for t in inputs.observed_trades_24h if (as_of - timedelta(hours=24)) <= t.traded_at <= as_of
    ]
    trades_6h = [
        t for t in trades_24h if (as_of - timedelta(hours=6)) <= t.traded_at <= as_of
    ]

    limitations: list[str] = [
        "tracked_dex_universe_only_not_exhaustive_solana",
        "observed_trades_bounded_to_rotating_deep_detail_pools",
        "tx_from_address_is_signer_not_unique_economic_trader",
    ]
    is_stale = len(fresh_pools) == 0
    if is_stale:
        limitations.append("no_fresh_monitored_or_eligible_pool_snapshots")

    monitored_total = max(inputs.monitored_eligible_pools_total, 0)
    pool_coverage_ratio = (
        _q4(Decimal(len(fresh_pools)) / Decimal(monitored_total)) if monitored_total > 0 else _ZERO
    )

    metrics_json: dict[str, Any] = {
        "dex_aggregate": {
            "active_monitored_eligible_pools_total": monitored_total,
            "fresh_pools_observed_count": len(fresh_pools),
            "total_volume_24h_usd": str(_q2(total_vol_24h)) if total_vol_24h is not None else None,
            "total_volume_1h_usd": str(_q2(total_vol_1h)) if total_vol_1h is not None else None,
            "pools_missing_volume_24h_count": len(fresh_pools) - len(vol_24h_vals),
            "pools_missing_volume_1h_count": len(fresh_pools) - len(vol_1h_vals),
            "buys_24h_count": total_buys,
            "sells_24h_count": total_sells,
            "total_txns_24h_count": total_txns,
            "buy_transaction_share": str(buy_tx_share) if buy_tx_share is not None else None,
            "buy_transaction_share_semantics": "transaction_count_share_not_usd_orderflow",
            "pools_missing_tx_counts": len(fresh_pools) - len(tx_pools),
            "total_two_sided_liquidity_usd": str(_q2(total_liq)) if total_liq is not None else None,
            "matched_cohort_pool_count": matched_count,
            "matched_liquidity_now_usd": str(_q2(matched_now)) if matched_count > 0 else None,
            "matched_liquidity_24h_usd": str(_q2(matched_24h)) if matched_count > 0 else None,
            "matched_liquidity_change_pct": (
                str(matched_change_pct) if matched_change_pct is not None else None
            ),
        },
        "observed_pool_trades": {
            "window_24h": _summarize_trades_window(trades_24h, inputs.smip_anomalous_trade_ids_24h),
            "window_6h": _summarize_trades_window(trades_6h, inputs.smip_anomalous_trade_ids_24h),
        },
        "token_holders_and_supply": _summarize_holders_and_supply(
            inputs.holder_rows, inputs.asset_supplies
        ),
    }

    coverage_metadata: dict[str, Any] = {
        "monitored_eligible_pools_total": monitored_total,
        "fresh_pools_observed_count": len(fresh_pools),
        "dex_pool_coverage_ratio": str(pool_coverage_ratio),
        "deep_detail_pools_observed_count": inputs.deep_detail_pools_observed_count,
        "is_exhaustive": False,
        "coverage_disclosure": (
            f"Aggregated across {len(fresh_pools)} of {monitored_total} monitored/eligible Solana DEX pools; "
            f"observed trades cover {inputs.deep_detail_pools_observed_count} rotating deep-detail pools."
        ),
    }

    return OnchainActivityResult(
        computed_at=as_of,
        window_start=win_start,
        window_end=win_end,
        activity_scope="dex_aggregate",
        source_provider=DEX_SOURCE_PROVIDER,
        is_exhaustive=False,
        is_stale=is_stale,
        metrics_json=metrics_json,
        coverage_metadata=coverage_metadata,
        limitations=limitations,
    )


def compute_network_telemetry(
    *,
    as_of: datetime,
    performance_samples: Any,
    epoch_info: Any,
    expected_sample_count: int = DEFAULT_PERFORMANCE_SAMPLE_LIMIT,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
) -> OnchainActivityResult:
    """Deterministically compute duration-weighted Solana RPC Total TPS & epoch telemetry.

    Formula: `total_tps = SUM(numTransactions) / SUM(samplePeriodSecs)` across the
    latest valid samples (never an unweighted average of per-sample TPS values).
    Zero valid samples yields `total_tps = None` (never `0`).
    """
    as_of_utc = require_utc_datetime(as_of, field_name="as_of")
    win_end = require_utc_datetime(window_end, field_name="window_end") if window_end else as_of_utc
    win_start = (
        require_utc_datetime(window_start, field_name="window_start")
        if window_start
        else win_end - timedelta(hours=1)
    )

    limitations: list[str] = [
        "current_throughput_telemetry_not_historical_analytics",
        "total_tps_includes_consensus_vote_transactions",
        "non_vote_tps_deferred",
        "network_daa_and_total_transfers_deferred",
    ]

    valid_samples: list[dict[str, int]] = []
    discarded_count = 0
    if isinstance(performance_samples, list):
        for raw in performance_samples[:expected_sample_count]:
            if not isinstance(raw, dict):
                discarded_count += 1
                continue
            num_tx = raw.get("numTransactions")
            period_secs = raw.get("samplePeriodSecs")
            num_slots = raw.get("numSlots")
            slot = raw.get("slot")
            if (
                _is_non_neg_int(num_tx)
                and _is_pos_int(period_secs)
                and _is_non_neg_int(num_slots)
                and _is_non_neg_int(slot)
            ):
                valid_samples.append(
                    {
                        "slot": slot,
                        "numTransactions": num_tx,
                        "numSlots": num_slots,
                        "samplePeriodSecs": period_secs,
                    }
                )
            else:
                discarded_count += 1

    total_transactions = sum(s["numTransactions"] for s in valid_samples)
    total_slots = sum(s["numSlots"] for s in valid_samples)
    total_period_secs = sum(s["samplePeriodSecs"] for s in valid_samples)
    latest_sample_slot = max((s["slot"] for s in valid_samples), default=None)

    total_tps: Decimal | None = None
    slots_per_second: Decimal | None = None
    is_stale = False
    if valid_samples and total_period_secs > 0:
        total_tps = _q2(Decimal(total_transactions) / Decimal(total_period_secs))
        slots_per_second = _q4(Decimal(total_slots) / Decimal(total_period_secs))
        if len(valid_samples) < expected_sample_count:
            limitations.append(
                f"partial_rpc_performance_samples_{len(valid_samples)}_of_{expected_sample_count}"
            )
    else:
        is_stale = True
        limitations.append("zero_valid_rpc_performance_samples")

    epoch_metrics: dict[str, Any] = {
        "epoch": None,
        "slot_index": None,
        "slots_in_epoch": None,
        "epoch_progress_pct": None,
        "absolute_slot": None,
        "block_height": None,
        "transaction_count": None,
    }
    if isinstance(epoch_info, dict):
        epoch = epoch_info.get("epoch")
        slot_index = epoch_info.get("slotIndex")
        slots_in_epoch = epoch_info.get("slotsInEpoch")
        abs_slot = epoch_info.get("absoluteSlot")
        block_height = epoch_info.get("blockHeight")
        tx_count = epoch_info.get("transactionCount")

        if _is_non_neg_int(epoch):
            epoch_metrics["epoch"] = epoch
        if _is_non_neg_int(slot_index):
            epoch_metrics["slot_index"] = slot_index
        if _is_pos_int(slots_in_epoch):
            epoch_metrics["slots_in_epoch"] = slots_in_epoch
        if _is_non_neg_int(slot_index) and _is_pos_int(slots_in_epoch):
            epoch_metrics["epoch_progress_pct"] = str(
                _q2((Decimal(slot_index) / Decimal(slots_in_epoch)) * _HUNDRED)
            )
        if _is_non_neg_int(abs_slot):
            epoch_metrics["absolute_slot"] = abs_slot
        if _is_non_neg_int(block_height):
            epoch_metrics["block_height"] = block_height
        if _is_non_neg_int(tx_count):
            epoch_metrics["transaction_count"] = tx_count
    else:
        limitations.append("epoch_info_unavailable")

    metrics_json: dict[str, Any] = {
        "throughput": {
            "total_tps": str(total_tps) if total_tps is not None else None,
            "slots_per_second": str(slots_per_second) if slots_per_second is not None else None,
            "sample_count": len(valid_samples),
            "expected_sample_count": expected_sample_count,
            "discarded_invalid_sample_count": discarded_count,
            "total_sample_period_secs": total_period_secs,
            "total_transactions": total_transactions,
            "latest_sample_slot": latest_sample_slot,
            "includes_consensus_vote_transactions": True,
        },
        "epoch_telemetry": epoch_metrics,
    }

    coverage_metadata: dict[str, Any] = {
        "rpc_method_throughput": "getRecentPerformanceSamples",
        "rpc_method_epoch": "getEpochInfo",
        "sample_count": len(valid_samples),
        "total_sample_period_secs": total_period_secs,
        "is_exhaustive": False,
        "coverage_disclosure": (
            "Solana JSON-RPC current throughput telemetry only (total TPS including consensus votes); "
            "non-vote TPS, network-wide DAA, and transfer analytics are deferred."
        ),
    }

    return OnchainActivityResult(
        computed_at=as_of_utc,
        window_start=win_start,
        window_end=win_end,
        activity_scope="network",
        source_provider=NETWORK_SOURCE_PROVIDER,
        is_exhaustive=False,
        is_stale=is_stale,
        metrics_json=metrics_json,
        coverage_metadata=coverage_metadata,
        limitations=limitations,
    )


# ---------------------------------------------------------------------------
# PostgreSQL loaders & persistence helpers
# ---------------------------------------------------------------------------


async def load_dex_aggregate_inputs(
    session: AsyncSession,
    *,
    as_of: datetime,
) -> DexAggregateInputs:
    """Load deduplicated PostgreSQL inputs for `dex_aggregate` on-chain activity."""
    as_of_utc = require_utc_datetime(as_of, field_name="as_of")
    pool_cutoff = as_of_utc - POOL_FRESHNESS_SLA
    anchor_target = as_of_utc - LIQUIDITY_ANCHOR_TARGET
    anchor_low = anchor_target - LIQUIDITY_ANCHOR_TOLERANCE
    anchor_high = anchor_target + LIQUIDITY_ANCHOR_TOLERANCE
    trades_cutoff = as_of_utc - timedelta(hours=24)

    monitored_total = int(
        (
            await session.execute(
                select(func.count())
                .select_from(Pool)
                .where(Pool.monitoring_status.in_(("eligible", "monitored")))
            )
        ).scalar_one()
    )
    deep_detail_count = int(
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

    latest_pool_rows = (
        await session.execute(
            select(
                PoolSnapshot.pool_id,
                PoolSnapshot.pool_volume_24h_usd,
                PoolSnapshot.pool_volume_1h_usd,
                PoolSnapshot.pool_liquidity_usd,
                PoolSnapshot.buys_24h,
                PoolSnapshot.sells_24h,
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
    ).all()
    pool_snapshots = tuple(
        DexPoolSnapshotInput(
            pool_id=r.pool_id,
            pool_volume_24h_usd=r.pool_volume_24h_usd,
            pool_volume_1h_usd=r.pool_volume_1h_usd,
            pool_liquidity_usd=r.pool_liquidity_usd,
            buys_24h=r.buys_24h,
            sells_24h=r.sells_24h,
            observed_at=r.observed_at,
        )
        for r in latest_pool_rows
    )

    fresh_pool_ids = [p.pool_id for p in pool_snapshots]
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
        for r in anchor_rows:
            skew = abs((r.observed_at - anchor_target).total_seconds())
            existing = best_by_pool.get(r.pool_id)
            if existing is None or (
                skew < existing[0]
                or (skew == existing[0] and (r.observed_at, r.id) > (existing[1], existing[2]))
            ):
                best_by_pool[r.pool_id] = (skew, r.observed_at, r.id, r.pool_liquidity_usd)
        for pid, (_, obs_at, _, liq) in best_by_pool.items():
            anchors.append(
                PoolLiquidityAnchor(pool_id=pid, pool_liquidity_usd=liq, observed_at=obs_at)
            )

    trade_rows = (
        await session.execute(
            select(
                PoolTrade.id,
                PoolTrade.pool_id,
                PoolTrade.kind,
                PoolTrade.pool_volume_usd,
                PoolTrade.is_anomalous,
                PoolTrade.tx_from_address,
                PoolTrade.traded_at,
            )
            .join(Pool, Pool.id == PoolTrade.pool_id)
            .where(
                Pool.monitoring_status.in_(("eligible", "monitored")),
                PoolTrade.traded_at >= trades_cutoff,
                PoolTrade.traded_at <= as_of_utc,
            )
        )
    ).all()
    observed_trades = tuple(
        ObservedTradeInput(
            trade_id=r.id,
            pool_id=r.pool_id,
            kind=r.kind,
            pool_volume_usd=r.pool_volume_usd,
            is_anomalous=r.is_anomalous,
            tx_from_address=r.tx_from_address,
            traded_at=r.traded_at,
        )
        for r in trade_rows
    )

    # Exact trade-ID join against SMIP `anomalous_trade` intelligence events
    anom_event_rows = (
        await session.execute(
            select(IntelligenceEvent.metrics_json).where(
                IntelligenceEvent.event_type == "anomalous_trade",
                IntelligenceEvent.detected_at >= trades_cutoff,
                IntelligenceEvent.detected_at <= as_of_utc,
            )
        )
    ).scalars().all()
    smip_anom_ids: set[int] = set()
    for metrics in anom_event_rows:
        if not isinstance(metrics, dict):
            continue
        raw_tid = metrics.get("trade_id")
        if _is_pos_int(raw_tid):
            smip_anom_ids.add(raw_tid)
        elif isinstance(raw_tid, str) and raw_tid.strip().isdigit():
            smip_anom_ids.add(int(raw_tid.strip()))

    # Holder rows (preceding 24h) & active asset supply
    holder_db_rows = (
        await session.execute(
            select(
                TokenHolderSnapshot.asset_id,
                Asset.symbol,
                TokenHolderSnapshot.subject_type,
                TokenHolderSnapshot.rank,
                TokenHolderSnapshot.pct_supply,
                TokenHolderSnapshot.is_lp_or_program,
                TokenHolderSnapshot.observed_at,
            )
            .join(Asset, Asset.id == TokenHolderSnapshot.asset_id)
            .where(
                Asset.is_active.is_(True),
                TokenHolderSnapshot.observed_at >= trades_cutoff,
                TokenHolderSnapshot.observed_at <= as_of_utc,
            )
        )
    ).all()
    holder_rows = tuple(
        HolderRowInput(
            asset_id=r.asset_id,
            symbol=r.symbol,
            subject_type=r.subject_type,
            rank=r.rank,
            pct_supply=r.pct_supply,
            is_lp_or_program=r.is_lp_or_program,
            observed_at=r.observed_at,
        )
        for r in holder_db_rows
    )

    asset_db_rows = (
        await session.execute(
            select(Asset.id, Asset.mint_address, Asset.symbol, Asset.total_supply).where(
                Asset.is_active.is_(True)
            )
        )
    ).all()
    asset_supplies = tuple(
        AssetSupplyInput(
            asset_id=r.id,
            mint_address=r.mint_address,
            symbol=r.symbol,
            total_supply=r.total_supply,
        )
        for r in asset_db_rows
    )

    return DexAggregateInputs(
        as_of=as_of_utc,
        monitored_eligible_pools_total=monitored_total,
        pool_snapshots=pool_snapshots,
        liquidity_anchors_24h=tuple(anchors),
        observed_trades_24h=observed_trades,
        smip_anomalous_trade_ids_24h=frozenset(smip_anom_ids),
        holder_rows=holder_rows,
        asset_supplies=asset_supplies,
        deep_detail_pools_observed_count=deep_detail_count,
    )


async def compute_and_persist_dex_aggregate(
    session: AsyncSession,
    *,
    as_of: datetime,
) -> tuple[OnchainActivitySnapshot, bool]:
    """Compute and idempotently persist the `dex_aggregate` OnchainActivitySnapshot."""
    as_of_utc = require_utc_datetime(as_of, field_name="as_of")
    win_end = floor_to_hour_utc(as_of_utc)
    win_start = win_end - timedelta(hours=24)

    inputs = await load_dex_aggregate_inputs(session, as_of=as_of_utc)
    result = compute_dex_aggregate_activity(inputs, window_start=win_start, window_end=win_end)
    return await persist_onchain_activity_snapshot(
        session,
        computed_at=result.computed_at,
        window_start=result.window_start,
        window_end=result.window_end,
        activity_scope=result.activity_scope,
        source_provider=result.source_provider,
        is_exhaustive=result.is_exhaustive,
        is_stale=result.is_stale,
        metrics_json=result.metrics_json,
        coverage_metadata=result.coverage_metadata,
        limitations=result.limitations,
    )


async def compute_and_persist_network_telemetry(
    session: AsyncSession,
    *,
    rpc_provider: SolanaRPCProvider,
    as_of: datetime,
    sample_limit: int = DEFAULT_PERFORMANCE_SAMPLE_LIMIT,
) -> tuple[OnchainActivitySnapshot, bool]:
    """Fetch Solana RPC throughput/epoch telemetry and idempotently persist `network` snapshot."""
    as_of_utc = require_utc_datetime(as_of, field_name="as_of")
    win_end = floor_to_hour_utc(as_of_utc)
    win_start = win_end - timedelta(hours=1)

    perf_resp = await rpc_provider.sol_get_recent_performance_samples(limit=sample_limit)
    if perf_resp.error is not None:
        raise RuntimeError(f"Solana RPC getRecentPerformanceSamples error: {perf_resp.error}")
    epoch_resp = await rpc_provider.sol_get_epoch_info()
    if epoch_resp.error is not None:
        raise RuntimeError(f"Solana RPC getEpochInfo error: {epoch_resp.error}")

    result = compute_network_telemetry(
        as_of=as_of_utc,
        performance_samples=perf_resp.result,
        epoch_info=epoch_resp.result,
        expected_sample_count=sample_limit,
        window_start=win_start,
        window_end=win_end,
    )
    return await persist_onchain_activity_snapshot(
        session,
        computed_at=result.computed_at,
        window_start=result.window_start,
        window_end=result.window_end,
        activity_scope=result.activity_scope,
        source_provider=result.source_provider,
        is_exhaustive=result.is_exhaustive,
        is_stale=result.is_stale,
        metrics_json=result.metrics_json,
        coverage_metadata=result.coverage_metadata,
        limitations=result.limitations,
    )
