"""Pure normalizer for Solana RPC getTokenSupply responses."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from backend.ingestion.normalizers.coercions import (
    require_non_empty_str,
    to_decimal,
    to_int,
    unwrap_model,
)
from backend.ingestion.normalizers.errors import NormalizationError

WRAPPED_SOL_MINT = "So11111111111111111111111111111111111111112"


@dataclass(frozen=True, slots=True)
class NormalizedTokenSupply:
    """Normalized on-chain SPL mint supply metadata.

    For wrapped SOL (WSOL, `So11111111111111111111111111111111111111112`),
    `supply_scope` is explicitly marked `"wrapped_mint_only"` and
    `is_wrapped_native` is `True` so callers never treat WSOL mint supply as
    total native or circulating SOL supply.
    """

    mint_address: str
    decimals: int
    raw_amount: str
    total_supply: Decimal
    slot: int | None
    is_wrapped_native: bool
    supply_scope: str
    source: str = "solana_rpc"

    def to_asset_update_dict(self) -> dict[str, Any]:
        """Return fields suitable for `upsert_asset`."""
        return {
            "mint_address": self.mint_address,
            "decimals": self.decimals,
            "total_supply": self.total_supply,
        }


def normalize_solana_token_supply(
    payload: Any,
    *,
    mint_address: str,
    is_wrapped_native: bool | None = None,
    source: str = "solana_rpc",
) -> NormalizedTokenSupply:
    """Normalize a Solana RPC `getTokenSupply` response into `NormalizedTokenSupply`."""
    data = unwrap_model(payload)
    mint = require_non_empty_str(mint_address, record_ref="token_supply", field="mint_address")
    ref = f"token_supply:{mint}"

    if not isinstance(data, dict):
        raise NormalizationError("expected dict or SolanaRPCResponse", record_ref=ref, field="payload")

    if data.get("error") is not None:
        raise NormalizationError(f"RPC error present: {data['error']!r}", record_ref=ref, field="error")

    result = data.get("result")
    if not isinstance(result, dict):
        raise NormalizationError("missing or invalid 'result' object", record_ref=ref, field="result")

    context = result.get("context")
    slot = to_int(context.get("slot"), record_ref=ref, field="result.context.slot") if isinstance(context, dict) else None

    val = result.get("value")
    if not isinstance(val, dict):
        raise NormalizationError("missing or invalid 'result.value' object", record_ref=ref, field="result.value")

    raw_amount = require_non_empty_str(val.get("amount"), record_ref=ref, field="result.value.amount")
    if not raw_amount.isdigit():
        raise NormalizationError(
            f"raw token amount must be non-negative integer digits, got {raw_amount!r}",
            record_ref=ref,
            field="result.value.amount",
        )

    decimals = to_int(val.get("decimals"), record_ref=ref, field="result.value.decimals", required=True)
    assert decimals is not None
    if decimals < 0 or decimals > 18:
        raise NormalizationError(f"decimals out of expected SPL range [0, 18]: {decimals}", record_ref=ref, field="result.value.decimals")

    # Prefer uiAmountString (exact string) over uiAmount to avoid any float formatting ambiguity
    ui_amount_raw = val.get("uiAmountString")
    if ui_amount_raw is None:
        ui_amount_raw = val.get("uiAmount")
    total_supply = to_decimal(ui_amount_raw, record_ref=ref, field="result.value.uiAmountString", required=True)
    assert total_supply is not None

    wrapped = (mint == WRAPPED_SOL_MINT) if is_wrapped_native is None else is_wrapped_native
    supply_scope = "wrapped_mint_only" if wrapped else "spl_mint"

    return NormalizedTokenSupply(
        mint_address=mint,
        decimals=decimals,
        raw_amount=raw_amount,
        total_supply=total_supply,
        slot=slot,
        is_wrapped_native=wrapped,
        supply_scope=supply_scope,
        source=source,
    )
