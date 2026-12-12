"""Centralized, configurable thresholds for deterministic intelligence detectors.

All thresholds are conservative monitoring signals, not investment advice or
price predictions. Every detector documents its formula, required fields,
minimum observation count, freshness window, and severity cutoffs.
"""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class IntelligenceThresholds:
    # A. Aggregated token price movement (CoinGecko token_market_snapshots)
    price_move_1h_warning_pct: Decimal = Decimal("5.0")
    price_move_1h_critical_pct: Decimal = Decimal("10.0")
    price_move_24h_warning_pct: Decimal = Decimal("10.0")
    price_move_24h_critical_pct: Decimal = Decimal("20.0")
    price_move_7d_warning_pct: Decimal = Decimal("20.0")
    price_move_7d_critical_pct: Decimal = Decimal("35.0")
    price_horizon_tolerance_seconds: int = 900  # +/- 15m matching window
    volatility_min_observations: int = 7  # >= 6 log returns
    volatility_warning_log_std: Decimal = Decimal("0.04")
    volatility_critical_log_std: Decimal = Decimal("0.08")

    # B. Pool-vs-market price dislocation
    dislocation_max_skew_seconds: int = 600  # max gap between pool & market observed_at
    dislocation_min_pool_liquidity_usd: Decimal = Decimal("100000")
    dislocation_warning_pct: Decimal = Decimal("1.5")
    dislocation_critical_pct: Decimal = Decimal("5.0")

    # C. Pool volume spike (hourly OHLCV candles)
    volume_spike_min_baseline_candles: int = 24
    volume_spike_lookback_candles: int = 72
    volume_spike_min_current_usd: Decimal = Decimal("10000")
    volume_spike_warning_ratio: Decimal = Decimal("3.0")
    volume_spike_critical_ratio: Decimal = Decimal("6.0")

    # D. Pool liquidity shift (same-pool snapshots)
    liquidity_shift_max_gap_seconds: int = 86400  # 24h max gap between compared snapshots
    liquidity_shift_min_abs_usd: Decimal = Decimal("50000")
    liquidity_shift_warning_pct: Decimal = Decimal("15.0")
    liquidity_shift_critical_pct: Decimal = Decimal("30.0")

    # E. Pool orderflow imbalance (recent pool trades)
    orderflow_window_seconds: int = 3600
    orderflow_min_trades: int = 20
    orderflow_min_volume_usd: Decimal = Decimal("25000")
    orderflow_warning_imbalance: Decimal = Decimal("0.60")  # |buy-sell| / (buy+sell)
    orderflow_critical_imbalance: Decimal = Decimal("0.80")

    # G. Anomalous trade detection
    anomalous_trade_min_baseline_trades: int = 20
    anomalous_trade_abs_warning_usd: Decimal = Decimal("25000")
    anomalous_trade_abs_critical_usd: Decimal = Decimal("100000")
    anomalous_trade_median_multiplier: Decimal = Decimal("15.0")
    anomalous_trade_min_statistical_usd: Decimal = Decimal("5000")

    # H. Unclassified holder concentration (strictly NOT wallet-owner concentration)
    holder_top_n: int = 5
    holder_unclassified_warning_pct: Decimal = Decimal("50.0")
    holder_unclassified_critical_pct: Decimal = Decimal("75.0")

    # I. V2.2 Snapshot-based pool volume fallback (used only when OHLCV history < 24 candles)
    snapshot_volume_min_baseline_obs: int = 6
    snapshot_volume_lookback_obs: int = 24
    snapshot_volume_max_age_seconds: int = 7200
    snapshot_volume_min_liquidity_usd: Decimal = Decimal("10000")
    snapshot_volume_min_current_usd: Decimal = Decimal("10000")
    snapshot_volume_warning_ratio: Decimal = Decimal("3.0")
    snapshot_volume_critical_ratio: Decimal = Decimal("6.0")

    # J. V2.2 Emerging / Probation pool lightweight activity
    emerging_pool_min_observations: int = 2
    emerging_pool_min_liquidity_usd: Decimal = Decimal("25000")
    emerging_pool_min_volume_24h_usd: Decimal = Decimal("25000")
    emerging_pool_critical_liquidity_usd: Decimal = Decimal("100000")
    emerging_pool_critical_volume_24h_usd: Decimal = Decimal("100000")
    emerging_pool_max_age_hours: int = 72

    # K. V2.2 Cross-pool price divergence & tracked-pool liquidity comparison
    cross_pool_min_liquidity_usd: Decimal = Decimal("25000")
    cross_pool_max_skew_seconds: int = 600
    cross_pool_price_warning_pct: Decimal = Decimal("2.0")
    cross_pool_price_critical_pct: Decimal = Decimal("5.0")
    cross_pool_liquidity_dominance_warning_ratio: Decimal = Decimal("3.0")
    cross_pool_liquidity_dominance_critical_ratio: Decimal = Decimal("10.0")
    cross_pool_liquidity_min_total_usd: Decimal = Decimal("100000")

    # L. V2.2 Token-level multi-pool aggregation
    token_aggregate_min_pools: int = 2
    token_aggregate_max_skew_seconds: int = 1800
    token_aggregate_min_combined_liquidity_usd: Decimal = Decimal("100000")
    token_aggregate_min_combined_volume_24h_usd: Decimal = Decimal("100000")
    token_aggregate_warning_dispersion_pct: Decimal = Decimal("2.5")
    token_aggregate_critical_dispersion_pct: Decimal = Decimal("6.0")
