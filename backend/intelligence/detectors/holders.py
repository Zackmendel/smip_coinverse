"""Category H: Holder concentration detector with strict subject_type enforcement.

Critical semantic boundaries:
- NEVER describes `provider_unclassified` or `token_account` rows as
  wallet-owner concentration.
- Wallet-owner concentration (`wallet_owner_concentration`) is ONLY computed
  when verified `subject_type='wallet_owner'` rows exist; otherwise it is
  explicitly skipped as deferred/unsupported.
- Provider-unclassified top-N concentration is emitted strictly under
  `unclassified_holder_concentration` with explicit caveats.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import uuid

from backend.db.precision import round_derived_pct
from backend.intelligence.thresholds import IntelligenceThresholds
from backend.intelligence.types import DetectedEvent, DetectorOutcome


@dataclass(frozen=True, slots=True)
class HolderPoint:
    snapshot_id: int
    raw_api_response_id: int | None
    subject_type: str  # 'token_account' | 'wallet_owner' | 'provider_unclassified'
    subject_address: str
    owner_address: str | None
    rank: int | None
    label: str | None
    pct_supply: Decimal | None
    observed_at: datetime
    source: str


def detect_holder_concentration(
    *,
    asset_id: uuid.UUID,
    symbol: str,
    holders: list[HolderPoint],
    thresholds: IntelligenceThresholds,
) -> DetectorOutcome:
    """Evaluate concentration while strictly preserving subject_type boundaries."""
    name = f"holder_concentration[{symbol}]"
    if not holders:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=0,
            skip_reason="no_holder_snapshots: no holder records persisted",
        )

    # Use the latest observation timestamp per subject_type
    wallet_owners = [h for h in holders if h.subject_type == "wallet_owner" and h.owner_address is not None]
    if wallet_owners:
        latest_ts = max(h.observed_at for h in wallet_owners)
        batch = sorted(
            [h for h in wallet_owners if h.observed_at == latest_ts and h.pct_supply is not None],
            key=lambda h: (h.rank if h.rank is not None else 9999),
        )
        top_n = batch[: thresholds.holder_top_n]
        if not top_n:
            return DetectorOutcome(
                detector_name=name,
                status="skipped",
                observations_analyzed=len(wallet_owners),
                skip_reason="missing_pct_supply: wallet_owner rows lack pct_supply",
            )
        top_pct = round_derived_pct(sum((h.pct_supply for h in top_n if h.pct_supply is not None), Decimal("0")))
        events: list[DetectedEvent] = []
        if top_pct >= thresholds.holder_unclassified_warning_pct:
            severity = "critical" if top_pct >= thresholds.holder_unclassified_critical_pct else "warning"
            events.append(
                DetectedEvent(
                    asset_id=asset_id,
                    event_type="wallet_owner_concentration",
                    severity=severity,
                    title=f"{symbol} top-{len(top_n)} verified wallet owners hold {top_pct}% of supply",
                    summary=f"Top {len(top_n)} verified wallet owners hold {top_pct}% of {symbol} supply.",
                    metrics={
                        "subject_type": "wallet_owner",
                        "top_n": len(top_n),
                        "top_n_pct_supply": top_pct,
                        "snapshot_ids": [h.snapshot_id for h in top_n],
                        "observed_at": latest_ts,
                    },
                    dedupe_key=f"wallet_owner_concentration:{asset_id}:{latest_ts.isoformat()}",
                    detected_at=latest_ts,
                )
            )
        return DetectorOutcome(
            detector_name=name,
            status="ok",
            observations_analyzed=len(batch),
            events=tuple(events),
        )

    # No verified wallet_owner rows exist -> explicitly skip wallet-owner concentration
    # and report only clearly labeled provider_unclassified concentration if pct_supply exists.
    unclassified = [h for h in holders if h.subject_type == "provider_unclassified" and h.pct_supply is not None]
    if not unclassified:
        return DetectorOutcome(
            detector_name=name,
            status="skipped",
            observations_analyzed=len(holders),
            skip_reason=(
                "deferred_wallet_owner_concentration: no verified wallet_owner records and "
                "no pct_supply on token_account records"
            ),
        )

    latest_ts = max(h.observed_at for h in unclassified)
    batch = sorted(
        [h for h in unclassified if h.observed_at == latest_ts],
        key=lambda h: (h.rank if h.rank is not None else 9999),
    )
    top_n = batch[: thresholds.holder_top_n]
    top_pct = round_derived_pct(sum((h.pct_supply for h in top_n if h.pct_supply is not None), Decimal("0")))

    events = []
    if top_pct >= thresholds.holder_unclassified_warning_pct:
        severity = "critical" if top_pct >= thresholds.holder_unclassified_critical_pct else "warning"
        events.append(
            DetectedEvent(
                asset_id=asset_id,
                event_type="unclassified_holder_concentration",
                severity=severity,
                title=f"{symbol} top-{len(top_n)} unclassified holder addresses hold {top_pct}% of supply",
                summary=(
                    f"Top {len(top_n)} provider-unclassified addresses for {symbol} represent "
                    f"{top_pct}% of supply (may include LP vaults or program accounts; "
                    f"NOT verified unique wallet-owner concentration)."
                ),
                metrics={
                    "subject_type": "provider_unclassified",
                    "verified_wallet_owner_data": False,
                    "top_n": len(top_n),
                    "top_n_pct_supply": top_pct,
                    "provider_labels_present": [h.label for h in top_n if h.label is not None],
                    "snapshot_ids": [h.snapshot_id for h in top_n],
                    "raw_api_response_ids": sorted({h.raw_api_response_id for h in top_n if h.raw_api_response_id is not None}),
                    "source": top_n[0].source,
                    "observed_at": latest_ts,
                    "warning_threshold_pct": thresholds.holder_unclassified_warning_pct,
                    "critical_threshold_pct": thresholds.holder_unclassified_critical_pct,
                },
                dedupe_key=f"unclassified_holder_concentration:{asset_id}:{latest_ts.isoformat()}",
                detected_at=latest_ts,
            )
        )

    return DetectorOutcome(
        detector_name=name,
        status="ok",
        observations_analyzed=len(batch),
        events=tuple(events),
    )
