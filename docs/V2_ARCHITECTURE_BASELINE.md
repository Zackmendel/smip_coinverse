# SMIP V2.0 — Product and Architecture Baseline

> **Phase:** V2.0 — Product and Architecture Baseline  
> **Status:** Complete — Ready for V2.0 Verification Checkpoint Review  
> **Product Source of Truth:** [docs/v2_prd.md](file:///home/zackmendel/projects/smip_coinverse/docs/v2_prd.md)  
> **Git Branch:** `smip_v2` (branched from completed V1 baseline commit `86c9fd8` — *"V1 is complete"*)  
> **Scope of V2.0:** Establish the complete V2 implementation contract before modifying application code, database migrations, or dependencies.

---

## 1. Baseline Governance & V1 Preservation Contract

1. **Product Source of Truth:** [docs/v2_prd.md](file:///home/zackmendel/projects/smip_coinverse/docs/v2_prd.md) is accepted as the authoritative V2 product specification.
2. **Completed V1 Baseline:** Commit `86c9fd8` (`main` → `smip_v2`) represents the completed V1 platform. V2 evolves this baseline incrementally; **no ground-up rewrites** of working V1 components are proposed.
3. **Technology Stack Continuity (No New Infrastructure):**
   - **Backend:** Python 3.14 (`uv`), FastAPI, SQLAlchemy 2.0 (async), Alembic.
   - **Database:** PostgreSQL 16 (`smip_migrator` for DDL, least-privilege `smip_app` for runtime DML).
   - **Providers:** CoinGecko Pro (`CoinGeckoProvider`), CoinGecko Onchain / GeckoTerminal (`OnchainProvider`), Solana JSON-RPC (`SolanaRPCProvider`).
   - **AI Reporting:** Google Gemini (`GeminiReportClient`, configurable `GEMINI_MODEL`, no silent model fallback).
   - **Frontend:** Next.js 16, React, TypeScript, Tailwind CSS, TradingView Lightweight Charts.
   - **Scheduling:** Python pipeline orchestrator (`backend/pipeline/`) + `systemd` oneshot timer (`deploy/systemd/smip-pipeline.timer`).
   - **Explicitly Excluded Infrastructure:** No Redis, Celery, Kafka, DuckDB, or separate analytical databases.
4. **Non-Negotiable Data & Editorial Invariants Retained from V1:**
   - Unconstrained PostgreSQL `NUMERIC` for raw ingested financial values; `Decimal` with `ROUND_HALF_EVEN` ([backend/db/precision.py](file:///home/zackmendel/projects/smip_coinverse/backend/db/precision.py)) for derived metrics.
   - UTC-only `TIMESTAMPTZ` everywhere.
   - Immutable `raw_api_responses` + `raw_api_response_id` traceability on observation tables.
   - Append-only PostgreSQL triggers + revoked `UPDATE`/`DELETE` grants on `report_evidence` and `report_approvals`.
   - Deterministic intelligence and numeric/temporal report validation prior to publication.
   - `.env` and existing secrets/configuration preserved untouched.

### 1.1 Numeric Precision and Presentation Policy

SMIP strictly separates **analytical/storage precision** from **human-facing display presentation**:

- **A. Storage and Analytical Calculations**
  - Financial values remain exact Python `Decimal` values throughout ingestion, intelligence detection, scoring, and validation (no binary `float` intermediates or `math.log10` conversions).
  - PostgreSQL financial columns use unconstrained `NUMERIC` and must never be prematurely rounded or truncated.
  - All analytical calculations operate on exact underlying values—never on abbreviated display strings.
- **B. Human-Facing Presentation**
  - Large USD and quantity metrics use readable magnitude abbreviations: `K`, `M`, `B`, and `T` (e.g., `$1.25K`, `$2.45M`, `$123.46B`).
  - Precision adapts to metric type and magnitude: token prices retain enough decimal places to remain meaningful (especially sub-cent tokens), percentages generally display two decimal places, and significance scores display two decimal places.
- **C. Evidence and Traceability**
  - Published reports and UI views use formatted values as their primary presentation.
  - Exact underlying `Decimal` values remain preserved and accessible in structured report evidence (`report_evidence.evidence_snapshot`) and detail/inspection views.
  - Display rounding must never overwrite stored observations or analytical evidence.
- **D. Shared Implementation Boundary**
  - Presentation formatting must be implemented through shared backend/frontend formatting utilities rather than ad-hoc formatting logic inside individual detectors, report generators, or UI components.
  - Analytical precision and display formatting remain separate concerns.

---

## 2. Existing V1 Architecture & Schema Inventory

### 2.1 Database Schema (19 Tables, Migrations `0001`–`0008`)

| Migration | Objects | V1 Responsibility | V2 Disposition |
|---|---|---|---|
| `0001_core_foundation` | `assets`, `dexes`, `pools`, `token_pools`, `ingestion_runs`, `raw_api_responses`, `token_market_snapshots`, `pool_snapshots` | Core token/DEX/pool registry, ingestion provenance, aggregated token snapshots, pool snapshots | **Extend** `assets` & `pools` in V2.1 for discovery provenance, eligibility status, exclusion reasons, and last-observed tracking; **Reuse** snapshot and provenance tables intact |
| `0002_onchain_series_and_news` | `ohlcv_candles`, `pool_trades`, `token_holder_snapshots`, `news_items` | Hourly/daily pool OHLCV, recent pool trades, account/owner/unclassified holders, deduplicated news | **Reuse** intact; optionally extend `news_items` indexing in V2.4 if archive filtering requires it |
| `0003_intelligence_and_reporting` | `intelligence_events`, `ai_reports`, `report_evidence`, `report_approvals`, `report_publications` | Deterministic events (`dedupe_key`), AI reports, polymorphic immutable evidence, approval audit trail, delivery tracking | **Extend** `intelligence_events` in V2.2 (significance/grouping/rule version); **Extend** `ai_reports` & add report-relation join table in V2.3 for report taxonomy, visibility, public publication lifecycle, slug, and reporting windows |
| `0004_append_only_audit_records` | Triggers & role revocations on `report_evidence`, `report_approvals` | PostgreSQL-level append-only enforcement for `smip_app` | **Reuse** unchanged |
| `0005_raw_response_traceability` | `raw_api_response_id` FK on all 6 observation tables | Direct row-to-HTTP-response provenance | **Reuse** unchanged |
| `0006_publication_destinations` | `destination` + partial unique index on `report_publications` | Destination-scoped Telegram publishing (`channel`, `private_chat`) | **Reuse** unchanged (isolated to subscriber/controlled workflow) |
| `0007_pipeline_automation` | `pipeline_runs` | Multi-stage pipeline execution log | **Extend** metadata in V2.1–V2.3 to log discovery coverage and hierarchical reporting summaries |
| `0008_automated_report_triggers` | `report_trigger_claims` + `ai_reports.trigger_key` | PostgreSQL-backed idempotency claim ledger & retry backoff | **Extend** `trigger_type` and `scope_type` CHECK constraints in V2.3 for V2 report taxonomy |

### 2.2 Backend Services, Pipeline & API Inventory

- **Providers (`backend/providers/`):**
  - `CoinGeckoProvider`: `get_coin_markets`, `get_simple_price`, `get_simple_token_price`, `get_market_chart`, `get_news`, `get_top_gainers_losers`, `get_trending_search` (`get_insights` blocked on plan).
  - `OnchainProvider`: `gt_get_multi_pools`, `gt_get_pool_details`, `gt_get_token_top_holders`, `gt_get_token_info`, `gt_discover_pools` (`trending_pools`, `new_pools`, `search`, `pools`). Note: `gt_discover_pools` already exists in V1 but is unpaginated and not wired into an ingestion job yet.
  - `SolanaRPCProvider`: `get_health`, `sol_get_token_supply`, `sol_get_token_largest_accounts`, `sol_get_multiple_accounts`.
- **Ingestion (`backend/ingestion/`):**
  - 7 registered jobs (`seed`, `market`, `pools`, `pool_details`, `news`, `supply`, `holders`) currently scoped strictly to `database/seeds/watchlist.json` (2 assets: SOL, USDC; 1 pool: Raydium SOL/USDC).
  - Operational monitoring in `backend/ingestion/monitoring.py` (`collect_operational_status`, `DEFAULT_FRESHNESS_SLA_MINUTES`).
- **Intelligence (`backend/intelligence/`):**
  - 7 active pure detectors (`aggregated_price_movement`, `price_dislocation`, `pool_volume_spike`, `liquidity_shift`, `orderflow_imbalance`, `anomalous_trade`, `holder_concentration`) + 1 explicitly deferred (`pool_concentration`).
- **Reporting & Publishing (`backend/reporting/`, `backend/publishing/`):**
  - `select_evidence_package()` supports `scope IN ('market', 'asset', 'pool')`.
  - `GeminiReportClient` + strict deterministic validator `validate_report_against_evidence()` (exact Decimal half-ULP tolerance, `EVIDENCE_FIELD_UNITS`, `as_of` window check, stale-evidence guardrails).
  - `generate_and_persist_report()` currently hardcodes `status="draft"`.
  - `publish_report_to_telegram()` requires `status IN ('approved', 'published')`.
- **Pipeline (`backend/pipeline/`):**
  - `run_pipeline_once()` protected by PostgreSQL session advisory lock (`PIPELINE_ADVISORY_LOCK_KEY`), stale-run reaper, `evaluate_due_jobs()`, freshness gate, detection, and `run_automated_report_stage()`.
  - Triggered every 15 minutes by `deploy/systemd/smip-pipeline.timer`.
- **REST API (`backend/api/routes/` — 16 V1 Endpoints):**
  - `GET /health`
  - `GET /api/v1/market/overview`
  - `GET /api/v1/assets`, `GET /api/v1/assets/{mint}`, `GET /api/v1/assets/{mint}/market`, `GET /api/v1/assets/{mint}/pools`
  - `GET /api/v1/pools`, `GET /api/v1/pools/{address}`, `GET /api/v1/pools/{address}/ohlcv`, `GET /api/v1/pools/{address}/trades`
  - `GET /api/v1/intelligence/events`, `GET /api/v1/intelligence/events/{event_id}`
  - `GET /api/v1/news`
  - `GET /api/v1/reports`, `GET /api/v1/reports/{report_id}`, `GET /api/v1/reports/publishing/telegram/status`
  - `POST /api/v1/reports/{report_id}/{submit-for-review,approve,request-changes,reject,publish/telegram}`
- **Frontend (`frontend/src/app/` — 7 V1 Routes):**
  - `/` (currently `MarketOverview` dashboard)
  - `/markets`, `/markets/[mint]`, `/markets/pools/[address]`
  - `/intelligence`, `/intelligence/[eventId]`
  - `/reports`, `/reports/[id]`
  - `/review`

---

## 3. V2 Requirements-to-Architecture Mapping Matrix

Every major requirement in [docs/v2_prd.md](file:///home/zackmendel/projects/smip_coinverse/docs/v2_prd.md) maps to an existing V1 capability, a targeted extension, a new V2 module, or an explicitly deferred phase:

| PRD Section | V2 Requirement | Disposition | Target Phase | V1 Reuse / Concrete Change |
|---|---|---|---|---|
| §5.1 | Research-first editorial homepage (Daily Brief lead, Latest Research feed, Market Movers, Volume, Liquidity, Emerging, News, Sentiment, On-chain, Compact Snapshot) | **New + Extend** | V2.4 | Move V1 `MarketOverview` off `/`; build dedicated backend editorial homepage/section endpoints so frontend never assembles raw provider data; reuse warm editorial styling & `api.ts` |
| §5.2 | Public navigation (`Home/Research`, `Markets`, `Intelligence`, `Token Research`, `Reports/Archive`, `My Intelligence` placeholder) | **Extend** | V2.4 | Update `frontend/src/lib/navigation.ts`; preserve `/markets`, `/markets/[mint]`, `/markets/pools/[address]`, `/intelligence`, `/reports` |
| §6.1 | Primary Ecosystem Reports (`daily_brief`, `market_update_6h`, `weekly_review`) | **Extend** | V2.3 | Extend `evidence_selector.py`, `schemas.py`, `gemini_client.py`, `service.py`, `pipeline/reporting.py`; Daily Brief & Weekly Review consume persisted secondary reports + events |
| §6.2–6.3 | Secondary Intelligence Reports (`volume_anomalies`, `liquidity_watch`, `market_movers`, `emerging_tokens`, `price_movement`, `onchain_activity`, `token_research`) | **New + Extend** | V2.3 | New report templates & context builders reusing `validate_report_against_evidence()` and `report_trigger_claims` |
| §6.4–6.5 | Structured report validation & automatic public publication (no human approval gate; withhold on failed validation) | **Extend** | V2.3 | Separate public publication lifecycle (`publication_status`, `validation_status`, `visibility`, `slug`, `published_at`) from V1 human review `status` |
| §6.6 | Report persistence, permanent URLs (`/reports/{slug}`), revision history, archive filtering (type, date, asset) | **Extend** | V2.3 / V2.4 | Extend `ai_reports` + `GET /api/v1/reports` & `GET /api/v1/reports/{slug_or_id}`; keep UUID lookup backward-compatible |
| §7.1–7.4 | Ecosystem-wide eligible pool discovery, provenance, eligibility rules, bounded refresh, coverage transparency | **New + Extend** | V2.1 | Add `pool_discovery` job & eligibility service using `OnchainProvider.gt_discover_pools` + paginated `gt_get_multi_pools`; extend `pools` & `assets` metadata; expose coverage metrics in `monitoring.py` & API |
| §7.5, §8.1–8.3 | Expanded intelligence detection across eligible pools (volume, liquidity, price, emerging, cross-pool, token-level aggregation, significance & deduplication) | **Extend** | V2.2 | Extend `backend/intelligence/` detectors (`engine.py`, `thresholds.py`); activate deferred `pool_concentration`/cross-pool comparison; add emerging-pool detector, significance score, rule version, and event grouping |
| §9.1–9.2 | Transparent, deterministic composite Market Sentiment indicator & history | **New** | V2.5 | New deterministic sentiment engine + `market_sentiment_snapshots` table; integrate into Daily Brief and homepage |
| §10.1–10.3 | Expanded DEX & Network On-chain Activity intelligence with strict DEX-vs-network & account-vs-owner separation | **New + Extend** | V2.5 | Aggregate DEX activity from `pool_snapshots`/`pool_trades`; assess Solana RPC/provider capability before exposing network metrics; reuse `token_holder_snapshots.subject_type` guards |
| §11 | External News integration with publisher attribution & distinction from SMIP research | **Reuse** | V2.4 | Reuse `news_items`, `run_news_job`, and `GET /api/v1/news`; surface cleanly in homepage Editorial News section and report context |
| §12.1–12.4 | Subscriber Intelligence Workspace (multi-user authorization, watchlists, custom alerts, private reports, Subscriber Review Desk, user-controlled Telegram) | **Split (V2.4 + V2.6)** | V2.4 / V2.6 | Single-administrator Solana wallet authentication protecting `/review`, internal reports, approvals, and Telegram publishing implemented in **V2.4** (`0013_admin_wallet_auth`); multi-user subscriber ownership, watchlists, alerts, and private workspace remain deferred to **V2.6** |
| §13.1–13.3 | Report metadata, relationships (events, evidence, assets, pools, news, related reports), data integrity | **Extend** | V2.3 | Additive columns on `ai_reports` + `report_relations` join table (`0012_hierarchical_reporting`); preserve `report_evidence` append-only immutability |
| §14–15 | Operational reliability, freshness visibility, cost control, security, backup/restore | **Reuse + Extend** | V2.1–V2.7 | Reuse `pipeline_runs`, `report_trigger_claims`, `monitoring.py`, `systemd`, `Decimal` precision; rate limiting & expired auth-row pruning scheduled for V2.7 |
| §19 | Trading execution, wallet connections for trading, public registration, email/password accounts, private-key custody, price prediction, cross-chain, wash-trading attribution, social sentiment, RWA, billing, X/LinkedIn, auto-Telegram for public reports, 100% chain indexing | **Deferred (Out of Scope)** | Post-V2 | Explicitly excluded from V2 implementation *(signature-only Solana wallet login is implemented in V2.4 for administrator access without transactions or key custody)* |

---

## 4. Report Taxonomy, Hierarchy & Reporting Windows Contract

### 4.1 Report Hierarchy (Four-Stage Synthesis Flow)

1. **Observations:** Ingestion jobs persist raw + normalized data (`token_market_snapshots`, `pool_snapshots`, `ohlcv_candles`, `pool_trades`, `token_holder_snapshots`, `news_items`).
2. **Deterministic Intelligence:** `backend/intelligence/` detects, scores, deduplicates, and persists `intelligence_events`.
3. **Secondary Intelligence Reports:** Focused reports explain specific validated developments or periodic domain slices using structured evidence packages.
4. **Primary Ecosystem Reports:** Synthesise accumulated validated observations, `intelligence_events`, and **already-persisted secondary reports** from their reporting window—avoiding duplicate anomaly discovery and controlling Gemini token cost.

### 4.2 Canonical Report Taxonomy & Reporting Windows

| `report_type` | Tier | `scope_type` | Initial Schedule / Trigger | Reporting Window (`[coverage_start_at, coverage_end_at]`) | Deterministic `trigger_key` Pattern |
|---|---|---|---|---|---|
| `daily_brief` | Primary | `ecosystem` | Daily at `00:00 UTC` (configurable cut-off hour) | Preceding 24h UTC `[T-24h, T]` | `pub:daily_brief:{YYYY-MM-DD}` |
| `market_update_6h` | Primary | `ecosystem` | Every 6h (`00:00`, `06:00`, `12:00`, `18:00 UTC`) | Preceding 6h UTC `[T-6h, T]` | `pub:market_update_6h:{YYYY-MM-DD}T{HH}` |
| `weekly_review` | Primary | `ecosystem` | Weekly, Monday `08:00 UTC` | Preceding 7d UTC `[T-7d, T]` | `pub:weekly_review:{YYYY}-W{WW}` |
| `volume_anomalies` | Secondary | `ecosystem` | Every 4h (`00`, `04`, `08`, `12`, `16`, `20 UTC`) | Preceding 4h UTC `[T-4h, T]` | `pub:volume_anomalies:{YYYY-MM-DD}T{HH}` |
| `liquidity_watch` | Secondary | `ecosystem` | Every 6h (`00`, `06`, `12`, `18 UTC`) | Preceding 6h UTC `[T-6h, T]` | `pub:liquidity_watch:{YYYY-MM-DD}T{HH}` |
| `market_movers` | Secondary | `ecosystem` | Every 6h (`00`, `06`, `12`, `18 UTC`) | Preceding 6h UTC `[T-6h, T]` | `pub:market_movers:{YYYY-MM-DD}T{HH}` |
| `emerging_tokens` | Secondary | `ecosystem` | Daily at `00:00 UTC` | Preceding 24h UTC `[T-24h, T]` | `pub:emerging_tokens:{YYYY-MM-DD}` |
| `price_movement` | Secondary | `asset` or `pool` | Event-triggered (qualifying high-significance price event) | Event observation window | `pub:price_movement:event:{event_id}` |
| `onchain_activity` | Secondary | `ecosystem` or `pool` | Event-triggered or periodic (activated in V2.5) | Event or 6h/24h window | `pub:onchain_activity:{slot_or_event_id}` |
| `token_research` | Secondary | `asset` | On-demand or event-triggered | Preceding 24h–7d window | `pub:token_research:{mint}:{YYYY-MM-DD}` or `event:{event_id}` |
| `legacy_v1` | Legacy | `market` / `asset` / `pool` | Existing V1 reports (backfilled default) | N/A (`coverage_*` nullable) | Existing V1 `scheduled:*` / `event:*` |

### 4.3 Permanent URL (`slug`) Convention

- Every public report receives a deterministic, immutable URL-safe `slug` upon creation:
  - Periodic reports: `{report_type}-{YYYY-MM-DD}` (or `{report_type}-{YYYY-MM-DD}-{HH}00utc` for intraday reports, `{report_type}-{YYYY}-w{WW}` for weekly).
  - Event/asset reports: `{report_type}-{symbol_or_short_addr}-{YYYY-MM-DD}-{short_uuid}`.
  - Revisions (if regenerated): append `-v{version}` so prior published URLs never break.
- Public report reader supports `/reports/{slug}` while maintaining backward compatibility for `/reports/{uuid}`.

### 4.4 Validation & Withholding Contract

- Existing `validate_report_against_evidence()` rules (numeric half-ULP tolerances, `EVIDENCE_FIELD_UNITS`, evidence ID integrity, `as_of` temporal window consistency, stale-data guardrails) remain mandatory.
- **Allowed `validation_status` values:** `pending`, `passed`, `failed`, `legacy_unverified`.
- **On V2 validation pass:** `validation_status = 'passed'`, `publication_status = 'published'`, `published_at = NOW()` (UTC).
- **On V2 validation failure or insufficient/stale evidence:**
  - Pre-Gemini insufficient/stale evidence → skip generation (0 Gemini cost), record skip reason in `pipeline_runs`.
  - Post-Gemini validation failure → either reject before insert OR persist auditably with `validation_status = 'failed'` and `publication_status = 'withheld'` (never exposed on public homepage, feed, or archive).
- **Database-level publication guard:** PostgreSQL enforces via `CHECK` constraint that `publication_status = 'published'` is only permitted when `visibility = 'public' AND validation_status = 'passed' AND slug IS NOT NULL AND published_at IS NOT NULL`.
- **Isolation:** Failure of any single report type never blocks independent reports in the same cycle.

### 4.5 Report Relationship Integrity (`report_relations`)

To support report-to-report synthesis and structured cross-linking without unrestricted polymorphic IDs, Migration `0012` (`0012_hierarchical_reporting`) introduces a single `report_relations` association table using **typed nullable foreign keys** with database-enforced referential integrity:

- **Columns:**
  - `id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY`
  - `report_id UUID NOT NULL REFERENCES ai_reports(id) ON DELETE CASCADE`
  - `relation_type TEXT NOT NULL CHECK (relation_type IN ('synthesises_report', 'references_event', 'covers_asset', 'covers_pool', 'references_news'))`
  - `related_report_id UUID NULL REFERENCES ai_reports(id) ON DELETE CASCADE`
  - `intelligence_event_id UUID NULL REFERENCES intelligence_events(id) ON DELETE CASCADE`
  - `asset_id UUID NULL REFERENCES assets(id) ON DELETE CASCADE`
  - `pool_id UUID NULL REFERENCES pools(id) ON DELETE CASCADE`
  - `news_item_id BIGINT NULL REFERENCES news_items(id) ON DELETE CASCADE`
  - `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`
- **Database Integrity Constraints:**
  1. **Exact-one-target `CHECK`:** Exactly one of the five typed FK columns must be `NOT NULL`:
     `((related_report_id IS NOT NULL)::int + (intelligence_event_id IS NOT NULL)::int + (asset_id IS NOT NULL)::int + (pool_id IS NOT NULL)::int + (news_item_id IS NOT NULL)::int) = 1`.
  2. **Type-to-target alignment `CHECK`:** Each `relation_type` must populate its corresponding FK column (`synthesises_report` → `related_report_id`, `references_event` → `intelligence_event_id`, `covers_asset` → `asset_id`, `covers_pool` → `pool_id`, `references_news` → `news_item_id`).
  3. **No self-reference `CHECK`:** `related_report_id IS NULL OR related_report_id <> report_id`.
  4. **Duplicate prevention:** Partial unique indexes per target column (e.g., `UNIQUE (report_id, relation_type, related_report_id) WHERE related_report_id IS NOT NULL`, and equivalents for event, asset, pool, and news targets).
- **Rationale:** A single typed-FK table is simpler to query and migrate than five separate join tables while giving PostgreSQL full native FK validation and `ON DELETE CASCADE` integrity—preventing dangling references.

---

## 5. Separation of Public Editorial vs. Subscriber Distribution Workflows

V1 used a single `ai_reports.status` state machine (`draft → in_review → approved → published`) coupled to human approval and Telegram delivery. V2 explicitly decouples these two workflows so automated public publishing never collides with human-controlled external distribution:

| Dimension | Workflow A: Public Editorial (V2.3+) | Workflow B: Subscriber / Controlled Distribution (V1 Preserved → V2.6) |
|---|---|---|
| `visibility` | `'public'` | `'private'` (V2.6 subscriber reports) or `'internal'` (V1 operator review drafts) |
| Trigger | Automated schedule or qualifying intelligence event | User request, manual CLI draft, or user-selected social prep |
| Human approval required? | **No** — automated deterministic validation is the publication gate | **Yes** — explicit `report_approvals` decision required |
| Publication state column | `publication_status IN ('unpublished', 'published', 'withheld')` + `published_at` | `ai_reports.status IN ('draft', 'in_review', 'approved', 'rejected', 'published')` |
| External delivery (`Telegram`) | **Strictly Prohibited** — public editorial code has zero references to `publish_report_to_telegram()` | Explicit user action via `POST /api/v1/reports/{id}/publish/telegram`, tracked in `report_publications` |
| Public website visibility | Homepage, Latest Research feed, Archive, `/reports/{slug}` (strictly `visibility='public' AND publication_status='published' AND validation_status='passed'`) | Never shown on public homepage/archive; restricted to the authenticated Solana wallet administrator in V2.4 (and extended to per-user scoping in V2.6) |

**Backward Compatibility & Legacy Backfill Guarantee:**
- Existing V1 `ai_reports` rows are backfilled in Migration `0012` (`0012_hierarchical_reporting`) with `report_type = 'legacy_v1'`, `visibility = 'internal'`, `publication_status = 'unpublished'`, and `validation_status = 'legacy_unverified'` (never `'passed'`, because historical rows cannot be assumed to satisfy V2 validation checks without re-verification).
- Existing V1 `/review` and Telegram publishing workflows continue operating on `ai_reports.status`, `report_approvals`, and `report_publications` with 100% compatibility.
- Because `visibility = 'internal'`, `publication_status = 'unpublished'`, and `validation_status = 'legacy_unverified'`, historical V1 reports **cannot** become publicly visible via migration defaults; public website publication strictly requires an actual V2 validation pass (`validation_status = 'passed'`).

---

## 6. Pool Discovery, Eligibility & Monitoring Coverage Contract (V2.1)

### 6.1 Provider Capability & Source Inventory

| Source | Endpoint / Method | Role in V2.1 Discovery & Monitoring | Rate-Limit / Coverage Constraint |
|---|---|---|---|
| CoinGecko Onchain / GeckoTerminal | `gt_discover_pools` (`trending_pools`, `new_pools`, `pools` with pagination) | Primary Solana DEX pool discovery across supported DEXes (Raydium, Orca, Meteora, PumpSwap, etc.). **Coverage limitation:** V2.1 Checkpoint 1 defaults to bounded `trending_pools` and `new_pools` sweeps (capped by `max_pages` and `max_results`), which provide bounded discovery coverage of currently trending and newly created pools and do **not** prove exhaustive Solana DEX pool coverage. | Paginated responses (up to 20 pools/page, standard ceiling `<= 10` pages); subject to Onchain API credits and `onchain` pacer |
| CoinGecko Onchain / GeckoTerminal | `gt_get_multi_pools` (batched up to 30 pools/request) | Periodic snapshot refresh for actively monitored eligible pools | 1 HTTP call per 30 pools; omits server `observed_at` (uses 1m UTC floor) |
| CoinGecko Onchain / GeckoTerminal | `gt_get_pool_details` (3 calls/pool: info, OHLCV, trades) | Deep monitoring for top-tier / flagged / event-active pools only | 3 calls/pool; must be strictly bounded to a configurable top-N / priority subset |
| CoinGecko Pro | `get_coin_markets` / `get_simple_token_price` | Aggregated token snapshots for discovered assets with CoinGecko IDs or Solana mints | Batched by ID/mint; many newly discovered DEX tokens lack `coingecko_id` (must tolerate `NULL` cleanly) |
| Solana JSON-RPC | `sol_get_token_supply` | Authoritative SPL `decimals` and `total_supply` for newly discovered active assets | Bounded per cycle; WSOL remains explicitly flagged as wrapped supply only |

### 6.2 Pool Lifecycle States, Probation & Eligibility Rules

Every row in `pools` tracks explicit discovery, probation, and monitoring state rather than equating "discovered" with "monitored":

- **`discovery_source` & `discovered_at`:** Provenance of how the pool entered the registry (`watchlist_seed`, `geckoterminal_trending`, `geckoterminal_new`, `geckoterminal_top_pools`).
- **`monitoring_status`:**
  - `discovered`: Registered from a discovery feed, pending initial screening.
  - `probation`: Newly discovered pool undergoing bounded short-term observation (Tier 3) to accumulate sufficient history before full eligibility evaluation.
  - `eligible`: Passes all configurable eligibility rules and is eligible for Tier 1/2 monitoring.
  - `monitored`: Actively refreshed within Tier 1 or Tier 2 bounded monitoring budgets.
  - `inactive`: Previously eligible/monitored pool confirmed to have sustained genuine low/zero activity beyond an explicit grace period (eligible for reactivation if activity returns).
  - `excluded`: Permanently or structurally excluded by eligibility rules (`exclusion_reason` populated).

#### Bounded Probation Rules (`discovered → probation → eligible | excluded`)

A newly discovered pool should not be excluded prematurely solely because it lacks history, nor should probation allow unlimited monitoring of low-quality pools:

1. **Entry into `probation`:** A `discovered` pool enters `probation` (`probation_started_at`, `probation_expires_at` set; `monitoring_tier = 3`) only if it passes structural & anti-spam pre-checks:
   - Valid Base58 Solana pool address and base/quote token mints (deduplicated via `uq_pools_pool_address` and `uq_assets_mint_address`).
   - Supported DEX slug and not on the known-invalid/unsupported denylist.
   - Meets a minimal configurable probation entry floor (e.g., non-null price and minimum initial liquidity/volume sanity threshold) and does not already qualify directly for immediate `eligible` promotion (watchlist-seeded or established high-liquidity pools may promote directly once verified).
2. **Minimum observation requirements:** Configurable `probation_min_observations` (e.g., `>= 4` successful snapshots spanning at least a configurable minimum observation span, e.g., `>= 2 hours`) before promotion eligibility is evaluated.
3. **Maximum probation duration:** Hard configurable TTL (`probation_max_hours`, e.g., `48`–`72` hours). A pool cannot remain in `probation` past `probation_expires_at`.
4. **Promotion to `eligible`:** Once `probation_observation_count >= probation_min_observations` AND the pool meets full eligibility criteria (configurable minimum liquidity USD, minimum 24h volume or swap count, required fields present), it transitions `probation → eligible` (and is assigned Tier 1 or Tier 2 during tier ranking).
5. **Exclusion conditions:** A pool transitions to `excluded` with an explicit `exclusion_reason` if:
   - It fails hard structural/denylist checks immediately at discovery (`invalid_metadata`, `unsupported_dex`, `denylisted`).
   - It reaches `probation_expires_at` without satisfying promotion criteria (`probation_expired_below_threshold`).
   - Confirmed sustained observations show invalid/zero-liquidity junk pool behaviour (`below_min_liquidity`, `insufficient_activity`).
6. **Probation resource limits:** Probation monitoring is strictly capped by configurable `max_probation_pools` (total concurrent probation slots) and Tier 3 per-cycle batch budget. If probation slots are full, expired pools are evicted first and remaining new candidates are queued/skipped with explicit `probation_capacity_full` operational telemetry—never expanding provider call volume unboundedly.

### 6.3 Monitoring Failures vs. Genuine Pool Inactivity

The monitoring engine must never conflate upstream transport/provider problems with genuine on-chain pool inactivity:

| Condition | Detection Signal | State Mutation Policy | Recovery / Reactivation |
|---|---|---|---|
| **Temporary provider failure** | HTTP 5xx, connection/read timeout, provider outage | Increment `consecutive_failures`, update `last_failure_at` & `last_failure_reason`. **Never** transition `monitoring_status` to `inactive` or `excluded`. | Next successful snapshot resets `consecutive_failures = 0`, clears `last_failure_reason`, and updates `last_observed_at`. |
| **Rate limit / transient ingestion failure** | HTTP 429, pacer backoff, partial batch abort | Handled by `backend/providers/http.py` retry/backoff & `rate_limit.py` pacer; logged on `ingestion_runs`. Does **not** penalise individual pool eligibility or increment pool inactivity. | Retried automatically on next scheduled tick. |
| **Stale observations** | `NOW() - last_observed_at > freshness_sla` | Flagged as stale in operational coverage (`stale_monitored_pools_count`) and surfaced in UI/report disclosures; `monitoring_status` remains unchanged. | Clears automatically once a fresh snapshot is persisted. |
| **Genuine pool inactivity** | **Successful** provider snapshots show liquidity or activity below configurable retention floor continuously across `inactivity_grace_hours` (tracked via `low_activity_since`) | Transition `monitored`/`eligible` → `inactive` only after `low_activity_since` exceeds `inactivity_grace_hours` with fresh successful observations. | If a later discovery sweep (`trending_pools`, `new_pools`, `top_pools`) or watchlist update observes activity above reactivation thresholds, transition `inactive → probation` (or `eligible` if watchlist-pinned) and reset `low_activity_since = NULL`, `consecutive_failures = 0`. |
| **Permanent eligibility exclusion** | Structural invalidity, unsupported/denylisted DEX, or failed probation TTL | Transition to `excluded` with explicit `exclusion_reason`. | Not auto-reactivated; requires an eligibility rule update or explicit operator/watchlist override. |

### 6.4 Monitoring Tiers, Capacity Allocation & Fairness

Monitored pools are organised into three bounded, configurable tiers so provider credits are predictable and smaller emerging pools are never permanently starved:

| Tier | Population | Snapshot Refresh Target | Deep OHLCV / Trades (`gt_get_pool_details`) |
|---|---|---|---|
| **Tier 1** | Watchlist-pinned core pools + top-ranked high-liquidity / high-activity eligible pools | Highest cadence (default every `15m`, paired with `market` job for `<600s` dislocation skew) | Bounded top-K / event-flagged subset (default every `60m`) |
| **Tier 2** | Remaining `eligible` / `monitored` pools | Medium cadence (default every `15m`–`30m` via batched `gt_get_multi_pools`) | Event-triggered or rotating priority subset only |
| **Tier 3** | Newly discovered pools in `probation` | Lower cadence (default every `30m`–`60m` via batched `gt_get_multi_pools`) | None during probation (conserves 3-call/pool budget) |

- **Operational rationale for bounded capacity:** `gt_get_multi_pools` fetches up to **30 pools per single HTTP request**, whereas `gt_get_pool_details` consumes **3 HTTP requests per pool**. Total monitored pool capacity is therefore derived from configurable per-cycle HTTP request budgets (`max_multi_pool_batches_per_cycle`, `max_pool_details_per_cycle`) rather than an arbitrary hardcoded pool count, keeping API credit burn bounded under CoinGecko Onchain / GeckoTerminal rate limits.
- **Explicit tier budget reservations:** Each cycle reserves configurable batch/slot shares across Tier 1, Tier 2, and Tier 3 (e.g., dedicated Tier 1 reservation, dedicated Tier 2 reservation, and a bounded Tier 3 probation reservation) so high-liquidity Tier 1 pools cannot consume 100% of monitoring capacity.
- **Periodic re-ranking with hysteresis:** A periodic ranking step (configurable, e.g., every `1`–`6` hours) re-scores eligible pools using recent liquidity and volume to promote/demote between Tier 1 and Tier 2, applying a hysteresis buffer so borderline pools do not thrash between tiers.
- **Fairness rotation (anti-starvation):** Whenever the number of pools in Tier 2 or Tier 3 exceeds that tier's per-cycle batch budget, selection uses **staleness-first round-robin ordering** (`ORDER BY last_observed_at ASC NULLS FIRST, discovered_at ASC`). Every eligible and probation pool is thus guaranteed periodic observation slots and cannot be permanently starved by larger pools.
- **Full configurability:** Tier thresholds, batch limits, refresh intervals, probation TTLs, and inactivity grace periods are all configurable in `backend/config.py` / environment variables.

### 6.5 Coverage Transparency Contract

Operational monitoring (`backend/ingestion/monitoring.py`), CLI (`backend/scripts/monitor.py`), read-only API (`GET /api/v1/market/coverage`), and generated reports must expose:
- `discovered_pools_count`, `probation_pools_count`, `eligible_pools_count`, `monitored_pools_count` (broken down by Tier 1 / Tier 2 / Tier 3), `inactive_pools_count`, and `excluded_pools_count` (broken down by `exclusion_reason`).
- `monitored_assets_count`, `multi_pool_assets_count`.
- `last_discovery_at`, `last_pool_snapshot_at`, `stale_monitored_pools_count`, `pools_with_consecutive_failures_count`, `provider_failure_count_24h`.
- Explicit coverage disclaimer whenever monitored pools represent a bounded eligible subset rather than the full Solana DEX universe.

---

## 7. Planned Database, Pipeline, API & Frontend Changes

All changes below are **identified in advance** and strictly additive; none are applied during V2.0.

### 7.1 Database Migration Chain (Implemented `0009`–`0013` & Planned `0014`–`0015`)

| Revision / File | Phase | Additive Schema Changes |
|---|---|---|
| `0009_pool_discovery_and_coverage` | V2.1 (Checkpoint 1) | Add discovery, probation, tiering, failure, and inactivity columns to `pools` (`discovery_source`, `discovered_at`, `monitoring_status` CHECK IN `('discovered','probation','eligible','monitored','inactive','excluded')`, `monitoring_tier` SMALLINT CHECK IN `(1,2,3)`, `exclusion_reason`, `probation_started_at`, `probation_expires_at`, `probation_observation_count`, `low_activity_since`, `last_observed_at`, `last_attempted_at`, `next_retry_after`, `consecutive_failures`, `last_failure_at`, `last_failure_reason`) and `assets` (`discovery_source`, `discovered_at`, `is_watchlist`); add indexes on `(monitoring_status, monitoring_tier, last_observed_at)`, `(monitoring_status, next_retry_after, last_attempted_at)`, and `probation_expires_at`. *(Completed)* |
| `0010_pool_deep_detail_cursor` | V2.1 (Checkpoint 2) | Add `last_deep_detail_attempted_at` (`TIMESTAMPTZ NULL`) and partial index `ix_pools_deep_detail_cursor` on `(monitoring_tier, last_deep_detail_attempted_at) WHERE monitoring_status IN ('eligible', 'monitored')` to guarantee independent fair deep-detail rotation across Tier 1 and Tier 2 pools. *(Completed)* |
| `0011_expanded_intelligence_events` (`0011_expanded_intelligence`) | V2.2 | Add `significance_score` (`NUMERIC`, nullable for legacy rows, `0..100`), `significance_tier` (`TEXT`, nullable for legacy rows, canonical values `CHECK IN ('detected_condition', 'meaningful_event', 'report_worthy')`), `rule_version` (`TEXT NOT NULL DEFAULT 'v1'`), `observation_window_start` / `observation_window_end` (`TIMESTAMPTZ`), `event_group_key` (`TEXT`), and `confidence_meta` (`JSONB NOT NULL DEFAULT '{}'`) to `intelligence_events`; add indexes on `(event_group_key, detected_at DESC)` and `(significance_tier, detected_at DESC)`. *(Completed)* |
| `0012_hierarchical_reporting` | V2.3 | Extend `ai_reports` with `report_type`, `visibility` (`'public'`, `'internal'`, `'private'`), `publication_status` (`'unpublished'`, `'published'`, `'withheld'`), `validation_status` (`'pending'`, `'passed'`, `'failed'`, `'legacy_unverified'`), `slug` (unique partial index where not null), `version`, `coverage_start_at`, `coverage_end_at`, `published_at`, `validation_errors_json`; backfill existing V1 rows to `report_type='legacy_v1'`, `visibility='internal'`, `publication_status='unpublished'`, `validation_status='legacy_unverified'`; add DB `CHECK` ensuring `publication_status='published'` requires `visibility='public' AND validation_status='passed' AND slug IS NOT NULL AND published_at IS NOT NULL`; widen `scope_type` CHECK to include `'ecosystem'`; allow `'ai_report'` in `report_evidence.evidence_type`; widen `report_trigger_claims.trigger_type` and `scope_type` CHECKs; add `report_relations` table with typed nullable FKs (`related_report_id`, `intelligence_event_id`, `asset_id`, `pool_id`, `news_item_id`), exact-one-target `CHECK`, type-to-target alignment `CHECK`, no-self-reference `CHECK`, and per-target partial unique indexes (Section 4.5). *(Completed)* |
| `0013_admin_wallet_auth` | V2.4 | Add PostgreSQL-backed `admin_auth_challenges` (single-use short-lived SIWS nonces/messages with `consumed_at` for atomic replay prevention) and `admin_auth_sessions` (revocable expiring sessions storing HMAC-SHA256 `token_hash` and per-session `csrf_token`), with least-privilege `smip_app` DML grants. *(Completed)* |
| `0014_sentiment_and_onchain_metrics` (`0014_sentiment_and_onchain`) | V2.5 | Add `market_sentiment_snapshots` (composite score, 5-band classification, observation window, contributing indicators JSONB, `pillar_completeness`, `coverage_metadata`, `confidence`, `limitations`, methodology version, `status` guard) and `onchain_activity_snapshots` (`activity_scope IN ('dex_aggregate', 'network')`, `source_provider`, `is_exhaustive`, `metrics_json`, `coverage_metadata`, `limitations`, `is_stale`); widen `report_evidence.evidence_type` to add `'market_sentiment_snapshot'` and `'onchain_activity_snapshot'` without touching append-only triggers; grant `smip_app` DML + sequence usage. See Section 11. *(Completed)* |
| `0015_subscriber_workspace` | V2.6 (C1) | Add `users` (admin-managed wallet allowlist, sole authoritative `role`), revoke legacy pre-0015 `admin_auth_sessions` and bind active sessions to `user_id` (`CHECK (revoked_at IS NOT NULL OR user_id IS NOT NULL)`), extend `ai_reports` (`owner_user_id` with `ON DELETE RESTRICT`, `UNIQUE (id, owner_user_id)`, private-owner CHECK), and add `user_watchlists`, `user_alert_rules`, composite-FK append-only `user_alert_deliveries` & `user_alert_acknowledgements` (reusing `prevent_append_only_mutation()`), and `user_research_requests` (`client_idempotency_key`, atomic claim/lease/retry, UTC daily quota, composite report-owner FK); preserve `smip_app` least-privilege grants and all existing append-only triggers. See Section 12. *(Completed)* |

*(Every migration preserves `smip_app` least-privilege grants and leaves append-only triggers on `report_evidence` and `report_approvals` untouched.)*

### 7.2 Planned Pipeline & Scheduler Changes

- **V2.1:** Add `pool_discovery` job to `JOB_REGISTRY` and `DEFAULT_PIPELINE_SCHEDULE` (e.g., every 60 minutes); refactor `run_pools_job` and `run_market_job` to pull actively monitored pools/assets from PostgreSQL (seeded watchlist + eligible discovered universe) in bounded batches rather than reading only `watchlist.json`.
- **V2.2:** Run expanded detectors over all `monitoring_status='monitored'` pools and active assets; add emerging-pool and cross-pool/token-aggregate detectors; persist significance scores and group keys.
- **V2.3:** Extend `backend/pipeline/reporting.py` to schedule Secondary Intelligence Reports (4h/6h/daily/event) and Primary Ecosystem Reports (6h/daily/weekly) via `report_trigger_claims`, auto-publishing validated `public` reports while enforcing daily/per-cycle Gemini budgets.
- **systemd (`deploy/systemd/smip-pipeline.timer`):** Existing 15-minute oneshot cadence already aligns cleanly with 15m/60m/4h/6h/24h/weekly schedule evaluation; no new scheduler daemon required.

### 7.3 Planned API & Frontend Changes

- **V2.1:** Add `GET /api/v1/market/coverage` (read-only pool/asset coverage, tier counts, probation/inactive/excluded breakdowns, and freshness transparency).
- **V2.3:** Extend `GET /api/v1/reports` (filter by `report_type`, `visibility`, `publication_status`, `mint`, `start`, `end`) and `GET /api/v1/reports/{slug_or_id}`; add `GET /api/v1/editorial/homepage` (assembled server-side from persisted published reports and validated observations).
- **V2.4 Editorial Homepage API Readiness Contract:**
  - Because composite **Market Sentiment** and network-level **On-chain Activity** are delivered in **V2.5**, the V2.4 homepage API (`GET /api/v1/editorial/homepage` and independently queryable section endpoints) must **not** assume those datasets exist.
  - Every homepage section returns a standardized readiness envelope:
    - `section_status`: `'available' | 'empty' | 'stale' | 'unavailable' | 'not_implemented'`
    - `data`: typed payload when `'available'` or `'stale'`; `null` or `[]` when `'empty'`, `'unavailable'`, or `'not_implemented'`
    - `as_of`: UTC timestamp of the newest underlying observation (`null` if none)
    - `freshness_sla_minutes`: applicable SLA in minutes (`null` if not applicable)
    - `status_reason` / `coverage_note`: concise factual disclosure explaining empty, stale, unavailable, or not-yet-implemented state (e.g., *"Deterministic market sentiment methodology scheduled for V2.5"*, *"DEX-only activity shown; Solana network-level metrics scheduled for V2.5"*).
  - **V2.4 behaviour prior to V2.5:**
    - `sentiment` section returns `section_status = 'not_implemented'` (switching to `'available'` once V2.5 populates `market_sentiment_snapshots`).
    - `onchain_activity` section returns `section_status = 'not_implemented'` for network-level indicators, or strictly labelled DEX-only metrics if backed by fresh `pool_snapshots`/`pool_trades` (never presented as total Solana network activity).
  - **Strict non-fabrication rule:** Neither the API nor the Next.js UI may ever fabricate placeholder prices, synthetic sentiment labels, mock anomalies, or dummy counts for `'not_implemented'`, `'empty'`, `'stale'`, or `'unavailable'` sections.
- **V2.4 Frontend & Auth Changes (Completed):**
  - Replace `/` with the newspaper-style **Research Publication Homepage** consuming `GET /api/v1/editorial/homepage` (and independently queryable `GET /api/v1/editorial/sections/{section_name}`), rendering explicit editorial states for `available`, `empty`, `stale`, `unavailable`, and `not_implemented` sections.
  - **Recency-Based Lead Edition Hierarchy (`lead_edition` section):** `GET /api/v1/editorial/homepage` and `GET /api/v1/editorial/sections/lead_edition` select the newest validated, publicly published primary edition (`daily_brief` or `market_update_6h`) by actual `published_at` timestamp as `lead_edition`, surface the other primary type as `previous_edition` when present (never fabricated when absent), and fall back transparently (`selection_mode = "secondary_fallback"`) to the latest validated published secondary report if neither primary edition exists (`lead_daily_brief` is retained for backward compatibility). Both `lead_edition` and `previous_edition` are excluded from `latest_research` to avoid duplication.
  - Restore the original V1 `MarketOverview` dashboard under `/markets` alongside the token/pool explorer, preserving `/markets/[mint]`, `/markets/pools/[address]`, `/intelligence`, `/reports`, and `/review`.
  - Upgrade `/reports` into the filterable **Reports Archive** (server-enforced public-only for public visitors; complete archive toggle gated to authenticated administrator) and `/reports/[id]` into the permanent **Report Reader** (supporting both permanent slugs and UUIDs) with linked secondary reports, evidence drawer, and freshness/coverage disclosures.
  - Implement single-administrator Solana wallet authentication endpoints (`POST /api/v1/auth/challenge`, `POST /api/v1/auth/verify`, `GET /api/v1/auth/session`, `POST /api/v1/auth/logout`) and Phantom wallet login/logout controls in the UI, protecting internal reports, Review Desk, approvals, and Telegram publishing.

---

## 8. Dependency-Ordered Implementation Backlog

| Phase | Name | Depends On | Key Deliverables | Verification Checkpoint |
|---|---|---|---|---|
| **V2.0** | Product & Architecture Baseline | V1 (`86c9fd8`) | PRD accepted; V1→V2 mapping; report taxonomy & windows; public vs. subscriber separation; pool discovery contract; backlog | Every V2 req mapped; no unnecessary V1 rewrite; DB & pipeline changes identified **(This Document)** |
| **V2.1** | Ecosystem-Wide Pool Discovery & Coverage | V2.0 | Migrations `0009` & `0010` (probation, tiering, failure vs. inactivity fields, deep-detail cursor); `OnchainProvider` pagination; `pool_discovery` job; bounded probation & eligibility service; tiered fairness-rotated `pools`/`market` jobs; coverage monitoring & API *(Completed)* | Discovers & registers pools beyond watchlist; prevents duplicates; enforces bounded probation, tier fairness & failure-vs-inactivity separation; exposes coverage & limits |
| **V2.2** | Expanded Intelligence Engine | V2.1 | Migration `0011` (`0011_expanded_intelligence_events`); multi-pool detectors (volume, liquidity, price, emerging, cross-pool, token aggregate); significance scoring & grouping; unit + integration tests *(Completed)* | Controlled datasets produce expected events; correct token/pool attribution; zero duplicate events; works beyond SOL/USDC |
| **V2.3** | Hierarchical Reporting Engine | V2.2 | Migration `0012` (`0012_hierarchical_reporting`: `legacy_unverified` backfill, DB public-publication guard, typed-FK `report_relations`); secondary & primary report templates; Daily Brief synthesis of secondary reports; validation & auto-publish/withhold lifecycle; permanent slugs; cost metadata *(Completed)* | Secondary & primary reports generate from real observations; Daily Brief synthesises 24h + mini reports; validated public reports auto-publish without `/review` or Telegram; legacy V1 reports stay internal/unverified; typed-FK relations enforce referential integrity; duplicate triggers blocked |
| **V2.4** | Research-First Editorial Homepage, Archive & Admin Wallet Auth | V2.3 | Migration `0013` (`0013_admin_wallet_auth`); editorial homepage API with per-section readiness envelope (`available`/`empty`/`stale`/`unavailable`/`not_implemented`); newspaper-style `/` homepage; V1 `MarketOverview` restored under `/markets`; upgraded `/reports` archive & `/reports/[slug]` reader; single-administrator Solana wallet authentication (Phantom, Ed25519, PostgreSQL challenges/sessions, HttpOnly cookies, CSRF) protecting Review Desk, internal reports, approvals & Telegram *(Completed)* | Homepage prioritises published research; Daily Brief leads; permanent URLs work; missing/stale/not-implemented V2.5 sections are explicitly labelled without fabricated values; no raw provider calls from frontend; public vs. admin boundaries enforced server-side |
| **V2.5** | Market Sentiment & On-chain Intelligence | V2.3, V2.4 | Migration `0014` (`0014_sentiment_and_onchain_metrics`); deterministic composite sentiment methodology & history; DEX activity metrics; Solana network source assessment; report & homepage integration *(Planned)* | Sentiment reproducible from documented inputs; missing data handled transparently; DEX vs. network & account vs. owner strictly separated |
| **V2.6** | Subscriber Intelligence Workspace | V2.4 | Migration `0015` (`0015_subscriber_workspace`, subject to future schema needs); multi-user/subscriber authorization & per-user ownership extending V2.4 wallet-auth foundation (no public registration or email/password); personal watchlists, alerts, research requests; private reports; Subscriber Review Desk; user-controlled Telegram *(Planned)* | Strict per-user data isolation; public reports independent of subscriber workflow; explicit user approval required for Telegram |
| **V2.7** | Hardening & Production Readiness | V2.5, V2.6 | Migration `0016_rate_limiting` (UNLOGGED distributed rate limiting); bounded 6h auth/operational housekeeping; targeted security review & private-report isolation fixes; V2.6–V2.7 observability & EXPLAIN checks; verified `pg_dump`/`pg_restore` backup & isolated restore drill; user-level systemd templates & updated `docs/OPERATIONS.md` *(Completed)* | Reliable scheduled ingestion & reporting; 100% evidence-backed published reports; rate-limited public/auth/mutation endpoints; verified backup/restore recovery |

---

## 9. Security Verification Plan

All V2 implementation phases (`V2.1`–`V2.7`) must verify compliance with SMIP's security baseline:

1. **Secrets & BFF Boundary:**
   - All provider keys (`COINGECKO_API_KEY`, `SOLANA_RPC_URL`, `GEMINI_API`, `TELEGRAM_BOT_TOKEN`) remain strictly server-side in `.env` (`chmod 600`) and are never exposed to Next.js client bundles or public API responses.
   - Frontend components only call the FastAPI backend (`GET /api/v1/...`), never external market-data providers directly.
2. **Database Security & Injection Prevention:**
   - All new queries use SQLAlchemy 2.0 ORM or parameterized `text()` bindings—zero string concatenation in SQL.
   - Runtime backend and pipeline continue using least-privilege `smip_app` (`DATABASE_URL`); DDL runs exclusively via `smip_migrator` (`DATABASE_MIGRATION_URL`).
   - Database and test servers bind exclusively to `127.0.0.1` / `localhost` during local development and testing (never `0.0.0.0`).
   - Append-only triggers and revoked `UPDATE`/`DELETE` grants on `report_evidence` and `report_approvals` remain enforced and tested.
3. **Frontend XSS, CSP & Clickjacking Protection (V2.4):**
   - Report prose, headlines, news titles, and token metadata retrieved from PostgreSQL are treated as untrusted and rendered via React JSX auto-escaping; `dangerouslySetInnerHTML` is prohibited unless explicitly justified and sanitized with `DOMPurify`.
   - External news links and source URLs validate `http://` / `https://` schemes before rendering in `<a href>` (blocking `javascript:` URLs) and use `rel="noopener noreferrer"`.
   - Maintain strict response headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Permissions-Policy`, strict CORS allow-list, and CSP `frame-ancestors 'self'`).
4. **Implemented Single-Administrator Solana Wallet Authentication (V2.4):**
   - **Access model:** Two server-enforced roles:
     - **Public visitor:** Read-only access to the editorial homepage (`/api/v1/editorial/*`), validated publicly published reports (`visibility='public' AND publication_status='published' AND validation_status='passed'`), public market/asset/pool data, intelligence events, and external news. Denied access (`404`/`401`) to internal reports, drafts, withheld reports, Review Desk, approval history, and Telegram publishing.
     - **Administrator:** Single configured Solana wallet address (`SMIP_ADMIN_WALLET_ADDRESS`, validated as a 32-byte Base58 Ed25519 public key) with full access to the complete reports archive, internal/draft/withheld reports, Review Desk, approval/rejection/request-changes actions, and Telegram publishing controls.
   - **Signature-only wallet auth:** Uses Phantom (`window.phantom.solana` / `window.solana`) behind an extensible `SolanaWalletProvider` interface. Login signs a canonical Sign-In With Solana (SIWS) challenge message bound to domain, origin, wallet address, nonce, issue time, and short expiry — zero blockchain transactions and zero private-key or seed-phrase custody.
   - **Cryptographic verification & PostgreSQL persistence (`0013_admin_wallet_auth`):**
     - One-time challenges persisted in `admin_auth_challenges` and atomically consumed (`UPDATE ... WHERE consumed_at IS NULL AND expires_at > NOW() RETURNING`) before verification, preventing replay across restarts, workers, or failed attempts.
     - Ed25519 signatures verified server-side via `cryptography` (`Ed25519PublicKey.verify`).
     - Revocable expiring sessions persisted in `admin_auth_sessions` storing only `HMAC-SHA256(SMIP_AUTH_SESSION_SECRET, raw_token)` (`token_hash`) and a per-session `csrf_token`. Missing or short (`< 32` chars) `SMIP_AUTH_SESSION_SECRET` fails closed with HTTP `503` (no hardcoded fallback secret).
   - **Cookie, CSRF, and origin security:**
     - `HttpOnly`, `SameSite=Lax`, `Path=/`, no `Domain` attribute, HTTPS-aware `Secure` flag (`__Host-smip_admin_session` over HTTPS; `smip_admin_session` over local loopback HTTP). `X-Forwarded-Proto` is ignored by default (`smip_auth_trust_proxy_headers=False`).
     - Browser refresh restores the authoritative session and per-session `csrf_token` via `GET /api/v1/auth/session` (`Cache-Control: no-store`); tokens are never stored in `localStorage` or `sessionStorage`.
     - All state-changing admin endpoints (`POST /api/v1/auth/logout`, `POST /api/v1/reports/{id}/{submit-for-review,approve,request-changes,reject,publish/telegram}`) enforce `require_admin_session`, `X-CSRF-Token` constant-time validation, and `Origin`/`Referer` allow-list checks; `GET /api/v1/reports/publishing/telegram/status` also requires `require_admin_session`.
   - **Product scope & extensibility:** Public self-registration, email/password accounts, and private-key custody are not part of the current product direction. The V2.4 wallet-authentication foundation is designed to extend cleanly to multi-user/subscriber authorization and per-user resource ownership in **V2.6** without implementing multi-user registration now.
5. **Remaining Security & Operational Hardening:**
   - **API & authentication rate limiting *(Implemented in V2.7-C1)*:** Distributed PostgreSQL `UNLOGGED` fixed-window rate limiting (`0016_rate_limiting`) is active across `POST /api/v1/auth/challenge`, `POST /api/v1/auth/verify`, authenticated workspace/admin mutations, and public `GET /api/v1/*` endpoints (see Section 13).
   - **Expired challenge/session/rate-limit row cleanup *(Implemented in V2.7-C2)*:** Bounded 6-hour housekeeping inside `run_pipeline_once()` prunes expired/consumed challenges (`> 24h`), expired/revoked sessions (`> 7d`), and expired `api_rate_limit_buckets` windows without touching business or append-only tables (see Section 13.2).
6. **Error Handling & Logging:**
   - Generic error messages returned to API clients; detailed diagnostics logged server-side with `mask_url()` and `sanitize_text()` so secrets/tokens are never logged.

---

## 10. V2.0 Verification Checkpoint Sign-Off

| Checkpoint Criterion ([docs/v2_prd.md:L913-L916](file:///home/zackmendel/projects/smip_coinverse/docs/v2_prd.md#L913-L916)) | Status | Verification Reference |
|---|---|---|
| Every major V2 requirement maps to an existing capability, a required change, or a deferred feature | **Verified** | Section 3 (Requirements-to-Architecture Mapping Matrix) |
| No unnecessary V1 rewrite is proposed | **Verified** | Section 1 & Section 2 (all 19 V1 tables, 3 providers, ingestion runner, 7 detectors, Gemini validator, pipeline locks, FastAPI, Next.js, and systemd are reused and extended additively) |
| Database and pipeline changes are identified before implementation | **Verified** | Section 7 (Migrations `0009`–`0015`, with `0009`–`0013` completed through V2.4; pipeline schedule/orchestrator extensions and API/frontend changes documented ahead of code changes) |
| V2 branch created from completed V1 baseline | **Verified** | Branch `smip_v2` at commit `86c9fd8` (*"V1 is complete"*); zero application code or DB migrations altered in V2.0 |

> **Next Step:** V2.0–V2.4 are complete. V2.5 technical design and implementation plan are defined in **Section 11** below; await checkpoint approval before starting V2.5 implementation.

---

## 11. V2.5 — Market Sentiment & On-Chain Intelligence Technical Design

> **Status:** Methodology & Data-Feasibility Signed Off (Ready for V2.5-C1 Implementation Upon Go-Ahead)  
> **Depends On:** V2.1–V2.4 (Migrations `0009`–`0013` completed)  
> **Infrastructure Constraint:** PostgreSQL 16 only; zero new infrastructure (no Redis, Kafka, DuckDB, or Celery) and zero new external providers.

### 11.1 Deterministic Composite Market Sentiment Methodology (`smip-sentiment-v1.0`)

Market sentiment is computed strictly deterministically in exact Python `Decimal` (`ROUND_HALF_EVEN`) from persisted PostgreSQL observations—never from LLM intuition, and never from unverified social feeds (comprehensive social sentiment remains deferred per PRD §9.2).

#### Output Scale & Canonical Classifications (PRD §9.2)
- **Composite Score:** `Decimal` in `[0.00, 100.00]` stored in unconstrained PostgreSQL `NUMERIC`, displayed to 2 decimal places via shared formatting utilities.
- **Classification Bands (inclusive lower bounds):**
  - `0.00 <= score < 25.00` → `bearish`
  - `25.00 <= score < 42.00` → `moderately_bearish`
  - `42.00 <= score < 58.00` → `neutral`
  - `58.00 <= score < 75.00` → `moderately_bullish`
  - `75.00 <= score <= 100.00` → `bullish`
- **Analytical Disclaimer:** Sentiment is presented strictly as a descriptive summary of observed conditions within SMIP's tracked universe, never as a forecast, trading signal, or exhaustive Solana ecosystem gauge.

#### Orthogonal Pillar Inputs & Anti-Double-Counting Contract

| Pillar | Base Weight | Source & Table | Window & Freshness SLA | Measurement & Normalization (`0..100`) | Anti-Double-Counting & Limitations |
|---|---|---|---|---|---|
| **1a. SOL Momentum** | `0.15` | CoinGecko Pro (`token_market_snapshots`, SOL) | 24h change; SLA `60m` | Latest SOL snapshot within SLA; `50 + clamp(price_change_24h_pct, -15, 15) / 15 * 50` | Aggregated market price only; distinct from DEX pool prices. |
| **1b. Volume-Weighted Market Breadth** | `0.20` | CoinGecko Pro (`token_market_snapshots`, active assets with `coingecko_id IS NOT NULL`) | 24h change & 24h USD volume; SLA `60m` | One latest snapshot per eligible asset (`aggregated_volume_24h_usd >= $10,000`, non-null `price_change_24h_pct`, min `>= 3` assets); `50 + 50 * ((V_up - V_down) / V_total)` (assets with `0%` change enter `V_total` neutrally) | Unweighted advancing/declining counts are stored in `contributing_indicators` for transparency only—never scored alongside volume-weighted breadth. |
| **2. DEX Trading Activity (`buy_transaction_share`)** | `0.25` | GeckoTerminal (`pool_snapshots`, `monitored` + `eligible` pools) | Rolling 24h; SLA `60m` | One latest fresh snapshot per pool where **both** `buys_24h` and `sells_24h` are non-null (verified integer transaction counts from `attributes.transactions.h24.{buys,sells}`); `buy_transaction_share = sum(buys_24h) / sum(buys_24h + sells_24h)` (min `>= 3` contributing pools and `>= 50` total txns); linear map `[0.35, 0.65]` → `[0, 100]` (transaction-count skew, not USD capital flow) | Bounded to monitored/eligible pools (`is_exhaustive=False`). Measures **transaction-count share only**—never described as USD orderflow or capital inflow. Pools missing either count are excluded (`missing_field_pool_count`), never coerced to `0`. `pool_volume_spike`, `pool_snapshot_volume_spike`, and `orderflow_imbalance` events are excluded from Pillar 4. Trade-level USD buy/sell volume is tracked separately in `onchain_activity_snapshots` (`pool_trades` deep-detail subset) and never substituted here. |
| **3. Liquidity Conditions (Matched Cohort)** | `0.25` | GeckoTerminal (`pool_snapshots`, `monitored` + `eligible` pools) | 24h delta `[T-24h ± 2h, T]`; SLA `60m` | One latest fresh snapshot per pool matched to one historical anchor per pool in `[T-24h ± 2h]` (min `>= 3` matched pools and `L_24h >= $10,000`); `net_liq_pct = (L_now - L_24h) / L_24h * 100`; `50 + clamp(net_liq_pct, -20, 20) / 20 * 50` | Matched-cohort requirement prevents newly discovered pools from artificially inflating liquidity. `liquidity_shift` events are excluded from Pillar 4. |
| **4. Orthogonal Intelligence Signals** | `0.15` | Deterministic Engine (`intelligence_events`, `meaningful_event` & `report_worthy`) + `pipeline_runs` freshness check | Preceding 24h UTC; engine SLA `120m` | Evidence-directed scoring only (see Pillar 4 rules below); deduplicated to max 1 vote per `event_group_key`; `50 + clamp((S_pos - S_neg) / max(S_total, 100), -1, 1) * 50` (`50.00` only when engine run is fresh and zero qualifying events occurred) | Strictly excludes overlapping Pillars 1–3 events, directionally ambiguous market-structure anomalies, and static/unclassified concentration conditions. |
| **5. External News Context** | `0.00` | CoinGecko News (`news_items`) | Preceding 24h UTC; SLA `180m` | **Non-scoring contextual metadata only** (`news_count_24h`, linked publishers/headlines) | `news_items` has no verified polarity metadata; keyword heuristics and LLM sentiment guessing are explicitly prohibited. |

#### Pillar 4 Event-Direction Rules & Freshness Guard (Verified Against `backend/intelligence/detectors/`)
1. **Evidence-gated directional events (included in Pillar 4 scoring only when persisted evidence supports direction):**
   - `emerging_pool_activity`: Preserved as an important emerging-activity intelligence signal, but **never** automatically classified as constructive merely because liquidity and volume are forming (activity alone is not proof of bullishness). Allowed a positive (`+1`) directional vote **only when** persisted `metrics_json` evidence supports genuinely constructive buy-side participation (`buys_24h IS NOT NULL`, `sells_24h IS NOT NULL`, `buys_24h + sells_24h >= 50`, and `buys_24h / (buys_24h + sells_24h) >= 0.55`); otherwise treated as **neutral/contextual (`0` directional vote)** and excluded from directional scoring.
   - `anomalous_trade`: Buy/sell classification (`metrics_json.kind IN ('buy', 'sell')`) is evidence about an individual large trade, **not** automatically proof of broader market direction. Eligible for directional scoring (`+1` for `'buy'`, `-1` for `'sell'`) only when `kind` is valid and `pool_volume_usd > 0`, and strictly bounded by single-vote `event_group_key` deduplication and the `max(S_total, 100)` damping denominator so individual trades never dominate or imply market-wide direction; excluded/neutral if `kind` or USD magnitude is missing.
2. **Excluded from Pillar 4 directional scoring:**
   - *Anti-double-counting (already measured in Pillars 1–3):* `aggregated_price_move_1h`, `aggregated_price_move_24h`, `aggregated_price_move_7d`, `aggregated_volatility_spike`, `pool_volume_spike`, `pool_snapshot_volume_spike`, `orderflow_imbalance`, `liquidity_shift`.
   - *Directionally ambiguous market-structure anomalies (recorded as non-directional contextual counts only):* `price_dislocation` (premium/discount vs. CEX reflects arbitrage lag or thin liquidity, not inherent bearishness), `tracked_pool_price_divergence` (unsigned spread), `token_multi_pool_activity` (unsigned multi-pool dispersion).
   - *Static/structural concentration conditions (recorded as contextual risk metadata only):* `wallet_owner_concentration`, `unclassified_holder_concentration` (may include LP vaults or program accounts per `holders.py`), `tracked_pool_liquidity_comparison`.
3. **Significance weighting & event-group deduplication:**
   - Filter to `significance_tier IN ('meaningful_event', 'report_worthy')` with `significance_score IS NOT NULL` over `[T - 24h, T]`.
   - Group by `COALESCE(event_group_key, dedupe_key)` so each group contributes **at most one vote** bounded by `group_weight = max(significance_score)` within the group: compute `group_net = sum(direction_i * significance_score_i)` across group members; if `group_net > 0` add `group_weight` to `S_pos`, if `group_net < 0` add `group_weight` to `S_neg`, if `group_net == 0` treat the group as neutral (`0` directional vote).
4. **Zero qualifying events vs. unavailable/stale detection:**
   - Query `pipeline_runs` for the latest row with `detection_status = 'success'` and `completed_at >= T - 120m`.
   - **Fresh successful run + 0 qualifying events:** Pillar 4 is **available** (`pillar_status = 'available_zero_events'`) and contributes neutral `50.00` (included in `pillar_completeness`).
   - **No fresh successful detection run (failed, skipped, or older than 120m):** Pillar 4 is **unavailable/stale** (`pillar_status = 'stale_or_unavailable'`) and **excluded** from the composite sum (remaining weights proportionally re-normalized, `pillar_completeness` reduced by `0.15`). Never silently default to `50.00`.

#### Exact Aggregation & Deduplication Rules (All Sentiment & DEX Metrics)
- **Pools (one latest snapshot per `pool_id`):** Filter `pools.monitoring_status IN ('eligible', 'monitored')`. For current time `T`, select strictly one row per `pool_id` (`DISTINCT ON (pool_id) ... ORDER BY pool_id, observed_at DESC, id DESC`) satisfying `T - 60m <= observed_at <= T`. **Never sum repeated snapshots from the same pool.** Exclude `NULL` field values from metric sums (recording `missing_field_pool_count` in metadata); never coerce `NULL` to `0`.
- **Unit & window compatibility:** Never mix `pool_volume_1h_usd` with `pool_volume_24h_usd`, never mix `pool_snapshots` with `token_market_snapshots`, and ensure all USD sums use compatible USD-denominated columns (`pool_liquidity_usd` = total two-sided pool reserve USD).
- **Matched-cohort liquidity comparison:** For each fresh eligible/monitored pool at `T`, select at most one anchor snapshot for the same `pool_id` in `[T - 26h, T - 22h]` closest to `T - 24h` (tie-break: latest `observed_at`, then highest `id`) with `pool_liquidity_usd > 0`. Restrict the liquidity delta strictly to the intersection `C_matched` present with positive liquidity at both `T` and `T - 24h`. Require `len(C_matched) >= 3` pools AND `L_24h >= $10,000`; otherwise exclude Pillar 3 (`insufficient_matched_cohort`).
- **Market breadth asset eligibility:** Filter `assets.is_active = TRUE AND coingecko_id IS NOT NULL`. Select strictly one latest `token_market_snapshots` row per `asset_id` (`DISTINCT ON (asset_id) ... ORDER BY asset_id, observed_at DESC, id DESC`) within `T - 60m <= observed_at <= T`. Require non-null `price_change_24h_pct` and non-null `aggregated_volume_24h_usd >= $10,000`. Require `>= 3` eligible assets and `V_total > 0`; otherwise exclude Pillar 1b (`insufficient_breadth_cohort`).

#### Separation of Pillar Completeness, Observation Coverage, and Confidence
V2.5 strictly separates three distinct quality concepts so `100%` pillar completeness can never be mistaken for exhaustive Solana ecosystem coverage:
1. **Pillar Completeness (`pillar_completeness` in `[0.00, 1.00]`):**
   - `sum(available_base_weights)` across the scored pillars (`1a`, `1b`, `2`, `3`, `4`).
   - Missing, stale, or under-sampled pillars are excluded and remaining available weights are proportionally re-normalized: `effective_weight_i = base_weight_i / sum(available_base_weights)`.
   - If `pillar_completeness < 0.50` → persist `status = 'insufficient_data'`, `composite_score = NULL`, `classification = NULL`, `confidence = 'low'`.
2. **Observation Coverage (`coverage_metadata` JSONB — always explicit):**
   - Persists `tracked_assets_total`, `eligible_breadth_assets_count`, `breadth_coverage_ratio`, `monitored_eligible_pools_total`, `fresh_pools_observed_count`, `dex_pool_coverage_ratio`, `matched_liquidity_cohort_pools_count`, `matched_cohort_ratio`, `deep_detail_pools_observed_count`, `is_exhaustive = False`, and a concise factual `coverage_disclosure` string.
3. **Confidence (`confidence`: `'high' | 'medium' | 'low'`):**
   - Determined jointly by pillar completeness, sample sufficiency, freshness, and tracked-universe coverage:
     - **`low`**: `status = 'insufficient_data'` (`pillar_completeness < 0.50`), OR `pillar_completeness < 0.80`, OR `eligible_breadth_assets_count < 5`, OR `fresh_pools_observed_count < 5`, OR `matched_liquidity_cohort_pools_count < 3`, OR `dex_pool_coverage_ratio < 0.50`.
     - **`medium`**: `pillar_completeness >= 0.80`, meets minimum sample floors, `dex_pool_coverage_ratio >= 0.50`, AND (`pillar_completeness < 1.00` OR `dex_pool_coverage_ratio < 0.80` OR `matched_cohort_ratio < 0.50`).
     - **`high`**: `pillar_completeness == 1.00`, all pillars fresh within SLA, `eligible_breadth_assets_count >= 10`, `fresh_pools_observed_count >= 10`, `dex_pool_coverage_ratio >= 0.80`, AND `matched_liquidity_cohort_pools_count >= 5` (`matched_cohort_ratio >= 0.50`).
   - **UI & report labelling rule:** Even `confidence = 'high'` must be presented as *"High confidence (within SMIP tracked universe)"* alongside `coverage_disclosure`, never as exhaustive Solana market coverage.

### 11.2 On-Chain Activity Metrics & Verified Source Capability Assessment

V2.5 strictly separates **Tracked DEX Activity**, **Observed Pool Activity**, **Token-Level Activity**, and **Solana Network Throughput Telemetry** based on verified code in `backend/providers/solana_rpc.py`, `backend/models/onchain.py`, `backend/ingestion/normalizers/pools.py`, and `backend/intelligence/detectors/anomalous_trade.py`:

| Scope (`activity_scope`) | Verified Supported Metrics | Source & Table | Granularity & SLA | Verified Field Semantics & Limitations | V2.5 Disposition |
|---|---|---|---|---|---|
| **Tracked DEX Aggregate** (`dex_aggregate`) | Aggregate 24h & 1h DEX volume USD, total 24h buy/sell transaction counts, `buy_transaction_share` (`sum(buys_24h) / sum(buys_24h + sells_24h)` — transaction-count ratio, not USD orderflow), total & matched-cohort two-sided reserve liquidity USD, active monitored/eligible pool counts | GeckoTerminal (`pool_snapshots`, `monitored` + `eligible`, strictly 1 latest snapshot per `pool_id`) | 60m snapshot cadence; SLA `60m` | Bounded tracked pool subset (`is_exhaustive=False`); missing (`NULL`) fields excluded, never coerced to `0`. | **Implement in V2.5** |
| **Observed Pool Trades** (`dex_aggregate` deep-detail subset) | Observed trade count (rolling 6h/24h), buy vs. sell trade counts and USD volume (for non-null `pool_volume_usd > 0`, tracking `trades_missing_usd_count`), `provider_flagged_anomalous_trade_count` (`pool_trades.is_anomalous = TRUE`), `smip_anomalous_trade_count` & USD volume (linked unambiguously via `intelligence_events.metrics_json->>'trade_id'`), `distinct_observed_tx_signers` (`COUNT(DISTINCT tx_from_address) WHERE tx_from_address IS NOT NULL`) | GeckoTerminal `gt_get_pool_details` (`pool_trades`) + `intelligence_events` (`event_type='anomalous_trade'`) | 60m rotation; rolling 6h/24h; SLA `120m` | Bounded to rotating deep-detail pools (`max_deep_details_per_cycle`). `pool_trades.is_anomalous` is strictly GeckoTerminal's provider flag (never updated by SMIP); SMIP's statistical anomalies link via `metrics_json.trade_id`. `tx_from_address` is a nullable transaction signer/fee-payer (may be router/bot), **never** verified unique economic traders. | **Implement in V2.5 (verified fields only)** |
| **Token-Level Holder & Supply** (reused existing tables) | Top-N concentration (`top_10_pct_supply`), `subject_type` breakdown (`wallet_owner` vs. `token_account` vs. `provider_unclassified`), LP/program flags, SPL `total_supply` | Solana RPC & CoinGecko Onchain (`token_holder_snapshots`, `assets`) | 6h cadence; SLA `360m` | Strict `subject_type` guards (never infer wallet ownership from `token_account` or `provider_unclassified`); WSOL mint supply flagged as wrapped supply only. | **Reuse & surface in V2.5** |
| **Solana Network Throughput Telemetry** (`network`) | **Duration-weighted Total TPS** over latest 5 valid samples: `Decimal(SUM(numTransactions)) / Decimal(SUM(samplePeriodSecs))` (never an unweighted average of per-sample TPS values), `slots_per_second = Decimal(SUM(numSlots)) / Decimal(SUM(samplePeriodSecs))`, `sample_count`, `total_sample_period_secs`, `total_transactions`, `latest_sample_slot`, and current epoch telemetry (`epoch`, `slot_index`, `slots_in_epoch`, `epoch_progress_pct`, `absolute_slot`, optional `block_height` & `transaction_count`) | Solana JSON-RPC (`SolanaRPCProvider` — add thin wrappers for `getRecentPerformanceSamples(limit=5)` & `getEpochInfo`) | 60m snapshot cadence; default 5 valid ~60s samples; SLA `60m` | **Current throughput telemetry only** (includes consensus vote transactions). Discard invalid samples (`samplePeriodSecs <= 0` or missing/negative `numTransactions`); if `1 <= valid_samples < 5`, compute duration-weighted TPS with explicit `limitations` note; if `0` valid samples, persist `total_tps = NULL` (never `0`) without blocking `dex_aggregate`. Standard RPC retains ~720 samples (~12h) and does **not** provide historical multi-day analytics. | **Implement in V2.5 (explicitly labelled total TPS & epoch telemetry)** |
| **Non-Vote TPS, Network DAA, Total Transfers & Notable Wallet Transfers** | Non-vote TPS, Daily Active Addresses (DAA), unique economic DEX traders, total network transfer volume, notable wallet-to-wallet transfers | Requires dedicated indexed analytics provider (e.g., Helius Enhanced APIs / Dune / Flipside / Geyser) | N/A | `getRecentPerformanceSamples` does not reliably supply non-vote TPS across all RPC nodes/providers; standard RPC and CoinGecko/GeckoTerminal cannot supply network-wide DAA, complete transfer graphs, or unique economic traders. Approximating from `pool_trades` is prohibited. | **Explicitly Deferred (Post-V2.5)** |

### 11.3 Reporting, API & Frontend Integration Contract

- **Reporting Engine Reuse (Zero Parallel Engine):**
  - Extend `select_v2_evidence_package()` in `backend/reporting/evidence_selector.py` to include the latest `market_sentiment_snapshot` (plus 24h/7d comparison where available) and latest `onchain_activity_snapshots` (`dex_aggregate` and `network`) for `daily_brief`, `market_update_6h`, `weekly_review`, and `onchain_activity` secondary reports.
  - Register `'market_sentiment_snapshot'` and `'onchain_activity_snapshot'` in `ALLOWED_EVIDENCE_TYPES`, `EVIDENCE_MODEL_MAP`, and `EVIDENCE_FIELD_UNITS` so `validate_report_against_evidence()` deterministically validates all cited sentiment and on-chain figures.
  - Enable periodic `onchain_activity` secondary report triggers (every 6h) in `build_v2_scheduled_triggers()` once fresh `onchain_activity_snapshots` exist.
- **Read-Only API Endpoints:**
  - `GET /api/v1/sentiment/latest` and `GET /api/v1/sentiment/history` (`start`, `end`, `limit`, `offset`).
  - `GET /api/v1/onchain/activity/latest` and `GET /api/v1/onchain/activity/history` (`scope=dex_aggregate|network`, `start`, `end`, `limit`, `offset`).
  - Upgrade `build_market_sentiment_section()` and `build_onchain_activity_section()` in `backend/repositories/editorial.py` from `'not_implemented'` to `'available' | 'stale' | 'empty'`, while preserving explicit disclosure that non-vote TPS, network-wide DAA, and notable wallet transfers remain deferred.
- **Frontend Presentation:**
  - Upgrade the homepage **Market Sentiment** and **On-chain Activity** cards in `editorial-homepage.tsx` to render live readiness envelopes using shared `frontend/src/lib/format.ts` utilities, displaying separate **pillar completeness**, **tracked-universe coverage**, and **confidence** badges, explicit **Tracked DEX vs. Network Throughput Telemetry** separation, and non-prediction disclaimers.

### 11.4 Sequenced V2.5 Implementation Plan & Verification Checkpoints

| Checkpoint | Scope & Deliverables | Dependencies | Acceptance Criteria & Tests |
|---|---|---|---|
| **V2.5-C1: Schema, Models & Repositories** | Migration `0014_sentiment_and_onchain` (revises `0013_admin_wallet_auth`); `MarketSentimentSnapshot` & `OnchainActivitySnapshot` ORM models; `evidence.py` model map; read/write repositories. | `0013_admin_wallet_auth` | `alembic upgrade head` & `downgrade -> upgrade` round-trip pass; `smip_app` DML grants verified; `report_evidence` append-only triggers remain intact; DB CHECK guards reject invalid score/classification/scope rows. |
| **V2.5-C2: Deterministic Engines & Pipeline Stage** | Pure Decimal `backend/intelligence/sentiment.py` (`smip-sentiment-v1.0`); `backend/intelligence/onchain_activity.py` (deduplicated DEX aggregate + verified `pool_trades` metrics + `SolanaRPCProvider` `getRecentPerformanceSamples`/`getEpochInfo` total-TPS & epoch telemetry); pipeline integration (`orchestrator.py`, `schedule.py`) & config settings. | V2.5-C1 | Controlled unit & PG tests prove exact reproducibility, single-latest-snapshot deduplication per pool/asset, matched-cohort liquidity delta (`>= 3` pools, `L_24h >= $10k`), Pillar 4 evidence-directed mapping & `pipeline_runs` zero-event vs. stale distinction, separate completeness/coverage/confidence scoring, `insufficient_data` guard (`pillar_completeness < 0.50`), unambiguous `anomalous_trade` linkage via `trade_id`, and idempotent snapshot writes. |
| **V2.5-C3: Reporting & REST/Editorial APIs** | `evidence_selector.py` + `EVIDENCE_FIELD_UNITS` + `onchain_activity` 6h trigger; `/api/v1/sentiment/*` and `/api/v1/onchain/activity/*` routes; upgrade `editorial.py` homepage/section endpoints. | V2.5-C2 | Daily Brief / 6h Update / Weekly Review / `onchain_activity` reports cite and deterministically validate sentiment & on-chain evidence; editorial homepage transitions both V2.5 sections from `not_implemented` to `available`/`stale`/`empty` without fabricating deferred network metrics (non-vote TPS, DAA, notable wallet transfers). |
| **V2.5-C4: Frontend Presentation & Verification** | Upgrade homepage **Market Sentiment** & **On-chain Activity** cards in `editorial-homepage.tsx`, `types/api.ts`, `lib/api.ts`; shared formatting & responsive layout verification. | V2.5-C3 | `npm run typecheck` & `npm run build` pass with 0 errors; explicit DEX-vs-network telemetry labels, separate completeness/coverage/confidence notices, and non-prediction disclaimers rendered; zero client-side raw provider calls. |

#### Operational Cadence & Capacity Impact
- **Computation cadence (resolved):**
  - **Market sentiment snapshots:** every **60 minutes**.
  - **On-chain activity snapshots (`dex_aggregate` & `network`):** every **60 minutes**.
  - Integrated into the existing 15-minute `smip-pipeline.timer` schedule evaluation without modifying its default 15-minute cadence or production schedule, preserving the **60-minute freshness SLA** for both datasets. Cadence may be revisited later based on observed six-hour Market Update freshness and operational cost.
- **Provider credit impact:** Negligible—DEX aggregate and sentiment calculations read exclusively from existing PostgreSQL snapshots (0 extra CoinGecko/GeckoTerminal calls). Bounded network throughput telemetry adds at most 2 lightweight Solana RPC read calls (`getRecentPerformanceSamples(limit=5)`, `getEpochInfo`) per 60-minute cycle.
- **Storage impact:** ~1 sentiment row + ~2 on-chain snapshot rows per 60-minute cycle (~72 rows/day), trivially handled by PostgreSQL 16 with existing indexes.

---

## 12. V2.6 — Subscriber Intelligence Workspace Technical Design

> **Status:** V2.6-C1 through C4 Complete (PostgreSQL user allowlist, multi-user wallet auth, watchlists, personal feed, deterministic alerts, private research requests under shared V2 Gemini ceiling of 3 calls/cycle & 16 calls/UTC day, Subscriber Review Desk, and `/my-intelligence` frontend workspace; per-subscriber verified Telegram destination onboarding pending schema/verification approval)  
> **Depends On:** V2.4 (`0013_admin_wallet_auth`) & V2.5 (`0014_sentiment_and_onchain`, verified current Alembic head)  
> **Infrastructure Constraint:** PostgreSQL 16 only; zero new infrastructure (no Redis, Kafka, Celery, or external queue/scheduler).

### 12.1 Confirmed Product & Operational Boundaries

1. **Allowlisted Wallet Auth Only:** Subscriber onboarding uses an administrator-managed PostgreSQL `users` allowlist keyed by Solana `wallet_address` (`role IN ('admin', 'subscriber')`). `SMIP_ADMIN_WALLET_ADDRESS` remains the bootstrap administrator and is idempotently reconciled into `users` (`role = 'admin', is_active = true`). No public self-registration, email/password accounts, private-key custody, paid-tier billing, or subscription entitlements.
2. **Account Lifecycle (Deactivation over Deletion):** Users are offboarded via deactivation (`is_active = false`, `deactivated_at = NOW()`) and immediate session revocation (`revoked_at = NOW()`), never hard deletion. All ownership foreign keys on historical records (`ai_reports`, `user_alert_deliveries`, `user_alert_acknowledgements`, `user_research_requests`) use **`ON DELETE RESTRICT`** so private reports and audit trails can never be orphaned.
3. **Personal Monitoring Semantics:** `user_watchlists` initially personalizes `/api/v1/workspace/feed` and `/api/v1/workspace/alerts` matching strictly over **existing** V2.1–V2.5 observations (`token_market_snapshots`, `pool_snapshots`, `intelligence_events`). Adding an asset or pool to a personal watchlist never mutates global `assets.is_watchlist`, `pools.monitoring_tier`, or ingestion priority, and cannot bypass V2.1 bounded probation/capacity controls.
4. **Public Editorial Independence:** Public reports (`visibility = 'public'`) continue auto-publishing independently of subscriber workflows and never trigger Telegram. Every subscriber-controlled external publication requires explicit owner approval (`report_approvals`) and writes an immutable `report_publications` audit record.
5. **Telegram Destination Onboarding (Deferred to V2.6-C3):** Subscribers may only publish to explicitly verified, administrator-approved Telegram destinations associated with their account (never arbitrary unverified chat IDs or user-supplied bot tokens). Destination verification schema and workflow are intentionally excluded from V2.6-C1 and finalized in V2.6-C3.

### 12.2 Session Migration Compatibility & Authoritative Role Model

- **In-place extension of V2.4 tables:** `admin_auth_challenges` and `admin_auth_sessions` remain intact with the same cookie names (`__Host-smip_admin_session` / `smip_admin_session`), `HttpOnly`, `SameSite=Lax`, HMAC-SHA256 `token_hash`, per-session `csrf_token`, and Origin/Referer checks.
- **Clean migration of legacy V2.4 sessions (no ambiguous nullable active sessions):**
  - During `0015_subscriber_workspace` `upgrade()`, all pre-existing `admin_auth_sessions` rows are immediately revoked (`UPDATE admin_auth_sessions SET revoked_at = COALESCE(revoked_at, NOW())`), requiring a fresh wallet signature after upgrade.
  - `user_id UUID NULL REFERENCES users(id) ON DELETE RESTRICT` is added with DB constraint **`CHECK (revoked_at IS NOT NULL OR user_id IS NOT NULL)`** (`ck_admin_auth_sessions_active_requires_user`), guaranteeing at the PostgreSQL level that every active session is bound to a valid `users.id` while preserving revoked historical session rows.
- **`users.role` as sole role authority (no redundant session `role` column):**
  - `admin_auth_sessions` does **not** store a redundant `role` column.
  - `require_authenticated_user` joins `admin_auth_sessions` with `users` on every protected request (`revoked_at IS NULL AND expires_at > NOW() AND users.is_active IS TRUE`) and reads `users.role` live from PostgreSQL. Role changes and account deactivation therefore take effect immediately on the next request.
- **Role dependencies:** `require_admin_session` requires `user.role == 'admin'` (preserving 100% compatibility with V2.4 admin routes and tests); `require_authenticated_user` permits both `admin` and `subscriber` on `/api/v1/workspace/*` scoped strictly to `current_user.id`. `GET /api/v1/auth/session` widens `role` to `'admin' | 'subscriber' | 'public'`.

### 12.3 Migration `0015_subscriber_workspace` Schema, Constraints & Indexes

Revises `0014_sentiment_and_onchain` (25-char revision ID `0015_subscriber_workspace`, fits `VARCHAR(32)`):

| Table / Alteration | Key Columns | Constraints, Indexes & FK Deletion Semantics | `smip_app` Privileges & Immutability |
|---|---|---|---|
| **`users`** *(new)* | `id UUID PK`, `wallet_address TEXT UNIQUE NOT NULL`, `role TEXT NOT NULL`, `display_label TEXT NULL`, `is_active BOOLEAN NOT NULL DEFAULT true`, `deactivated_at TIMESTAMPTZ NULL`, `created_at`, `updated_at` | `CHECK (role IN ('admin', 'subscriber'))`; `CHECK (length(btrim(wallet_address)) > 0)`; `CHECK (is_active = true OR deactivated_at IS NOT NULL)`; `ix_users_role_active (role, is_active)` | `SELECT, INSERT, UPDATE` (no `DELETE`; deactivation preferred) |
| **`admin_auth_sessions`** *(alter)* | Revoke pre-0015 rows; add `user_id UUID NULL` (no redundant `role` column) | `FK (user_id) REFERENCES users(id) ON DELETE RESTRICT`; `CHECK (revoked_at IS NOT NULL OR user_id IS NOT NULL)`; `ix_admin_auth_sessions_user_expires (user_id, expires_at DESC)` | Existing V2.4 DML grants preserved |
| **`ai_reports`** *(alter)* | Add `owner_user_id UUID NULL` | `FK (owner_user_id) REFERENCES users(id) ON DELETE RESTRICT`; `UNIQUE (id, owner_user_id)` (`uq_ai_reports_id_owner`, enabling composite tenant FK); `CHECK (visibility <> 'private' OR owner_user_id IS NOT NULL)`; `ix_ai_reports_owner_generated (owner_user_id, generated_at DESC) WHERE owner_user_id IS NOT NULL` | Existing DML grants & `public_publication_guard` preserved |
| **`user_watchlists`** *(new)* | `id UUID PK`, `user_id UUID NOT NULL`, `asset_id UUID NULL`, `pool_id UUID NULL`, `notes TEXT NULL`, `created_at` | `FK (user_id) -> users(id) ON DELETE RESTRICT`; `FK (asset_id) -> assets(id) ON DELETE CASCADE`; `FK (pool_id) -> pools(id) ON DELETE CASCADE`; `CHECK ((asset_id IS NOT NULL) <> (pool_id IS NOT NULL))`; partial uniques `(user_id, asset_id) WHERE asset_id IS NOT NULL` and `(user_id, pool_id) WHERE pool_id IS NOT NULL`; `ix_user_watchlists_user_created (user_id, created_at DESC)` | `SELECT, INSERT, UPDATE, DELETE` |
| **`user_alert_rules`** *(new)* | `id UUID PK`, `user_id UUID NOT NULL`, `asset_id UUID NULL`, `pool_id UUID NULL`, `event_types JSONB NOT NULL DEFAULT '[]'`, `min_severity TEXT NOT NULL DEFAULT 'warning'`, `min_significance_score NUMERIC NULL`, `is_enabled BOOLEAN NOT NULL DEFAULT true`, `created_at`, `updated_at` | `FK (user_id) -> users(id) ON DELETE RESTRICT`; `FK (asset_id) -> assets(id) ON DELETE CASCADE`; `FK (pool_id) -> pools(id) ON DELETE CASCADE`; `UNIQUE (id, user_id)` (`uq_user_alert_rules_id_user`); `CHECK (NOT (asset_id IS NOT NULL AND pool_id IS NOT NULL))` (global-watchlist, single-asset, or single-pool — never both); `CHECK (jsonb_typeof(event_types) = 'array')` (canonical event-type membership validated in Pydantic/service layer); `CHECK (min_severity IN ('info', 'warning', 'critical'))`; `CHECK (min_significance_score IS NULL OR (min_significance_score >= 0 AND min_significance_score <= 100))`; `ix_user_alert_rules_user_enabled (user_id, is_enabled)` | `SELECT, INSERT, UPDATE, DELETE` |
| **`user_alert_deliveries`** *(new, append-only)* | `id BIGINT IDENTITY PK`, `user_id UUID NOT NULL`, `rule_id UUID NOT NULL`, `intelligence_event_id UUID NOT NULL`, `matched_snapshot JSONB NOT NULL DEFAULT '{}'`, `triggered_at TIMESTAMPTZ NOT NULL DEFAULT now()` | **Composite tenant FK:** `FK (rule_id, user_id) -> user_alert_rules(id, user_id) ON DELETE RESTRICT`; `FK (user_id) -> users(id) ON DELETE RESTRICT`; `FK (intelligence_event_id) -> intelligence_events(id) ON DELETE CASCADE`; `UNIQUE (id, user_id)` (`uq_user_alert_deliveries_id_user`); `UNIQUE (rule_id, intelligence_event_id)` (`user_alert_deliveries_idempotency`); `ix_user_alert_deliveries_user_triggered (user_id, triggered_at DESC)` | **Append-only:** `trg_user_alert_deliveries_append_only` (`prevent_append_only_mutation()`); `REVOKE UPDATE, DELETE, TRUNCATE`; `GRANT SELECT, INSERT` + sequence usage |
| **`user_alert_acknowledgements`** *(new, append-only)* | `id BIGINT IDENTITY PK`, `delivery_id BIGINT NOT NULL`, `user_id UUID NOT NULL`, `acknowledged_at TIMESTAMPTZ NOT NULL DEFAULT now()` | **Composite tenant FK:** `FK (delivery_id, user_id) -> user_alert_deliveries(id, user_id) ON DELETE RESTRICT`; `FK (user_id) -> users(id) ON DELETE RESTRICT`; `UNIQUE (delivery_id)` (`user_alert_acknowledgements_idempotency`); `ix_user_alert_acknowledgements_user_ack (user_id, acknowledged_at DESC)` | **Append-only:** `trg_user_alert_acknowledgements_append_only` (`prevent_append_only_mutation()`); `REVOKE UPDATE, DELETE, TRUNCATE`; `GRANT SELECT, INSERT` + sequence usage |
| **`user_research_requests`** *(new)* | `id UUID PK`, `user_id UUID NOT NULL`, `quota_date_utc DATE NOT NULL`, `client_idempotency_key TEXT NOT NULL`, `report_type TEXT NOT NULL`, `scope_type TEXT NOT NULL`, `asset_id UUID NULL`, `pool_id UUID NULL`, `custom_instructions TEXT NULL`, `trigger_key TEXT UNIQUE NOT NULL`, `status TEXT NOT NULL DEFAULT 'pending'`, `attempts INT NOT NULL DEFAULT 0`, `max_attempts INT NOT NULL DEFAULT 2`, `claimed_at TIMESTAMPTZ NULL`, `lease_expires_at TIMESTAMPTZ NULL`, `next_retry_after TIMESTAMPTZ NULL`, `pipeline_run_id UUID NULL`, `resulting_report_id UUID NULL`, `failure_kind TEXT NULL`, `error_message TEXT NULL`, `created_at`, `completed_at TIMESTAMPTZ NULL` | `FK (user_id) -> users(id) ON DELETE RESTRICT`; `FK (asset_id) -> assets(id) ON DELETE SET NULL`; `FK (pool_id) -> pools(id) ON DELETE SET NULL`; `FK (pipeline_run_id) -> pipeline_runs(id) ON DELETE SET NULL`; **Composite tenant FK:** `FK (resulting_report_id, user_id) -> ai_reports(id, owner_user_id) ON DELETE RESTRICT`; `UNIQUE (user_id, client_idempotency_key)` (`uq_user_research_requests_user_idempotency`); `CHECK (length(btrim(client_idempotency_key)) BETWEEN 1 AND 128)`; **Type/scope/target alignment:** `CHECK ((report_type IN ('token_research', 'price_movement') AND scope_type = 'asset' AND asset_id IS NOT NULL AND pool_id IS NULL) OR (report_type = 'onchain_activity' AND ((scope_type = 'ecosystem' AND asset_id IS NULL AND pool_id IS NULL) OR (scope_type = 'pool' AND pool_id IS NOT NULL AND asset_id IS NULL))))`; `CHECK (status IN ('pending', 'claimed', 'completed', 'failed'))`; `CHECK (attempts >= 0 AND max_attempts >= 1 AND attempts <= max_attempts)`; `CHECK (lease_expires_at IS NULL OR claimed_at IS NULL OR lease_expires_at > claimed_at)`; `CHECK (failure_kind IS NULL OR failure_kind IN ('transient', 'permanent'))`; `CHECK (status <> 'completed' OR resulting_report_id IS NOT NULL)`; indexes: `ix_user_research_requests_user_created (user_id, created_at DESC)`, `ix_user_research_requests_user_quota (user_id, quota_date_utc)`, partial `ix_user_research_requests_claimable (next_retry_after, created_at) WHERE status = 'pending'`, partial `ix_user_research_requests_stale_lease (lease_expires_at) WHERE status = 'claimed'` | `SELECT, INSERT, UPDATE` (no `DELETE`; preserves quota & audit ledger) |

### 12.4 Alert Delivery, Idempotency & Append-Only Acknowledgement Model

- Alert matching runs deterministically against persisted `intelligence_events` for enabled `user_alert_rules` (rules with historical deliveries are soft-disabled via `is_enabled = false` rather than hard-deleted because `user_alert_deliveries` holds a composite `ON DELETE RESTRICT` FK).
- Delivery persistence uses `INSERT INTO user_alert_deliveries ... ON CONFLICT (rule_id, intelligence_event_id) DO NOTHING`, guaranteeing exact idempotency across pipeline retries.
- Subscriber acknowledgement **never updates** `user_alert_deliveries`; it inserts an immutable row into `user_alert_acknowledgements` (`ON CONFLICT (delivery_id) DO NOTHING`). Composite FKs enforce at the database layer that `(rule_id, user_id)` and `(delivery_id, user_id)` belong to the same subscriber. Read APIs `LEFT JOIN user_alert_acknowledgements` to expose `acknowledged_at`.

### 12.5 Research Request Submission Idempotency, Quota & Processing Reliability

- **Client-Idempotent Submission & Atomic UTC Daily Quota (`5` / subscriber / UTC day, configurable via `v2_subscriber_daily_research_quota`):**
  1. `POST /api/v1/workspace/research-requests` requires a non-empty `client_idempotency_key` (1–128 chars).
  2. Within a single transaction, it acquires `pg_advisory_xact_lock(hashtext('smip_research_quota:' || user_id::text))`.
  3. **Idempotency check first:** Look up `(user_id, client_idempotency_key)`. If an existing row is found, return it immediately **without consuming another daily quota slot**.
  4. **Quota check:** Count existing rows for `(user_id, CURRENT_DATE_UTC)`. If `>= quota`, reject with HTTP `429 Too Many Requests`.
  5. Otherwise insert `status = 'pending'` with deterministic `trigger_key = 'sub_req:' || id::text`.
- **Asynchronous Pipeline Processing (Zero New Queue/Scheduler):**
  - Executed inside the existing 15-minute `run_pipeline_once()` under `PIPELINE_ADVISORY_LOCK_KEY` (single active worker, bounded `max_subscriber_requests_per_cycle` budget sharing the global V2 Gemini ceiling of **3 calls per pipeline cycle** and **16 calls per UTC day** whenever hierarchical reporting is active, or V1 defaults of `2/cycle` and `6/day` otherwise, tracked atomically via `report_trigger_claims` under `REPORT_CLAIM_LOCK_KEY`).
  - **Lease model (no background lease renewal):** Each claim sets `lease_expires_at = NOW() + interval '15 minutes'`. Because bounded report generation completes in seconds (enforced by Gemini HTTP timeouts), leases are not renewed in background threads; if a worker crashes mid-flight, the next locked pipeline cycle recovers any expired lease (`status = 'claimed' AND lease_expires_at < NOW()`).
  - **Stale-claim recovery:** Before claiming new work, expired leases are checked: if `attempts < max_attempts`, transition back to `pending` with backoff `next_retry_after = NOW() + interval '15 minutes' * attempts`; if `attempts >= max_attempts`, transition to terminal `failed` (`failure_kind = 'transient'`, `error_message = 'stale_lease_exhausted'`).
  - **Deactivated-account handling:** Any `pending` request whose owner has `users.is_active = false` is transitioned directly to terminal `failed` (`failure_kind = 'permanent'`, `error_message = 'account_deactivated'`) without claiming or invoking Gemini.
  - **Atomic claim:** `UPDATE user_research_requests SET status = 'claimed', attempts = attempts + 1, claimed_at = NOW(), lease_expires_at = NOW() + interval '15 minutes', pipeline_run_id = :run_id WHERE id = (SELECT r.id FROM user_research_requests r JOIN users u ON u.id = r.user_id WHERE r.status = 'pending' AND u.is_active IS TRUE AND (r.next_retry_after IS NULL OR r.next_retry_after <= NOW()) ORDER BY r.created_at ASC FOR UPDATE OF r SKIP LOCKED LIMIT 1) RETURNING *`.
  - **Duplicate Gemini call & duplicate report prevention during recovery:** Before invoking Gemini on a claimed request, the worker queries `SELECT id FROM ai_reports WHERE trigger_key = :request_trigger_key LIMIT 1`. If an `AiReport` already exists (e.g., crash occurred after report commit but before request completion), the worker **skips Gemini completely** and links `resulting_report_id = existing.id`, `status = 'completed'`, `completed_at = NOW()`. Existing unique index `uq_ai_reports_trigger_key` enforces single-report uniqueness in PostgreSQL.
  - **Transient vs. permanent failures:** Transient provider/Gemini/network errors (`failure_kind = 'transient'`) requeue to `pending` with backoff `next_retry_after = NOW() + interval '15 minutes' * attempts` while `attempts < max_attempts`, else terminal `failed`. Invalid targets or deterministic validation failures (`failure_kind = 'permanent'`) transition immediately to terminal `failed` without further retries.

### 12.6 Server-Side Tenant Isolation & Authorization Matrix

- Every workspace repository method requires an explicit `owner_user_id: uuid.UUID` parameter and filters by `user_id = :owner_user_id` (or `owner_user_id = :owner_user_id` on `ai_reports`).
- Cross-tenant database integrity is doubly enforced by composite foreign keys on `user_alert_deliveries`, `user_alert_acknowledgements`, and `user_research_requests.resulting_report_id`.
- Cross-tenant lookups or mutations by UUID/slug return HTTP **`404 Not Found`** (`"Resource not found"`) identically to missing IDs, preventing existence probing across subscribers.
- State-changing endpoints (`POST`, `PATCH`, `DELETE`) enforce `require_authenticated_user`, `X-CSRF-Token`, and `Origin`/`Referer` allow-list validation.
- Public `/api/v1/editorial/*` and `/api/v1/reports` endpoints never return `visibility = 'private'` rows.

### 12.7 Sequenced V2.6 Checkpoints

| Checkpoint | Scope & Deliverables | Dependencies | Verification Criteria |
|---|---|---|---|
| **V2.6-C1: Schema, Users & Multi-User Wallet Auth** *(Implemented)* | Migration `0015_subscriber_workspace` (revoking pre-0015 sessions, `users` as sole role authority, composite tenant FKs, append-only alert tables, idempotent research request schema); `User` & workspace ORM models; multi-user wallet auth extending `backend/auth/service.py` & `deps.py`; bootstrap admin reconciliation; admin allowlist management (`/api/v1/admin/users`); updated `GET /api/v1/auth/session`. | `0014_sentiment_and_onchain`, V2.4 | `alembic upgrade` / `downgrade` / `upgrade` passes; `smip_app` grants & all append-only triggers intact; legacy sessions revoked & active sessions require `user_id`; role changes & deactivation take effect immediately; composite tenant FKs reject cross-tenant inserts; V2.4 admin auth & approval tests pass without regression. |
| **V2.6-C2: Watchlists, Personal Feed & Alert Rules** *(Implemented)* | Owner-scoped repositories & authenticated `/api/v1/workspace/*` APIs for watchlists, deduplicated personal intelligence feed, alert rules (with delete-or-soft-disable semantics), deterministic pipeline alert matching (`ON CONFLICT DO NOTHING` on `(rule_id, intelligence_event_id)`), append-only deliveries & acknowledgements, plus initial C2 `/my-intelligence` frontend workspace & multi-role wallet auth UI. | V2.6-C1 | Cross-tenant `404` isolation proven; idempotent `(rule_id, intelligence_event_id)` deliveries & `(delivery_id)` acknowledgements; `smip_app` cannot `UPDATE`/`DELETE` deliveries or acknowledgements; watchlists do not alter global ingestion priority; pipeline alert-matching failure isolation verified; frontend `typecheck`, focused `eslint`, and `next build` pass. |
| **V2.6-C3: Private Research Requests & Subscriber Review Desk** *(Implemented — Verified Telegram Destination Onboarding Deferred Pending Approval)* | Client-idempotent, atomic-quota `/api/v1/workspace/research-requests` + pipeline async processor (`FOR UPDATE SKIP LOCKED` claim/lease/backoff/recovery, deactivated-user fail-fast, pre-Gemini `trigger_key` dedup); owner-scoped Private Reports & Subscriber Review Desk (social draft edit, Telegram HTML preview, append-only `report_approvals` approve/request-changes/reject); `/my-intelligence` Research Requests & Private Reports tabs. Per-subscriber verified Telegram destination persistence & external publishing remain gated until a dedicated destination verification schema/workflow is approved. | V2.6-C2 | Repeated `client_idempotency_key` returns existing request without consuming quota; atomic 5/UTC-day quota enforced via `pg_advisory_xact_lock`; stale leases recover without duplicate Gemini calls; deactivated users' pending requests fail permanently without Gemini calls; private reports isolated from public endpoints & other subscribers (`404`); explicit owner approval recorded in `report_approvals` without auto-publishing; frontend `typecheck`, focused `eslint`, and `next build` pass. |
| **V2.6-C4: Frontend `/my-intelligence` Workspace & Auth UX** *(Implemented)* | Promoted `/my-intelligence` to active navigation; full Subscriber Intelligence Workspace (Personal Feed, Watchlist with `/markets/[mint]` & `/markets/pools/[address]` links, Alert Rules, Alert Deliveries & Acknowledgement, Research Requests with UTC daily quota, Private Reports reader with formatted numeric claims & Subscriber Review Desk, plus Admin-only Subscriber Allowlist tab); multi-role wallet auth control showing role badge, display label, and session expiry tooltip. | V2.6-C3 | `npm run typecheck`, focused `eslint`, and `npm run build` pass; unauthenticated users see login gate; subscribers see only their workspace; admins retain `/review` and Subscriber Allowlist access; shared `lib/format.ts` used throughout. |

---

## 13. V2.7 — Hardening & Production Readiness

> **Status:** V2.7-C1 through C4 Complete (Distributed PostgreSQL UNLOGGED rate limiting, bounded 6h housekeeping, security review & remediations, V2.6–V2.7 observability, verified backup/restore drill, user-level systemd templates, and updated V2 Operations Runbook)  
> **Depends On:** V2.5 & V2.6 (`0015_subscriber_workspace`)  
> **Infrastructure Constraint:** PostgreSQL 16 only; zero Redis, Celery, or external rate-limiting infrastructure.

### 13.1 V2.7-C1 Distributed PostgreSQL Rate Limiting (`0016_rate_limiting`)

- **Storage (`api_rate_limit_buckets`, PostgreSQL `UNLOGGED`):**
  - Columns: `bucket_key TEXT`, `window_start TIMESTAMPTZ`, `window_expires_at TIMESTAMPTZ`, `request_count INTEGER NOT NULL DEFAULT 1`, `updated_at TIMESTAMPTZ NOT NULL DEFAULT now()`.
  - Primary key `(bucket_key, window_start)` + index `ix_api_rate_limit_buckets_expires (window_expires_at)` for efficient C2 pruning.
  - Least-privilege grants: `GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE api_rate_limit_buckets TO smip_app`.
  - **Accepted limitation:** Because the table is `UNLOGGED` to avoid WAL overhead on high-frequency counters, an unclean PostgreSQL crash/restart resets active rate-limit buckets.
- **Fixed-window atomic algorithm:**
  - Single-statement atomic PostgreSQL upsert (`INSERT ... ON CONFLICT (bucket_key, window_start) DO UPDATE SET request_count = api_rate_limit_buckets.request_count + 1 ... RETURNING request_count`) executed in its own short committed transaction so auth rollbacks (`401`/`403`) never undo rate-limit increments and concurrent multi-worker requests share exact counters.
  - Privacy-preserving, offline-enumeration-resistant bucket keys derived via keyed `HMAC-SHA256(SMIP_AUTH_SESSION_SECRET, "smip-rl-v1:" || scope || ":" || identity)` — no raw wallet addresses, IPs, signatures, or tokens are persisted or logged.
- **Configurable defaults (`backend/config.py`, `.env.example`):**
  - `POST /api/v1/auth/challenge`: `10/min` per client IP (`SMIP_RATE_LIMIT_AUTH_CHALLENGE_IP_PER_MIN`), `5/min` per validated Base58 wallet (`SMIP_RATE_LIMIT_AUTH_CHALLENGE_WALLET_PER_MIN`).
  - `POST /api/v1/auth/verify`: `10/min` per client IP (`SMIP_RATE_LIMIT_AUTH_VERIFY_IP_PER_MIN`), `5/min` per validated Base58 wallet (`SMIP_RATE_LIMIT_AUTH_VERIFY_WALLET_PER_MIN`).
  - `POST/PATCH/DELETE /api/v1/workspace/*`: `60/min` per authenticated `user_id` (`SMIP_RATE_LIMIT_WORKSPACE_MUTATION_PER_MIN`).
  - `POST/PATCH/DELETE /api/v1/admin/*` (and admin report review/publish mutations): `60/min` per authenticated `user_id` (`SMIP_RATE_LIMIT_ADMIN_MUTATION_PER_MIN`), guarded against duplicate counting across chained dependencies.
  - Public `GET /api/v1/*`: `120/min` per client IP (`SMIP_RATE_LIMIT_PUBLIC_GET_PER_MIN`), explicitly excluding `/health` and non-public `/api/v1/{auth,workspace,admin}/*` routes.
- **Proxy trust & failure policy:**
  - Client IP defaults strictly to `request.client.host`; `X-Forwarded-For` is honored **only** when `SMIP_AUTH_TRUST_PROXY_HEADERS=true`, with strict `ipaddress` validation and safe fallback to `request.client.host` on malformed values.
  - Auth and authenticated mutation endpoints **fail closed** (HTTP `503`) if the PostgreSQL store is unavailable. Public read-only `GET /api/v1/*` uses `SMIP_RATE_LIMIT_PUBLIC_GET_FAILURE_MODE` (`fallback_memory` bounded emergency limiter by default so public reads are never silently unthrottled, or `fail_closed` for HTTP `503`).
  - Throttled responses return HTTP `429 Too Many Requests`, `Retry-After`, `Cache-Control: no-store`, and a generic JSON error body with zero internal bucket keys or counters exposed.
- **C1 operational clarifications:**
  - **Public GET exemptions & authenticated GET protections:** The `public_get:ip` middleware bucket intentionally exempts `/health` / `/api/v1/health*` (for liveness/readiness probes) and `/api/v1/{auth,workspace,admin}/*`. Authenticated `GET` endpoints under `/api/v1/workspace/*` and `/api/v1/admin/*` are protected by mandatory server-side PostgreSQL session lookup (`require_authenticated_user` / `require_admin_session`), owner-scoped repository filtering, and `Cache-Control: no-store`.
  - **Trusted-proxy deployment assumption:** `SMIP_AUTH_TRUST_PROXY_HEADERS=true` must only be enabled when FastAPI is deployed behind a trusted reverse proxy (e.g., Nginx/Caddy/ALB) that strips or overwrites untrusted client-supplied `X-Forwarded-For` and `X-Forwarded-Proto` headers before forwarding.
  - **Secret rotation & HMAC bucket identity:** Because bucket keys are derived via `HMAC-SHA256(SMIP_AUTH_SESSION_SECRET, ...)`, rotating `SMIP_AUTH_SESSION_SECRET` changes derived bucket identities and resets active in-flight fixed windows; old-key buckets expire naturally after 60 seconds and are pruned by V2.7-C2 housekeeping.

### 13.2 V2.7-C2 Bounded Auth & Operational Housekeeping

- **Scope & retention policies (`backend/pipeline/housekeeping.py`, strictly restricted to 3 operational tables):**
  - `admin_auth_challenges`: delete rows where `expires_at < NOW() - 24h` OR `(consumed_at IS NOT NULL AND consumed_at < NOW() - 24h)`. Unexpired, unconsumed challenges and challenges within the 24h window are never deleted.
  - `admin_auth_sessions`: delete rows where `expires_at < NOW() - 7d` OR `(revoked_at IS NOT NULL AND revoked_at < NOW() - 7d)` (preserving a 7-day forensic window; active unexpired sessions are never deleted).
  - `api_rate_limit_buckets`: delete expired fixed windows where `window_expires_at < NOW()` using `ix_api_rate_limit_buckets_expires`.
  - **Protected tables (never deleted or mutated):** `users`, `report_evidence`, `report_approvals`, `market_sentiment_snapshots`, `onchain_activity_snapshots`, `user_alert_deliveries`, `user_alert_acknowledgements`. Uses `smip_app`'s existing least-privilege `DELETE` grants from migrations `0013` and `0016` with zero schema or privilege changes.
- **Bounded execution & 6-hour cadence:**
  - Runs each table's `DELETE` in its own short committed transaction bounded to `DEFAULT_HOUSEKEEPING_BATCH_SIZE = 1000` rows (`ORDER BY <expiry> ASC LIMIT :batch_size`).
  - Integrated into `run_pipeline_once()` as Step 6.75 under `PIPELINE_ADVISORY_LOCK_KEY` on a **6-hour cadence** (`DEFAULT_HOUSEKEEPING_CADENCE = 6h`), evaluated from the latest `PipelineRun.metadata_json["v2_7_housekeeping"]` with `status == 'completed'` and `has_more == false`.
  - If a run is `partial` (`has_more=True`) or `failed`, the next 15-minute pipeline cycle automatically continues draining or retries without waiting 6 hours.
- **Failure isolation & telemetry:**
  - Exceptions are caught and isolated from ingestion, detection, reporting, and subscriber research (never flipping an otherwise healthy pipeline run to `failed`).
  - Persists `status`, `ran_at`, `challenges_deleted`, `sessions_deleted`, `rate_limit_buckets_deleted`, `batch_size`, `has_more`, `duration_ms`, `errors_count`, and `errors` in `PipelineRun.metadata_json["v2_7_housekeeping"]`.

### 13.3 V2.7-C3 Security Review, Observability & Performance Validation

- **Confirmed Security Findings & Remediations:**
  1. **Medium — Private Subscriber Report Isolation on Admin `/api/v1/reports/*` & Telegram Publishing (Fixed):** Previously, `list_ai_reports()`, `get_report_detail()`, `submit_report_for_review()`, `record_report_review_decision()`, and `begin_report_publication()` did not block `visibility='private'` rows when called by an authenticated administrator, creating a risk of listing, mutating, or publishing a subscriber's private report to the admin Telegram channel. Fixed at both repository (`exclude_private=True`, `allow_private=False` default, explicit `visibility == 'private'` block in `begin_report_publication`) and route layers; private subscriber reports are strictly accessible only via owner-scoped `/api/v1/workspace/reports/*`.
  2. **Low — Missing `Referrer-Policy` & `Content-Security-Policy` API Headers + Stale Docstrings (Fixed):** Added `Referrer-Policy: strict-origin-when-cross-origin` and `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'` in `backend/main.py` and removed obsolete V1 unauthenticated `TODO(security)` docstrings.
  3. **Low — Unlogged Rate-Limit Rejections (Fixed):** Added privacy-safe structured `WARNING` logs (`rate_limit_rejected scope=... retry_after_s=... fallback=...`) in `backend/api/rate_limit.py` without logging raw IPs, wallet addresses, user IDs, tokens, or bucket keys.
- **Observability Additions:**
  - Extended `backend/ingestion/monitoring.py` (`collect_operational_status` / `format_operational_report`) to report `shared_gemini_attempts_today_utc`, `subscriber_research_queue` (`pending`, `claimed`, `stale_leases`), and latest `housekeeping` (`status`, `ran_at`, `deleted`).
  - Extended `backend/scripts/preflight.py` to report non-secret `wallet_auth`, `rate_limiting`, and `shared_gemini_budget` readiness.
- **Targeted Performance Validation (`EXPLAIN (ANALYZE, BUFFERS)` on local PostgreSQL 16 live dataset):**
  - `public_reports_list`: `1.204 ms` | `private_reports_owner`: `0.067 ms` (`ix_ai_reports_owner_generated`) | `workspace_feed_events`: `0.078 ms` (`ix_intelligence_events_detected_at`) | `claim_pending_research`: `0.146 ms` (`ix_user_research_requests_claimable`) | `rate_limit_expiry_scan`: `0.031 ms` (`ix_api_rate_limit_buckets_expires`) | `daily_gemini_attempts`: `0.336 ms` (`ix_report_trigger_claims_last_attempt`). No N+1 queries or missing critical indexes found; no speculative indexes added.
- **Remaining Accepted Risks / Deferred Items:**
  - Per-subscriber verified Telegram destination onboarding remains deferred pending dedicated destination-verification schema/workflow approval.
  - `UNLOGGED` rate-limit buckets reset on unclean PostgreSQL crash (accepted limitation).
  - Pre-existing V1 offline unit tests in `test_report_approvals.py` and multi-login `test_telegram_publishing.py` construct pre-V2.6 `AdminSessionContext` without `user_id`/`role` or reuse the same admin wallet 6× in 1s (test-fixture updates only; no production defect).

### 13.4 V2.7-C4 Backup, Restore & Deployment Operations

- **Backup procedure (`backend/scripts/backup_db.py`):**
  - Uses PostgreSQL custom format (`pg_dump --format=custom --compress=6 --no-owner`), supporting both native `pg_dump` and Docker Compose (`--docker-container smip-postgres`).
  - Output convention: `backups/postgres/smip_<dbname>_<YYYYMMDDTHHMMSSZ>.dump` + `.dump.sha256` inside a `chmod 0700` directory with `chmod 0600` files (`/backups` gitignored).
  - Enforces minimum free disk space (`256 MB` default), verifies archive TOC via `pg_restore --list` before atomic rename, and prunes older backups (`retention_days=14`, `keep_min=3`) **only after** a verified new backup succeeds.
- **Restore procedure & live drill validation (`backend/scripts/restore_db.py`):**
  - Requires explicit `--backup-file`, `--target-db`, and matching `--confirm-target`; refuses to restore over the primary database unless `--allow-primary-restore` is also passed.
  - Verified live restore drill on `2026-12-14` (`backups/postgres/smip_smip_20261214T135841Z.dump`, 2,767,523 bytes, 329 TOC entries) into isolated database `smip_restore_drill_v27`: SHA-256 verified, `alembic_version = 0016_rate_limiting`, `19/19` critical V2 tables present, `6` user triggers active, `smip_app` read-only query succeeded (`public_published_reports=13`), and disposable drill DB dropped cleanly afterward.
- **Deployment templates & Operations Runbook:**
  - Review-first user-level systemd templates (no root/sudo required, not auto-installed) added under `deploy/systemd/user/`: `smip-api.service`, `smip-pipeline.service`, `smip-pipeline.timer`, `smip-backup.service`, `smip-backup.timer`.
  - Complete V2 operations runbook updated in `docs/OPERATIONS.md`.
- **Recovery limitations & manual production setup still required:**
  - Backups contain sensitive subscriber and operational data; operators must provision encrypted at-rest storage and protected off-site backup replication before public production launch.
  - TLS termination reverse proxy (Nginx/Caddy) with `SMIP_AUTH_TRUST_PROXY_HEADERS=true`, user-level systemd installation (`~/.config/systemd/user/` + `loginctl enable-linger`), and per-subscriber verified Telegram destination onboarding (deferred) remain manual/post-V2.7 steps.
