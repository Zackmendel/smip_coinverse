"""Financial precision and derived-metric rounding policies.

Policy:
- Raw provider values (prices, volumes, liquidity, supplies, token amounts,
  percentages) are stored in PostgreSQL unconstrained NUMERIC columns with ZERO
  silent rounding or truncation during ingestion.
- Derived metrics computed by SMIP (e.g., ratios, concentration shares,
  percentage deltas, display USD values) use explicit Decimal quantization with
  ROUND_HALF_EVEN (banker's rounding) via the helpers below.
"""

from decimal import Decimal, ROUND_HALF_EVEN

DERIVED_USD_QUANTUM = Decimal("0.01")
DERIVED_PRICE_QUANTUM = Decimal("0.00000001")
DERIVED_PCT_QUANTUM = Decimal("0.000001")
DERIVED_RATIO_QUANTUM = Decimal("0.00000001")


def round_derived_usd(value: Decimal) -> Decimal:
    """Round a derived USD summary value to 2 decimal places (ROUND_HALF_EVEN)."""
    return value.quantize(DERIVED_USD_QUANTUM, rounding=ROUND_HALF_EVEN)


def round_derived_price(value: Decimal) -> Decimal:
    """Round a derived price or price ratio to 8 decimal places (ROUND_HALF_EVEN)."""
    return value.quantize(DERIVED_PRICE_QUANTUM, rounding=ROUND_HALF_EVEN)


def round_derived_pct(value: Decimal) -> Decimal:
    """Round a derived percentage metric to 6 decimal places (ROUND_HALF_EVEN)."""
    return value.quantize(DERIVED_PCT_QUANTUM, rounding=ROUND_HALF_EVEN)


def round_derived_ratio(value: Decimal) -> Decimal:
    """Round a derived dimensionless ratio to 8 decimal places (ROUND_HALF_EVEN)."""
    return value.quantize(DERIVED_RATIO_QUANTUM, rounding=ROUND_HALF_EVEN)
