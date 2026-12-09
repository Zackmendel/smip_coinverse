# SMIP — Provider Audit & Ingestion Architecture (Step 2.1 Revised Proposal)

> **Status:** Revised Architecture Proposal (Pre-Implementation Review)
> **Scope:** Provider audit, schema-validated provider-to-database mapping, timestamp & idempotency policy, exact raw-response traceability audit, curated watchlist design, rate-limit controls, deterministic intelligence catalogue, and Step 2 implementation sequence.
> **Constraints:** PostgreSQL 16 only (no Celery, Redis, Kafka, DuckDB, Parquet, or n8n). Manual CLI execution first. No changes to existing providers, models, migrations, or dependencies in this step.

---

## 1. Existing Provider Capability Inventory

Audit of [backend/providers/coingecko.py](file:///home/zackmendel/projects/smip_coinverse/backend/providers/coingecko.py), [backend/providers/onchain.py](file:///home/zackmendel/projects/smip_coinverse/backend/providers/onchain.py), [backend/providers/solana_rpc.py](file:///home/zackmendel/projects/smip_coinverse/backend/providers/solana_rpc.py), [backend/providers/http.py](file:///home/zackmendel/projects/smip_coinverse/backend/providers/http.py), [backend/config.py](file:///home/zackmendel/projects/smip_coinverse/backend/config.py), [docs/endpoints.md](file:///home/zackmendel/projects/smip_coinverse/docs/endpoints.md), and `data/fixtures/*.json`.

### 1.1 Shared Transport & Configuration
- **[backend/config.py](file:///home/zackmendel/projects/smip_coinverse/backend/config.py)**: `DatabaseSettings` + `Settings` (`pydantic-settings`) using `SecretStr` for `coingecko_api_key`, `solana_rpc_url`, `database_url`, and `database_migration_url`, plus `mask_url()` stripping query strings and credentials.
- **[backend/providers/http.py](file:///home/zackmendel/projects/smip_coinverse/backend/providers/http.py)**: Async `request_json()` with `httpx.AsyncClient`, retries on `{429, 500, 502, 503, 504}` (`max_retries=3`), `Retry-After` header support, exponential backoff (`0.5 * 2**attempt`), masked error URLs, and `parse_json_decimal()` (parses JSON floats to `Decimal`).

### 1.2 CoinGecko Pro Provider (`CoinGeckoProvider`)

Auth: `x-cg-pro-api-key` header against `https://pro-api.coingecko.com/api/v3/`.

| Method | Endpoint | Smoke Status | Return Model & Key Fields | Limitations / Notes |
| --- | --- | --- | --- | --- |
| `get_simple_price` | `GET /simple/price` | **Verified (`works`)** | `SimplePriceResponse` (`prices[coin_id]["usd"] -> Decimal`) | Price-only in current method signature; omits `market_cap`, `24hr_vol`, `24hr_change`, and `last_updated_at`. |
| `get_simple_token_price` | `GET /simple/token_price/solana` | **Verified (`works`)** | `SimplePriceResponse` (`prices[mint]["usd"] -> Decimal`) | Price-only in current method signature; no observation timestamp returned. |
| `get_news` | `GET /news` | **Verified (`works`)** | `GenericCoinGeckoResponse` (`title`, `url`, `image`, `author`, `posted_at`, `type`, `source_name`, `related_coin_ids`) | No numeric ID (`url` is natural key). `related_coin_ids` uses CoinGecko IDs, not Solana mints. |
| `get_coin_markets` | `GET /coins/markets` | *Unverified* | `list[CoinMarket]` (`id`, `symbol`, `name`, `current_price`, `market_cap`, `total_volume`; `extra="allow"` preserves `fully_diluted_valuation`, `price_change_percentage_24h`, `last_updated`) | Preferred source for full aggregated token market snapshots (`observed_at` = `last_updated`), requires verified `coingecko_id` on `assets`, and needs smoke verification first. |
| `get_market_chart` | `GET /coins/{id}/market_chart` | *Unverified* | `MarketChartResponse` (`prices`, `market_caps`, `total_volumes` as `[ms_ts, Decimal]`) | Candidate for historical backfill of `token_market_snapshots`. |
| `get_coin_ohlc`, `search_tokens`, `get_trending_search`, `get_top_gainers_losers`, `get_coin_categories` | Various `GET` | *Unverified* | `GenericCoinGeckoResponse` | Not required for core Step 2 ingestion. |
| `get_insights` | `GET /coins/{id}/insights` | **Blocked (`HTTP 401`, code `10009`)** | N/A | Unauthorized on current API plan. **Excluded.** |

### 1.3 On-Chain / GeckoTerminal Provider (`OnchainProvider`)

Auth: `x-cg-pro-api-key` against `https://pro-api.coingecko.com/api/v3/onchain` (or keyless fallback `https://api.geckoterminal.com/api/v2`).

| Method | Endpoint | Smoke Status | Return Model & Key Fields | Limitations / Notes |
| --- | --- | --- | --- | --- |
| `gt_get_networks` | `GET /onchain/networks` | **Verified (`works`)** | `OnchainResponse` | Confirms `solana` network identifier. |
| `gt_get_multi_pools` | `GET /onchain/networks/solana/pools/multi/{addresses}` | **Verified (`works`)** | `OnchainResponse` (pool resources: `attributes` + `relationships.{base_token, quote_token, dex}`) | **Primary batch pool snapshot source.** Fetches multiple pools in 1 request. No server-side `observed_at` field in response. |
| `gt_get_pool_details` | `GET .../pools/{addr}` + `/ohlcv/{tf}` + `/trades` | **Verified (`works`)** | `PoolDetailsBundle` (`pool_info`, `ohlcv`, `trades`) | Issues **3 concurrent HTTP calls** per pool. Must be called with `aggregate=1` to match `ohlcv_candles` schema (see Section 6). |
| `gt_get_token_top_holders` | `GET .../tokens/{addr}/top_holders` | **Verified (`works`)** | `OnchainResponse` (`last_updated_at`, `holders[{rank, address, label, amount, percentage, value}]`) | Does **not** distinguish verified wallet owners from SPL token accounts/vaults. Must store `subject_type='provider_unclassified'`, `token_account_address=None`, `owner_address=None`. |
| `gt_get_token_info` | `GET .../tokens/{addr}` + `/pools` | *Unverified* | `TokenInfoBundle` (`token_info`, `pools`) | Candidate for verifying/discovering pools for watchlist assets. |
| `gt_discover_pools` | `GET .../trending_pools`, `new_pools`, `search/pools` | *Unverified* | `OnchainResponse` | Optional discovery helper; not part of core ingestion. |
| `gt_get_token_top_traders` | `GET .../tokens/{addr}/top_traders` | **Unavailable (`HTTP 404`)** | N/A | Returned `404 Not found`. **Excluded.** |

### 1.4 Solana JSON-RPC Provider (`SolanaRPCProvider`)

Auth: Secret RPC URL (`SOLANA_RPC_URL`), always masked in logs/errors.

| Method | RPC Method | Smoke Status | Key Fields | Limitations / Notes |
| --- | --- | --- | --- | --- |
| `get_health` | `getHealth` | **Verified (`works`)** | `result: "ok"` | Operational RPC liveness probe. |
| `sol_get_token_supply` | `getTokenSupply` | **Verified (`works`)** | `context.slot`, `value.{amount, decimals, uiAmountString}` | Authoritative on-chain `assets.decimals` and `assets.total_supply`. |
| `sol_get_token_largest_accounts` | `getTokenLargestAccounts` | *Unverified* | Top 20 SPL token accounts (`address`, `amount`, `decimals`, `uiAmountString`) | Returns **SPL token accounts**, not wallet owners. Must store `subject_type='token_account'` with `token_account_address = subject_address` and `owner_address = None`. |
| `sol_get_multiple_accounts` | `getMultipleAccounts` (`jsonParsed`) | *Unverified* | `data.parsed.info.owner`, `mint`, `tokenAmount` | Required to resolve SPL token accounts to verified wallet owners (`subject_type='wallet_owner'`). |
| `sol_get_account_info`, `sol_get_token_accounts_by_owner`, `sol_get_signatures_for_address`, `sol_get_transaction` | Various JSON-RPC | *Unverified* | Parsed account/tx payloads | Deep-dive helpers, not bulk polling. |

---

## 2. Schema-Validated Provider-to-Database Mapping

Every mapping below has been verified against `backend/models/`, migrations `0001`–`0004`, and `backend/repositories/`.

| Target Table | Provider & Method | Target Columns Populated | Exact DB Unique / Idempotency Constraint | Repository Helper | Limitations & Schema Notes |
| --- | --- | --- | --- | --- | --- |
| `ingestion_runs` | Orchestrator lifecycle | `job_name`, `source`, `status`, `started_at`, `finished_at`, `records_written`, `error_message` | `pk_ingestion_runs` (`id`) | `start_ingestion_run`, `finish_ingestion_run` | `status CHECK IN ('running','success','partial','failed')`. |
| `raw_api_responses` | All providers (via runner) | `ingestion_run_id`, `source`, `endpoint`, `request_params`, `payload`, `http_status`, `fetched_at` | `pk_raw_api_responses` (`id`, append-only) | `record_raw_api_response` | **Traceability gap identified:** normalized tables lack a `raw_api_response_id` FK (see Section 5.2). |
| `assets` | Watchlist seed + `sol_get_token_supply` + `get_coin_markets` | `mint_address`, `coingecko_id`, `symbol`, `name`, `decimals`, `total_supply`, `is_active` | `uq_assets_mint_address` (`mint_address`) | `upsert_asset` | Also has `uq_assets_coingecko_id` (`coingecko_id`); seed must never assign duplicate `coingecko_id` across two mints. |
| `dexes` | `gt_get_multi_pools` / `gt_get_pool_details` | `slug`, `name` | `uq_dexes_slug` (`slug`) | `upsert_dex` | `slug` comes from `relationships.dex.data.id`; display `name` uses static map with title-case fallback. |
| `pools` | `gt_get_multi_pools` / `gt_get_pool_details` | `pool_address`, `dex_id`, `network`, `name`, `pool_fee_pct`, `pool_created_at` | `uq_pools_pool_address` (`pool_address`) | `upsert_pool` | `pool_fee_percentage` is frequently `null` — store `NULL`, never `0`. |
| `token_pools` | `gt_get_multi_pools` / `gt_get_pool_details` | `asset_id`, `pool_id`, `token_position` (`0`=base, `1`=quote) | `pk_token_pools` (`asset_id, pool_id`) | `link_token_pool` | `CHECK (token_position IN (0, 1))`. Strip `solana_` prefix from `relationships.*.data.id`. |
| `token_market_snapshots` | `get_coin_markets` (primary), `get_simple_token_price` (fallback) | `asset_id`, `ingestion_run_id`, `aggregated_price_usd`, `aggregated_market_cap_usd`, `aggregated_fdv_usd`, `aggregated_volume_24h_usd`, `price_change_24h_pct`, `source`, `observed_at` | `token_market_snapshots_idempotency` (`asset_id, source, observed_at`) | `upsert_token_market_snapshot` | `get_simple_token_price` populates `aggregated_price_usd` only; other fields remain `NULL`. |
| `pool_snapshots` | `gt_get_multi_pools` (batch), `gt_get_pool_details` | `pool_id`, `ingestion_run_id`, `pool_base_price_usd`, `pool_quote_price_usd`, `pool_liquidity_usd`, `pool_volume_24h_usd`, `pool_volume_1h_usd`, `pool_fdv_usd`, `pool_market_cap_usd`, `buys_24h`, `sells_24h`, `unique_traders_24h`, `price_change_24h_pct`, `locked_liquidity_pct`, `source`, `observed_at` | `pool_snapshots_idempotency` (`pool_id, source, observed_at`) | `upsert_pool_snapshot` | Provider omits server `observed_at` — assigned per UTC bucketing policy (Section 3). `m5/m15/m30/h6` sub-windows remain preserved in `raw_api_responses.payload`. |
| `ohlcv_candles` | `gt_get_pool_details` (`ohlcv`) | `pool_id`, `ingestion_run_id`, `timeframe`, `open_time`, `open`, `high`, `low`, `close`, `pool_volume_usd`, `source` | `ohlcv_candles_idempotency` (`pool_id, timeframe, source, open_time`) | `upsert_ohlcv_candles` | `CHECK (timeframe IN ('minute','hour','day'))`. **Must enforce `aggregate=1`** because table has no `aggregate` column (see Section 6). |
| `pool_trades` | `gt_get_pool_details` (`trades`) | `pool_id`, `ingestion_run_id`, `external_trade_id`, `tx_hash`, `block_number`, `tx_from_address`, `kind`, `from_token_address`, `to_token_address`, `from_token_amount`, `to_token_amount`, `price_from_usd`, `price_to_usd`, `pool_volume_usd`, `is_anomalous`, `traded_at`, `source` | `pool_trades_idempotency` (`pool_id, source, external_trade_id`) | `upsert_pool_trades` | `CHECK (kind IN ('buy','sell'))`; `tx_hash VARCHAR(128)` fits 87–88 char Solana signatures. Recent trades window only. |
| `token_holder_snapshots` | `gt_get_token_top_holders` (`provider_unclassified`) and `sol_get_token_largest_accounts` (`token_account`) + `sol_get_multiple_accounts` (`wallet_owner`) | `asset_id`, `ingestion_run_id`, `subject_type`, `subject_address`, `token_account_address`, `owner_address`, `rank`, `label`, `is_lp_or_program`, `amount`, `pct_supply`, `value_usd`, `total_supply_snapshot`, `slot`, `source`, `observed_at` | `token_holder_snapshots_idempotency` (`asset_id, source, subject_type, subject_address, observed_at`) | `upsert_token_holder_snapshots` | Enforces 3 DB `CHECK` constraints: `wallet_owner => owner_address IS NOT NULL`, `token_account => token_account_address IS NOT NULL`. |
| `news_items` | `get_news` | `ingestion_run_id`, `url`, `title`, `source_name`, `author`, `image_url`, `item_type`, `related_coin_ids`, `published_at`, `source` | `uq_news_items_url` (`url`) | `upsert_news_items` | `related_coin_ids` are CoinGecko IDs (JSONB list). |

---

## 3. Snapshot Timestamp & Idempotency Policy

### 3.1 Three Distinct Timestamps
SMIP never conflates these three UTC timestamps:

1. **Provider Observation Time (`observed_at` / `open_time` / `traded_at` / `published_at`):** When the market fact was observed or occurred according to the upstream provider.
2. **Fetch Time (`raw_api_responses.fetched_at`):** Exact UTC wall-clock timestamp when SMIP received the provider HTTP response.
3. **Database Ingestion Time (`ingested_at`):** UTC `NOW()` when PostgreSQL inserts or updates the normalized row.

### 3.2 Observation Timestamp Assignment Rules

| Data Type / Endpoint | Provider Supplies Observation Time? | Assigned `observed_at` (or Event Time) | Bucketing Applied? |
| --- | --- | --- | --- |
| `get_coin_markets` -> `token_market_snapshots` | **Yes** (`last_updated` ISO-8601) | Exact parsed UTC `last_updated` | **No** (provider timestamp is authoritative) |
| `gt_get_token_top_holders` -> `token_holder_snapshots` | **Yes** (`attributes.last_updated_at`) | Exact parsed UTC `last_updated_at` | **No** |
| `gt_get_pool_details` (`ohlcv`) -> `ohlcv_candles` | **Yes** (candle Unix timestamp) | Exact UTC `open_time` | **No** (already candle-aligned) |
| `gt_get_pool_details` (`trades`) -> `pool_trades` | **Yes** (`block_timestamp`) | Exact UTC `traded_at` | **No** |
| `get_news` -> `news_items` | **Yes** (`posted_at`) | Exact UTC `published_at` | **No** |
| `gt_get_multi_pools` / `pool_info` -> `pool_snapshots` | **No** | `floor_utc_minute(fetch_started_at)` | **Yes — 1-minute UTC floor** (`second=0, microsecond=0`) |
| `get_simple_token_price` -> `token_market_snapshots` | **No** | `floor_utc_minute(fetch_started_at)` | **Yes — 1-minute UTC floor** (`second=0, microsecond=0`) |
| `sol_get_token_largest_accounts` -> `token_holder_snapshots` | **No** (returns `context.slot` only) | `floor_utc_minute(fetch_started_at)` (+ exact `slot` stored) | **Yes — 1-minute UTC floor** (`second=0, microsecond=0`) |

### 3.3 Why 1-Minute UTC Floor & Repeated-Run Safety
- **Why not raw microsecond `fetched_at`?** Retrying a failed/partial batch or accidentally triggering a manual run twice within the same minute would create near-duplicate rows 10 seconds apart.
- **Why not a coarse 15-minute or 60-minute bucket?** Two genuinely distinct manual or periodic observations taken 5 minutes apart during a volatile Solana move would collide on the same bucket and silently overwrite the earlier observation.
- **Resulting behavior with existing UNIQUE constraints:**
  - Repeated runs within the same UTC minute (e.g., retry or double-trigger) produce the identical `(entity_id, source, observed_at)` key and safely update in place via `ON CONFLICT DO UPDATE` (`token_market_snapshots_idempotency`, `pool_snapshots_idempotency`, `token_holder_snapshots_idempotency`).
  - Observations taken in different UTC minutes preserve distinct historical rows.
  - Endpoints with native provider timestamps (`last_updated`, `last_updated_at`, `open_time`, `block_timestamp`) never overwrite distinct observations because a new upstream observation carries a new provider timestamp.

---

## 4. Proposed Ingestion Architecture & Rate-Limit Controls

### 4.1 Four-Layer Pipeline (PostgreSQL-Only, Zero Brokers)

```text
Manual CLI Trigger (backend/scripts/ingest.py)  [Future: lightweight scheduler / cron]
        │
        ▼
1. Orchestration Layer (backend/ingestion/runner.py, context.py, rate_limit.py)
   - Creates IngestionRun ('running'), finalizes to 'success' | 'partial' | 'failed'
   - Applies per-provider rate-limit pacing (Semaphore + min interval)
   - Isolates per-entity failures so partial progress is committed safely
        │
        ├──▶ 2. Provider Layer (existing backend/providers/* — UNMODIFIED)
        │       - Async HTTP, retries on 429/5xx, Retry-After, Decimal JSON parsing
        │
        ├──▶ 3. Normalisation Layer (backend/ingestion/normalizers/* — pure functions)
        │       - Validates UTC timestamps, unconstrained Decimal values, NULL semantics
        │       - Converts parsed payloads to precision-preserving JSONB (Decimal -> str)
        │
        └──▶ 4. Persistence Layer (existing backend/repositories/* — UNMODIFIED)
                - Writes RawApiResponse + idempotent ON CONFLICT DO UPDATE via smip_app
```

### 4.2 Provider Rate-Limit Controls & Provisional Cadence
- **Manual execution first:** Step 2 implements CLI-driven manual jobs (`uv run python -m backend.scripts.ingest --job <name>` / `--all`). Permanent scheduling is intentionally deferred until actual credit burn, latency, and provider rate limits are measured across the curated watchlist.
- **Configurable per-provider pacing (`backend/ingestion/rate_limit.py` + `backend/config.py`):** Each provider gets an independent `ProviderRateConfig` loaded from environment variables with conservative defaults:
  - `coingecko`: `max_concurrency=2`, `min_interval_seconds=0.5`
  - `onchain`: `max_concurrency=2`, `min_interval_seconds=0.5` (note: `gt_get_pool_details` issues 3 calls internally, so pool-deep jobs pace per bundle!)
  - `solana_rpc`: `max_concurrency=2`, `min_interval_seconds=0.25`
- **Provisional Job Catalogue** *(all cadences below are provisional targets, not committed schedules)*:

| Job Name | Source | Provider Method(s) | Target Tables | Provisional Cadence (Deferred) |
| --- | --- | --- | --- | --- |
| `seed_registry` | `seed` | Declarative watchlist config (`database/seeds/watchlist.json`) | `assets`, `dexes`, `pools`, `token_pools` | On-demand |
| `token_supply` | `solana_rpc` | `sol_get_token_supply` | `assets`, `raw_api_responses` | Provisional: every 6h |
| `token_market_snapshots` | `coingecko` | `get_coin_markets` (fallback: `get_simple_token_price`) | `token_market_snapshots`, `raw_api_responses` | Provisional: every 5–15m (subject to credit budget) |
| `pool_snapshots` | `onchain` | `gt_get_multi_pools` (1 batched call per 30 pools) | `dexes`, `pools`, `token_pools`, `pool_snapshots`, `raw_api_responses` | Provisional: every 5–15m |
| `pool_ohlcv_and_trades` | `onchain` | `gt_get_pool_details(..., aggregate=1)` | `pool_snapshots`, `ohlcv_candles`, `pool_trades`, `raw_api_responses` | Provisional: every 15–30m (3 credits/pool) |
| `token_holders` | `onchain` | `gt_get_token_top_holders` | `token_holder_snapshots` (`provider_unclassified`), `raw_api_responses` | Provisional: every 60m |
| `token_largest_accounts` | `solana_rpc` | `sol_get_token_largest_accounts` (+ optional `sol_get_multiple_accounts`) | `token_holder_snapshots` (`token_account` / `wallet_owner`), `raw_api_responses` | Provisional: every 60m |
| `market_news` | `coingecko` | `get_news` | `news_items`, `raw_api_responses` | Provisional: every 15–30m |

---

## 5. Data Quality, Raw Representation & Exact Traceability

### 5.1 Raw Response Representation (`raw_api_responses.payload`)
- Existing `backend/providers/http.py` parses JSON numbers into Python `Decimal`. Storing `payload` in PostgreSQL `JSONB` requires serializing `Decimal` values to JSON strings (`Decimal -> str`, never `float`).
- **Explicit limitation:** This stores a **precision-preserving parsed JSONB representation**, not a byte-for-byte copy of the original HTTP response body (key order, whitespace, and numeric literals vs. quoted decimal strings may differ).
- **MVP Decision:** Keep the existing `JSONB` column on `raw_api_responses` for the MVP — it is directly queryable in PostgreSQL, preserves exact numeric digits, and avoids storing duplicate text blobs unless cryptographic verification of raw HTTP bytes is needed later.

### 5.2 Exact Raw-Response Traceability Audit (Schema Gap Identified)
- **Audit finding:** Inspecting `backend/models/snapshots.py`, `backend/models/onchain.py`, and migrations `0001`–`0002` confirms that `token_market_snapshots`, `pool_snapshots`, `ohlcv_candles`, `pool_trades`, `token_holder_snapshots`, and `news_items` currently carry `ingestion_run_id` and `source`, **but do NOT have a `raw_api_response_id` foreign key**.
- **Why `ingestion_run_id` + `source` is insufficient:** A single `ingestion_run` routinely issues multiple provider HTTP requests (e.g., 6 per-asset `top_holders` calls, or 3 calls per pool × N pools in `gt_get_pool_details`). Without a direct FK, an individual normalized row cannot be traced deterministically to the exact `raw_api_responses.id` that produced it.
- **Recommended minimal schema change (NOT implemented yet — proposed as `0005_raw_response_traceability`):**
  - Add nullable `raw_api_response_id BIGINT REFERENCES raw_api_responses(id) ON DELETE SET NULL` to `token_market_snapshots`, `pool_snapshots`, `ohlcv_candles`, `pool_trades`, `token_holder_snapshots`, and `news_items` (plus update the corresponding repository `upsert_*` functions to persist `raw_api_response_id`).
  - Keeping it nullable + `ON DELETE SET NULL` preserves backward compatibility with existing tests and allows future retention pruning of `raw_api_responses` without breaking historical time-series rows.

### 5.3 Data Quality Guarantees
- **Unconstrained `Decimal` precision:** Zero silent rounding during ingestion; derived metrics use `ROUND_HALF_EVEN` helpers in [backend/db/precision.py](file:///home/zackmendel/projects/smip_coinverse/backend/db/precision.py).
- **UTC-only timestamps:** Normalizers reject naive `datetime` objects (`tzinfo is None`).
- **Explicit `NULL` semantics:** Missing provider fields remain `NULL`, never `0`.
- **Aggregated vs. pool separation:** CoinGecko aggregated snapshots write exclusively to `token_market_snapshots`; on-chain pool data writes exclusively to `pool_snapshots`, `ohlcv_candles`, and `pool_trades`.
- **Stale data detection:** Computed from `MAX(observed_at)` per `(asset_id|pool_id, source)` and `MAX(finished_at)` per `job_name` where `status IN ('success', 'partial')`.

---

## 6. Schema Audit Findings & Validation Against Existing Models

Direct cross-check of proposed ingestion against `backend/models/` and migrations `0001`–`0004`:

| Table | Verified Constraints & Columns | Mismatches / Operational Constraints Found |
| --- | --- | --- |
| `token_holder_snapshots` | `UNIQUE (asset_id, source, subject_type, subject_address, observed_at)`; `CHECK` enforces `wallet_owner => owner_address IS NOT NULL` and `token_account => token_account_address IS NOT NULL`. | **Aligned.** Normalizers must enforce: for `token_account`, `subject_address == token_account_address` and `owner_address=None`; for `wallet_owner`, `subject_address == owner_address`; for `provider_unclassified`, `token_account_address=None` and `owner_address=None`. |
| `pool_snapshots` | `UNIQUE (pool_id, source, observed_at)`; stores `pool_base_price_usd`, `pool_quote_price_usd`, `pool_liquidity_usd`, `pool_volume_24h_usd`, `pool_volume_1h_usd`, `buys_24h`, `sells_24h`, `unique_traders_24h`, etc. | **Aligned.** Because `gt_get_multi_pools` omits `observed_at`, 1-minute UTC floor bucketing (Section 3.2) is required to make retries idempotent without overwriting distinct runs. |
| `ohlcv_candles` | `UNIQUE (pool_id, timeframe, source, open_time)`; `CHECK (timeframe IN ('minute', 'hour', 'day'))`. | **Constraint caught:** No `aggregate` column exists in `ohlcv_candles`, whereas `gt_get_pool_details` accepts `aggregate` (e.g., `1`, `5`, `15`). Ingestion **must hard-enforce `aggregate=1`** (canonical 1m/1h/1d candles) so non-1 aggregates cannot collide on `(pool_id, timeframe, source, open_time)`. |
| `pool_trades` | `UNIQUE (pool_id, source, external_trade_id)`; `CHECK (kind IN ('buy', 'sell'))`; `tx_hash VARCHAR(128)`. | **Aligned.** Matches `onchain_pool_details_and_trades.json` (`trade.id`, 88-char `tx_hash`, `kind`). |
| `raw_api_responses` | `FK ingestion_run_id -> ingestion_runs.id`. | **Gap caught:** No FK from normalized tables to `raw_api_responses.id`. Recommended minimal migration `0005_raw_response_traceability` (Section 5.2). |

---

## 7. Curated Initial Watchlist & Configurable Seed Design

Initial tracked assets: **SOL, USDC, JUP, RAY, BONK, WIF**. No pool addresses or unverified identifiers are invented below.

### 7.1 Verification Status of Initial Assets & Pools

| Symbol | Mint Address | CoinGecko ID | Verified Pool Address(es) | Verification Status |
| --- | --- | --- | --- | --- |
| **SOL** (WSOL) | `So11111111111111111111111111111111111111112` *(verified)* | `solana` *(verified)* | `58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2` (Raydium `SOL / USDC`, *verified*) | **Verified in repo fixtures** (`smoke_endpoints.py`, `coingecko_simple_price.json`, `onchain_multi_pools.json`, `onchain_top_holders.json`). Note: `getTokenSupply` on WSOL mint reflects wrapped SOL only. |
| **USDC** | `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v` *(verified, decimals=6)* | `usd-coin` *(unverified in fixtures — confirm via `get_coin_markets`)* | `58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2` (Raydium `SOL / USDC`, *verified*) | **Mint, decimals & SOL/USDC pool verified** (`solana_get_token_supply.json`, `coingecko_simple_token_price_solana.json`). |
| **JUP** | *Unverified — verify before seeding* | *Unverified — verify via `get_coin_markets`* | *Unverified — discover via `gt_get_token_info`* | **Pending verification** (do not invent addresses). |
| **RAY** | *Unverified — verify before seeding* | *Unverified — verify via `get_coin_markets`* | *Unverified — discover via `gt_get_token_info`* | **Pending verification** (do not invent addresses). |
| **BONK** | *Unverified — verify before seeding* | *Unverified — verify via `get_coin_markets`* | *Unverified — discover via `gt_get_token_info`* | **Pending verification** (do not invent addresses). |
| **WIF** | *Unverified — verify before seeding* | *Unverified — verify via `get_coin_markets`* | *Unverified — discover via `gt_get_token_info`* | **Pending verification** (do not invent addresses). |

### 7.2 Declarative, Extensible Seed Configuration
- Store the watchlist in a declarative JSON file (e.g., `database/seeds/watchlist.json`) containing two top-level arrays (`assets` and `pools`), each with explicit fields (`mint_address`, `coingecko_id`, `symbol`, `name`, `is_active`, and `pool_address`, `dex_slug`, `network`, `base_mint`, `quote_mint`).
- `seed_registry` reads `watchlist.json` and calls `upsert_asset`, `upsert_dex`, `upsert_pool`, and `link_token_pool`. Extending the watchlist later only edits `watchlist.json` — zero ingestion code changes.
- Before adding `JUP`, `RAY`, `BONK`, and `WIF` entries to `watchlist.json`, run a one-time verification script against `gt_get_token_info` + `sol_get_token_supply` + `get_coin_markets` so every mint, CoinGecko ID, and pool address is provider-verified.

---

## 8. Deterministic Intelligence Metric & Event Catalogue (Preparation for Step 2.4)

Deterministic Python/SQL rules over PostgreSQL using [backend/db/precision.py](file:///home/zackmendel/projects/smip_coinverse/backend/db/precision.py) (`ROUND_HALF_EVEN`). No predictive price models; no Gemini in metric calculation. Every event uses a deterministic `dedupe_key` (`"{event_type}:{entity_id}:{time_bucket}"`) and enforces a minimum history guard (`min_observations`) to prevent cold-start false positives.

| Metric / Event | Rule / Calculation | Underlying Tables | Current Provider Readiness |
| --- | --- | --- | --- |
| **Aggregated Price Change & Volatility** | 1h/24h/7d % return; rolling log-return std dev | `token_market_snapshots`, `ohlcv_candles` | Ready once history accumulates |
| **Pool-vs-Aggregated Price Dislocation (`price_dislocation`)** | `abs(pool_base_price_usd - aggregated_price_usd) / aggregated_price_usd` > threshold on liquid pools (matched within freshness window, never merged) | `pool_snapshots`, `token_market_snapshots` | Ready (`onchain` + `coingecko`) |
| **Trading Volume Spike (`volume_spike`)** | `pool_volume_1h_usd` or candle volume vs. rolling baseline median | `pool_snapshots`, `ohlcv_candles` | Ready (`onchain`) |
| **Liquidity Shift (`liquidity_shift`)** | % change in `pool_liquidity_usd` over 1h/24h | `pool_snapshots` | Ready (`onchain`) |
| **Order-Flow Imbalance (`orderflow_imbalance`)** | Buy/sell count & USD volume skew | `pool_snapshots`, `pool_trades` | Ready (`onchain`) |
| **Pool Concentration** | Top-pool share of an asset's tracked DEX liquidity/volume across `token_pools` | `token_pools`, `pool_snapshots` | Ready (`onchain`) |
| **Anomalous Trade (`anomalous_trade`)** | `is_anomalous = true` or trade size > X% of `pool_liquidity_usd` | `pool_trades`, `pool_snapshots` | Ready (`onchain`) |
| **Account-Level Concentration (`top_account_concentration`)** | Top-N `pct_supply` excluding `is_lp_or_program = true`, explicitly labeled as account/unclassified (never wallet-owner) | `token_holder_snapshots` (`token_account` / `provider_unclassified`) | Ready (`onchain` + `solana_rpc`) |
| **Verified Owner Concentration (`top_owner_concentration`)** | Top-N concentration **strictly** over `subject_type = 'wallet_owner'` | `token_holder_snapshots` (`wallet_owner` only) | Blocked until `getTokenLargestAccounts` + `getMultipleAccounts` pipeline is verified |

---

## 9. Recommended Implementation Sequence (Step 2)

1. **Optional Pre-Step (`0005_raw_response_traceability`):** If approved, add nullable `raw_api_response_id` FK to the 6 observation tables and update the 6 repository upsert helpers so every normalized row links directly to its exact `raw_api_responses.id`.
2. **Step 2.2 — Ingestion Core, Pure Normalizers & Watchlist Seed:**
   - Implement `backend/ingestion/` (`context.py`, `rate_limit.py`, `runner.py`, `Decimal`-safe JSONB serializer).
   - Add `database/seeds/watchlist.json` (starting with verified SOL/USDC + Raydium SOL/USDC, plus a verification step to confirm JUP/RAY/BONK/WIF mints, CoinGecko IDs, and top pools).
   - Implement pure normalizers + offline unit tests against `data/fixtures/*.json`.
3. **Step 2.3 — Manual CLI Ingestion Jobs & Smoke Verification:**
   - Smoke-verify `get_coin_markets`, `gt_get_token_info`, `sol_get_token_largest_accounts`, and `sol_get_multiple_accounts`.
   - Implement manual CLI jobs (`backend/scripts/ingest.py --job ...`) and verify live idempotent ingestion + rate-limit behavior against local PostgreSQL (`smip_app`).
4. **Step 2.4 — Deterministic Intelligence Engine:**
   - Implement deterministic metric/event detectors writing deduped `intelligence_events`, with unit + PostgreSQL integration tests.
