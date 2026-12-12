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
| `0014_sentiment_and_onchain_metrics` | V2.5 | Add `market_sentiment_snapshots` table (composite score, classification, observation window, contributing indicators JSONB, completeness, methodology version) and `onchain_activity_snapshots` table (explicitly separating `activity_scope IN ('dex_aggregate', 'network')` with coverage metadata). *(Planned)* |
| `0015_subscriber_workspace` | V2.6 | Extend the V2.4 wallet-authentication foundation with multi-user/subscriber authorization, `user_watchlists`, `user_alert_rules`, `user_research_requests`, and `owner_user_id` scoping on private `ai_reports`, subject to actual future schema requirements. *(Planned)* |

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
| **V2.7** | Hardening & Production Readiness | V2.5, V2.6 | End-to-end pipeline, idempotency & performance tests; security review; API & auth rate limiting; expired challenge/session row cleanup; backup/restore drill; updated `docs/OPERATIONS.md` & `deploy/systemd/` *(Planned)* | Reliable scheduled ingestion & reporting; 100% evidence-backed published reports; rate-limited public/auth endpoints; responsive public pages; verified recovery |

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
5. **Remaining Security & Operational Hardening (`TODO(security)` — NOT YET IMPLEMENTED):**
   - **API & authentication rate limiting:** Per-IP/wallet rate limiting on `POST /api/v1/auth/challenge`, `POST /api/v1/auth/verify`, and public read endpoints has **not yet been implemented** and **must** be completed before public internet production exposure (scheduled for V2.7).
   - **Expired challenge/session row cleanup:** Expired `admin_auth_challenges` and expired/revoked `admin_auth_sessions` rows are safely ignored by query predicates, but periodic automated pruning of historical rows has **not yet been implemented** and is tracked as a V2.7 operational hardening task.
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

> **Next Step:** Stop here for V2.0 checkpoint review. Once approved, proceed to **V2.1 — Ecosystem-Wide Pool Discovery and Coverage**.
