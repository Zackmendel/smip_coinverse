"""Pure normalizers for token holder and largest-account snapshots.

Strict account-vs-owner semantics:
- `normalize_onchain_top_holders` emits `subject_type='provider_unclassified'`,
  `token_account_address=None`, `owner_address=None`. It sets
  `is_lp_or_program=True` ONLY when the provider explicitly labels the holder
  `"LP"`, and `None` otherwise (never infers LP/program ownership without evidence).
- `normalize_solana_largest_accounts` emits `subject_type='token_account'`,
  `token_account_address=address`, `owner_address=None` (never equates SPL
  token accounts with unique wallet owners).
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
import uuid

from backend.ingestion.normalizers.coercions import (
    optional_str,
    require_non_empty_str,
    to_decimal,
    to_int,
    unwrap_model,
)
from backend.ingestion.normalizers.errors import NormalizationError
from backend.ingestion.timestamps import floor_utc_minute, parse_utc_timestamp


@dataclass(frozen=True, slots=True)
class NormalizedTokenHolderSnapshot:
    mint_address: str
    subject_type: str
    subject_address: str
    token_account_address: str | None
    owner_address: str | None
    rank: int | None
    label: str | None
    is_lp_or_program: bool | None
    amount: Decimal | None
    pct_supply: Decimal | None
    value_usd: Decimal | None
    total_supply_snapshot: Decimal | None
    slot: int | None
    source: str
    observed_at: datetime

    def to_repository_row(
        self,
        *,
        asset_id: uuid.UUID,
        ingestion_run_id: uuid.UUID | None = None,
        raw_api_response_id: int | None = None,
    ) -> dict[str, Any]:
        return {
            "asset_id": asset_id,
            "ingestion_run_id": ingestion_run_id,
            "raw_api_response_id": raw_api_response_id,
            "subject_type": self.subject_type,
            "subject_address": self.subject_address,
            "token_account_address": self.token_account_address,
            "owner_address": self.owner_address,
            "rank": self.rank,
            "label": self.label,
            "is_lp_or_program": self.is_lp_or_program,
            "amount": self.amount,
            "pct_supply": self.pct_supply,
            "value_usd": self.value_usd,
            "total_supply_snapshot": self.total_supply_snapshot,
            "slot": self.slot,
            "source": self.source,
            "observed_at": self.observed_at,
        }


def normalize_onchain_top_holders(
    payload: Any,
    *,
    mint_address: str,
    source: str = "onchain",
) -> list[NormalizedTokenHolderSnapshot]:
    """Normalize `OnchainProvider.gt_get_token_top_holders` response.

    Preserves `subject_type='provider_unclassified'` and uses the provider's
    exact UTC `attributes.last_updated_at` timestamp.
    """
    mint = require_non_empty_str(mint_address, record_ref="top_holders", field="mint_address")
    ref_base = f"top_holders:{mint}"

    obj = unwrap_model(payload)
    if not isinstance(obj, dict):
        raise NormalizationError("expected dict or OnchainResponse", record_ref=ref_base, field="payload")

    inner = obj.get("data")
    if isinstance(inner, dict) and "data" in inner:
        inner = inner["data"]
    if not isinstance(inner, dict) or not isinstance(inner.get("attributes"), dict):
        raise NormalizationError("missing or invalid 'attributes'", record_ref=ref_base, field="attributes")

    attrs = inner["attributes"]
    last_updated_raw = attrs.get("last_updated_at")
    if last_updated_raw is None:
        raise NormalizationError("missing required 'last_updated_at'", record_ref=ref_base, field="attributes.last_updated_at")
    try:
        observed_at = parse_utc_timestamp(last_updated_raw, field_name="attributes.last_updated_at")
    except ValueError as exc:
        raise NormalizationError(str(exc), record_ref=ref_base, field="attributes.last_updated_at") from exc

    holders = attrs.get("holders")
    if not isinstance(holders, list):
        raise NormalizationError("missing or invalid 'holders' list", record_ref=ref_base, field="attributes.holders")

    results: list[NormalizedTokenHolderSnapshot] = []
    for idx, raw_holder in enumerate(holders):
        ref = f"{ref_base}[{idx}]"
        if not isinstance(raw_holder, dict):
            raise NormalizationError("expected holder dict", record_ref=ref, field="holder")

        address = require_non_empty_str(raw_holder.get("address"), record_ref=ref, field="address")
        label = optional_str(raw_holder.get("label"), record_ref=ref, field="label")
        # Only mark is_lp_or_program=True when provider supplies explicit LP label; otherwise None (unknown)
        is_lp_or_program = True if label is not None and label.upper() == "LP" else None

        results.append(
            NormalizedTokenHolderSnapshot(
                mint_address=mint,
                subject_type="provider_unclassified",
                subject_address=address,
                token_account_address=None,
                owner_address=None,
                rank=to_int(raw_holder.get("rank"), record_ref=ref, field="rank"),
                label=label,
                is_lp_or_program=is_lp_or_program,
                amount=to_decimal(raw_holder.get("amount"), record_ref=ref, field="amount"),
                pct_supply=to_decimal(raw_holder.get("percentage"), record_ref=ref, field="percentage"),
                value_usd=to_decimal(raw_holder.get("value"), record_ref=ref, field="value"),
                total_supply_snapshot=None,
                slot=None,
                source=source,
                observed_at=observed_at,
            )
        )

    return results


def normalize_solana_largest_accounts(
    payload: Any,
    *,
    mint_address: str,
    fetch_started_at: datetime,
    total_supply_snapshot: Decimal | None = None,
    source: str = "solana_rpc",
) -> list[NormalizedTokenHolderSnapshot]:
    """Normalize Solana RPC `getTokenLargestAccounts` response.

    Emits `subject_type='token_account'` with `token_account_address=address`
    and `owner_address=None` — never assuming SPL token accounts are wallet owners.
    Uses `floor_utc_minute(fetch_started_at)` reused across all accounts in the response.
    """
    mint = require_non_empty_str(mint_address, record_ref="largest_accounts", field="mint_address")
    ref_base = f"largest_accounts:{mint}"

    try:
        observed_at = floor_utc_minute(fetch_started_at)
    except ValueError as exc:
        raise NormalizationError(str(exc), record_ref=ref_base, field="fetch_started_at") from exc

    data = unwrap_model(payload)
    if not isinstance(data, dict):
        raise NormalizationError("expected dict or SolanaRPCResponse", record_ref=ref_base, field="payload")

    if data.get("error") is not None:
        raise NormalizationError(f"RPC error present: {data['error']!r}", record_ref=ref_base, field="error")

    result = data.get("result")
    if not isinstance(result, dict):
        raise NormalizationError("missing or invalid 'result'", record_ref=ref_base, field="result")

    context = result.get("context")
    slot = to_int(context.get("slot"), record_ref=ref_base, field="result.context.slot") if isinstance(context, dict) else None

    accounts = result.get("value")
    if not isinstance(accounts, list):
        raise NormalizationError("missing or invalid 'result.value' list", record_ref=ref_base, field="result.value")

    results: list[NormalizedTokenHolderSnapshot] = []
    for idx, acc in enumerate(accounts):
        ref = f"{ref_base}[{idx}]"
        if not isinstance(acc, dict):
            raise NormalizationError("expected account dict", record_ref=ref, field="account")

        account_addr = require_non_empty_str(acc.get("address"), record_ref=ref, field="address")
        ui_amount_raw = acc.get("uiAmountString")
        if ui_amount_raw is None:
            ui_amount_raw = acc.get("uiAmount")
        amount = to_decimal(ui_amount_raw, record_ref=ref, field="uiAmountString", required=True)

        results.append(
            NormalizedTokenHolderSnapshot(
                mint_address=mint,
                subject_type="token_account",
                subject_address=account_addr,
                token_account_address=account_addr,
                owner_address=None,
                rank=idx + 1,
                label=None,
                is_lp_or_program=None,
                amount=amount,
                pct_supply=None,
                value_usd=None,
                total_supply_snapshot=total_supply_snapshot,
                slot=slot,
                source=source,
                observed_at=observed_at,
            )
        )

    return results
