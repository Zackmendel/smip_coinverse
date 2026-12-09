# SMIP Data Model & Provenance Specification

PostgreSQL 16 is the operational database and single source of truth for SMIP. The schema is managed via SQLAlchemy 2.0 (`backend/models/`) and async Alembic migrations (`database/migrations/versions/`).

---

## 1. Migration Groups

| Revision | Tables | Responsibility |
| --- | --- | --- |
| `0001_core_foundation` | `assets`, `dexes`, `pools`, `token_pools`, `ingestion_runs`, `raw_api_responses`, `token_market_snapshots`, `pool_snapshots` | Core token/DEX/pool registry, ingestion provenance, aggregated token market snapshots, and pool-level snapshots |
| `0002_onchain_series_and_news` | `ohlcv_candles`, `pool_trades`, `token_holder_snapshots`, `news_items` | Granular pool OHLCV candles, pool trades, account/owner holder snapshots, and deduplicated crypto news |
| `0003_intelligence_and_reporting` | `intelligence_events`, `ai_reports`, `report_evidence`, `report_approvals`, `report_publications` | Deterministic intelligence events, AI reports, immutable evidence snapshots, approval audit trail, and publishing tracking |
| `0004_append_only_audit_records` | Triggers & role grants on `report_evidence`, `report_approvals` | PostgreSQL-level append-only enforcement (`BEFORE UPDATE OR DELETE` triggers + revoking `UPDATE`/`DELETE` from `smip_app`) |

---

## 2. Financial Precision & Rounding Policy

- **Raw Ingested Values:** Every raw financial or token quantity (`aggregated_price_usd`, `aggregated_volume_24h_usd`, `pool_base_price_usd`, `pool_liquidity_usd`, `pool_volume_24h_usd`, `open/high/low/close`, `from_token_amount`, `amount`, `pct_supply`, `total_supply`, etc.) is stored in **unconstrained PostgreSQL `NUMERIC`**. Raw provider values are parsed directly into Python `Decimal` (`parse_json_decimal`) and persisted with **zero silent rounding or truncation**.
- **Derived Metrics:** Calculated ratios, percentage changes, concentration shares, and USD display summaries use explicit `Decimal.quantize` with `ROUND_HALF_EVEN` (banker's rounding) via [backend/db/precision.py](file:///home/zackmendel/projects/smip_coinverse/backend/db/precision.py):
  - Derived USD summaries: 2 decimal places (`0.01`)
  - Derived prices & dimensionless ratios: 8 decimal places (`0.00000001`)
  - Derived percentage metrics: 6 decimal places (`0.000001`)

---

## 3. Data Provenance & Metric Separation

Measurements from different layers or providers are never silently merged:

- **Aggregated token market metrics** live exclusively in `token_market_snapshots` (`aggregated_price_usd`, `aggregated_market_cap_usd`, `aggregated_fdv_usd`, `aggregated_volume_24h_usd`).
- **Pool-specific metrics** live exclusively in `pool_snapshots`, `ohlcv_candles`, and `pool_trades` (`pool_base_price_usd`, `pool_quote_price_usd`, `pool_liquidity_usd`, `pool_volume_24h_usd`, `pool_volume_1h_usd`).
- Every observation table retains `source`, `observed_at` (or `open_time` / `traded_at` in UTC `TIMESTAMPTZ`), `ingested_at`, and `ingestion_run_id`.
- Every time-series and snapshot table enforces a composite `UNIQUE` idempotency constraint so re-running ingestion jobs updates in place (`ON CONFLICT DO UPDATE`) without creating duplicates.

---

## 4. Token Account vs. Wallet Owner Concentration

On Solana, a single wallet owner can control multiple SPL token accounts, and large token accounts frequently belong to AMM liquidity pools or program vaults.

`token_holder_snapshots` enforces this distinction at the database level:
- `subject_type` must be one of:
  - `'token_account'`: SPL token account (e.g., Solana `getTokenLargestAccounts`); DB `CHECK` requires `token_account_address IS NOT NULL`.
  - `'wallet_owner'`: Verified wallet owner; DB `CHECK` requires `owner_address IS NOT NULL`.
  - `'provider_unclassified'`: Provider-reported holder address (e.g., CoinGecko Onchain `top_holders`) where owner resolution is not guaranteed.
- `is_lp_or_program` and `label` record liquidity pool / program classifications so downstream analytics never misreport LP vaults as retail whale ownership.
- Owner-level concentration metrics must only be computed from rows where `subject_type = 'wallet_owner'` (or after an explicit, documented account-to-owner resolution step).

---

## 5. Polymorphic `report_evidence` Validation Protocol

`report_evidence` preserves both provenance pointers and an immutable `evidence_snapshot` (`JSONB`) copy of the exact data backing a report, ensuring historical auditability even if mutable market rows are later updated or archived.

Validation occurs in two layers:
1. **Database `CHECK` constraints:**
   - `evidence_type` must be in the allow-list (`ingestion_run`, `raw_api_response`, `token_market_snapshot`, `pool_snapshot`, `ohlcv_candle`, `pool_trade`, `token_holder_snapshot`, `news_item`, `intelligence_event`, `external_reference`).
   - Internal evidence types require `record_id IS NOT NULL`.
   - `external_reference` requires `source_url IS NOT NULL`.
2. **Repository validation ([backend/repositories/evidence.py](file:///home/zackmendel/projects/smip_coinverse/backend/repositories/evidence.py)):**
   - `validate_evidence_reference()` maps `evidence_type` to its target SQLAlchemy model and primary key parser (`UUID` vs. `int`), verifies the referenced row exists in PostgreSQL before committing, and rejects dangling or malformed references.
   - `attach_report_evidence()` persists the validated reference alongside the immutable `evidence_snapshot`, `observed_at`, `ingested_at`, `ingestion_run_id`, and `source_url`.

---

## 6. Append-Only Immutability & Corrections

The following tables are strictly **append-only** at the PostgreSQL level (enforced in `0004_append_only_audit_records`):

- **`report_evidence`**: Provenance metadata and `evidence_snapshot` payloads are immutable once written.
- **`report_approvals`**: Historical review and approval decisions form an immutable audit trail.

### Enforcement Mechanism (Defense-in-Depth)
1. **Least-privilege table grants:** `UPDATE` and `DELETE` are revoked from `smip_app` on `report_evidence` and `report_approvals`, while `SELECT` and `INSERT` remain granted so new records can always be appended.
2. **Database triggers:** `BEFORE UPDATE OR DELETE FOR EACH ROW` triggers (`trg_report_evidence_append_only`, `trg_report_approvals_append_only`) invoke `prevent_append_only_mutation()`, raising `restrict_violation` (`ERRCODE 23001`) on any attempted mutation or deletion. The migration role (`smip_migrator`) retains full DDL control for schema management and rollbacks.

### How Corrections Are Represented
- **Approval decisions:** Never rewrite or delete a prior `report_approvals` row. Record a new subsequent `report_approvals` row with the updated `decision`, `reviewer`, `notes`, and `decided_at` timestamp. The latest decision for a report is determined by `ORDER BY decided_at DESC LIMIT 1`.
- **Report evidence:** Never mutate an existing `report_evidence` row. Append additional evidence rows if supplemental context is added during drafting, or generate a new `ai_reports` revision with its own fresh evidence set.

---

## 7. Database Role Separation

- **`smip_migrator`** (`DATABASE_MIGRATION_URL`): Owns schema objects and executes Alembic DDL migrations.
- **`smip_app`** (`DATABASE_URL`): Least-privilege application runtime role granted `SELECT, INSERT, UPDATE, DELETE` on standard operational tables, `SELECT, INSERT` only on append-only audit tables (`report_evidence`, `report_approvals`), and `USAGE, SELECT` on sequences via `ALTER DEFAULT PRIVILEGES`. Denied `CREATE`, `DROP`, and `TRUNCATE`.
