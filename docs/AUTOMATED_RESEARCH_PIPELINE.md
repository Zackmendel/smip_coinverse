# SMIP Phase 5 — Automated Research Pipeline Architecture

> **Status:** Architecture Assessment & Proposal (No code, migrations, or dependencies modified).
> **Guiding Principle:** Data first, deterministic intelligence second, AI draft synthesis third, human review & explicit publishing fourth.

---

## 1. Current Architecture and Workflow

SMIP currently operates as a set of **manually invoked Python CLI scripts** sharing a single PostgreSQL 16 database (`smip_app` least-privilege runtime role, 17 tables across migrations `0001`–`0006`), exposed to the Next.js 16 frontend via FastAPI (`backend/main.py`).

### Existing Pipeline Components

| Stage | Entry Point | Core Service / Modules | Persistence |
|---|---|---|---|
| **1. Data Ingestion** | `backend/scripts/ingest.py` (`--job seed\|supply\|market\|pools\|pool_details\|news\|holders\|all`) | `backend/ingestion/runner.py` (`run_ingestion_job`), `backend/ingestion/jobs/` (`JOB_REGISTRY`, `ALL_JOBS_ORDER`), `backend/ingestion/context.py`, `backend/ingestion/rate_limit.py`, `backend/providers/{coingecko,onchain,solana_rpc}.py` | `ingestion_runs`, `raw_api_responses` (append-only, committed before normalized writes), and 6 normalized observation tables (`token_market_snapshots`, `pool_snapshots`, `ohlcv_candles`, `pool_trades`, `token_holder_snapshots`, `news_items`) linked via `raw_api_response_id`. |
| **2. Operational Monitoring** | `backend/scripts/monitor.py` | `backend/ingestion/monitoring.py` (`collect_operational_status`, `DEFAULT_FRESHNESS_SLA_MINUTES`) | Read-only SQL over PostgreSQL; returns non-zero exit code if `unlinked_normalized_rows > 0` or any `ingestion_runs` row is stuck in `running`. |
| **3. Deterministic Intelligence** | `backend/scripts/detect_intelligence.py` | `backend/intelligence/engine.py` (`run_intelligence_detection`), `backend/intelligence/thresholds.py` (`IntelligenceThresholds`), `backend/intelligence/detectors/` | `intelligence_events` (idempotent via unique `dedupe_key`; never overwrites original evidence). |
| **4. AI Research Drafting** | `backend/scripts/generate_report.py` (`--scope market\|asset\|pool`) | `backend/reporting/evidence_selector.py` (`select_evidence_package`), `backend/reporting/gemini_client.py` (`GeminiReportClient`, default `gemini-3.8-flash`), `backend/reporting/service.py` (`generate_and_persist_report`), `backend/reporting/schemas.py` | `ai_reports` (always created as `status='draft'`) + append-only `report_evidence`. |
| **5. Human Review & Telegram Publishing** | FastAPI `/api/v1/reports/*` + Frontend `/review` & `/reports/[id]` | `backend/repositories/reports.py`, `backend/publishing/{telegram,service}.py` | Append-only `report_approvals` + destination-scoped `report_publications` (`channel`, `private_chat`). |

### Current Historical Data & Coverage Assessment

Based on the live operational snapshot (`backend/scripts/monitor.py`) and detector run (`backend/scripts/detect_intelligence.py`):

- **Tracked Watchlist (`database/seeds/watchlist.json`):** 2 verified assets (`SOL` via WSOL mint `So11111111111111111111111111111111111111112` and `USDC`) and 1 verified pool (Raydium `SOL / USDC`).
- **Accumulated History (from manual runs):** `token_market_snapshots` = 6 rows (~3 per asset), `pool_snapshots` = 3 rows, `ohlcv_candles` = 97 hourly candles, `pool_trades` = 300 rows, `token_holder_snapshots` = 20 rows, `news_items` = 20 rows.
- **Detector Readiness vs. Baseline Gaps:**
  - **Currently skipped due to shallow history:**
    - `aggregated_price_movement` (`1h`, `24h`, `7d`, rolling volatility): requires snapshots matching `1h`/`24h`/`7d` horizons (±15m tolerance) and `>= 7` snapshots (`>= 6` log returns) for volatility. Needs continuous ~15m–30m ingestion for at least 24 hours (7 days for 7d returns).
    - `liquidity_shift`: compares consecutive same-pool snapshots within `86400s` (`>= $50k` and `>= 15%`). Needs continuous periodic `pools` snapshots.
    - `orderflow_imbalance`: requires `>= 20` trades and `>= $25,000` volume in the last `3600s`. Needs hourly `pool_details` trade ingestion to keep the 1h window fresh.
    - `pool_concentration`: explicitly deferred until multi-pool coverage per asset and per-side reserve USD breakdown exist.
  - **Currently evaluable once fresh:** `price_dislocation` (requires pool + market observations within `600s` skew), `pool_volume_spike` (requires `>= 24` hourly candles; 97 already exist once kept fresh), `anomalous_trade` (`>= 20` baseline trades), and `unclassified_holder_concentration` (strictly account/unclassified, never wallet-owner).

---

## 2. Identified Automation Gaps

| Area | Current State | Gap to Close in Phase 5 |
|---|---|---|
| **A. Scheduled Ingestion** | Manual CLI (`--cycles` capped at 10). No cadence separation between fast-moving market data and slow-moving supply/holder data. | Tiered recurring schedule (frequent market/pool snapshots, hourly pool OHLCV/trades & news, low-frequency supply/holders, on-demand seed). |
| **B. Post-Ingestion Detection** | `detect_intelligence.py` runs independently of `ingest.py`; can run against stale or half-ingested data. | Chain deterministic detection automatically after successful/fresh ingestion cycles; return newly created event IDs (not just counts) so downstream triggers know what is new. |
| **C. Automated Draft Reports** | `generate_report.py` is 100% manual per scope; no scheduled digests or event-triggered drafting. | Support scheduled `market` / watchlist `asset` draft reports AND event-triggered drafts for high-significance newly detected events — strictly as `draft`. |
| **D. Overlap & Crash Recovery** | `ingestion_runs` records `running` rows, but nothing prevents two overlapping processes from running the same job or marks orphaned `running` rows after a `SIGKILL`/crash. | PostgreSQL advisory locks per job/stage + stale-`running` run recovery at startup. |
| **E. Report Deduplication & Cost Guardrails** | Running `generate_report.py` twice creates two separate Gemini calls and two `ai_reports` drafts. | Deterministic `trigger_key` deduplication, per-scope cooldown windows, freshness/evidence pre-checks *before* calling Gemini, and hard per-run/daily Gemini report budgets. |
| **F. Pipeline Observability** | `ingestion_runs` tracks ingestion only; no run log for detection or automated report orchestration. | Lightweight `pipeline_runs` (or structured stage log) in PostgreSQL so operators can inspect scheduler health via CLI and future API. |

### Recommended Ingestion Cadence Classification

| Job (`JOB_REGISTRY`) | Provider & Cost Profile | Recommended Cadence | Rationale |
|---|---|---|---|
| `market` | CoinGecko (`get_coin_markets` / fallback) — 1–2 calls | **Every 15 minutes** | Satisfies 60m SLA, `price_dislocation` (`600s` skew when paired with `pools`), and `price_horizon_tolerance_seconds = 900s` (±15m) for 1h/24h/7d returns. |
| `pools` | GeckoTerminal multi-pool — 1 call | **Every 15 minutes** (paired immediately after `market`) | Keeps `pool_snapshots` within 60m SLA and synchronized within `600s` of `market` snapshots for dislocation detection. |
| `pool_details` | GeckoTerminal bundle (3 internal HTTP calls/pool, sequential) | **Every 60 minutes** | Matches `ohlcv_candles` and `pool_trades` 120m SLA without excessive Onchain credit burn. |
| `news` | CoinGecko `/news` — 1 call | **Every 60 minutes** | Sufficient for editorial context; avoids redundant polling. |
| `supply` | Solana RPC `getTokenSupply` — 1 call/asset | **Every 6 hours** | SPL supply changes slowly; preserves Solana RPC quota. |
| `holders` | GeckoTerminal `top_holders` — 1 call/asset | **Every 6 hours** (or on-demand) | Matches 360m SLA; remains unclassified/account-level only. |
| `seed` | Local `watchlist.json` (0 external calls) | **Startup / on-demand** | Only needed when watchlist changes or bootstrapping a fresh DB. |

---

## 3. Recommended Scheduling Architecture and Rationale

### Comparison of Pragmatic Options (No Celery, Redis, Kafka, DuckDB, or Parquet)

| Option | How It Works | Pros | Cons | Verdict |
|---|---|---|---|---|
| **1. FastAPI In-Process Background Tasks** (`asyncio` loop inside `uvicorn`) | Run scheduler inside `backend/main.py` lifespan. | Single process in local dev. | Couples web serving to background jobs; breaks if `uvicorn --workers > 1` or `--reload` runs; restarts interrupt jobs; mixes API latency with ingestion/Gemini I/O. | **Reject** |
| **2. Pure OS Cron / `systemd` Timers / Cloud Cron** calling CLI commands | External scheduler invokes `uv run python -m backend.scripts.run_pipeline --stage ...` on schedule. | Zero long-lived Python scheduler process; native crash isolation; maps 1:1 to Cloud Run Jobs / GitHub Actions / Render Cron / `systemd`. | Requires OS-specific setup for local dev (cron/systemd config outside repo); harder to test end-to-end locally with one command. | **Strong for production deployment** |
| **3. Dedicated Lightweight Python Worker Process + CLI Entry Points** | A single small `backend/pipeline/` orchestrator exposing **both** one-shot CLI execution (`--once --stage ...`) **and** a lightweight `asyncio` loop (`--daemon`) using PostgreSQL advisory locks. | **Zero new infrastructure** (optional zero new dependencies using stdlib `asyncio`, or optional lightweight `apscheduler`); identical code runs locally via one command (`--daemon`) AND in production via OS cron / systemd / Cloud Run Jobs (`--once`). Completely decoupled from FastAPI. | One extra local terminal/container when running `--daemon`. | **Recommended** |

### Recommendation

Adopt **Option 3 (Hybrid One-Shot CLI + Optional Lightweight Worker Loop backed by PostgreSQL Advisory Locks)**:

1. **Core logic lives in `backend/pipeline/`** as composable async functions (`run_ingestion_cycle`, `run_detection_stage`, `run_scheduled_reporting`, `run_event_triggered_reporting`), strictly reusing existing `run_ingestion_job`, `run_intelligence_detection`, `select_evidence_package`, and `generate_and_persist_report`.
2. **One-shot CLI (`backend/scripts/run_pipeline.py --stage <stage>`)** executes a single bounded cycle and exits with a deterministic status code — ideal for `systemd` timers, Linux `cron`, Docker Compose, or Cloud Run Jobs.
3. **Optional local worker mode (`--daemon`)** runs a simple stdlib `asyncio` tick loop (checking due cadences every 60s) with graceful `SIGINT`/`SIGTERM` shutdown — zero new third-party dependencies required.
4. **PostgreSQL advisory locks (`pg_try_advisory_lock`)** prevent overlapping runs whether triggered by `--daemon`, OS cron, or a manual operator CLI invocation.

---

## 4. Proposed Execution Sequence

```mermaid
flowchart TD
    Trigger["Scheduler Tick (Local --daemon or OS/Cloud Cron)"] --> Lock["Acquire PostgreSQL Advisory Lock"]
    Lock -->|Locked by another run| SkipOverlap["Log Overlap & Exit Cleanly"]
    Lock -->|Acquired| Reap["Reap Stale 'running' IngestionRuns (>30m)"]
    Reap --> Ingest["Stage 1: Tiered Ingestion Jobs<br/>(market + pools every 15m; pool_details + news 60m; supply + holders 6h)"]
    Ingest --> RawDB[("PostgreSQL:<br/>ingestion_runs + raw_api_responses<br/>+ normalized observation tables")]
    RawDB --> FreshGate{"Stage 1b: Freshness & Completeness Gate<br/>(Core tables fresh & >=1 succeeded?)"}
    FreshGate -->|All Failed / Stale| RecordFail["Record Pipeline Warning & Stop<br/>(Skip Detection & Gemini)"]
    FreshGate -->|Healthy| Detect["Stage 2: Deterministic Intelligence Engine<br/>(run_intelligence_detection)"]
    Detect --> EventsDB[("PostgreSQL:<br/>intelligence_events<br/>(dedupe_key idempotent)")]
    EventsDB --> ReportGate{"Stage 3: Report Eligibility & Budget Gate<br/>(Schedule due OR eligible new event?<br/>Cooldown clear? Daily cap < max?<br/>Evidence fresh & sufficient?)"}
    ReportGate -->|Not Eligible / Budget Exhausted| Done["Record Pipeline Run & Release Lock"]
    ReportGate -->|Eligible| Gemini["Stage 4: AI Draft Generation<br/>(select_evidence_package -> gemini-3.8-flash<br/>-> numeric & temporal validation)"]
    Gemini --> DraftDB[("PostgreSQL:<br/>ai_reports (status='draft')<br/>+ immutable report_evidence")]
    DraftDB --> ReviewDesk["Human Review Desk (/review)<br/>Manual Approve -> Explicit Telegram Publish"]
    DraftDB --> Done
```

### Stage Ordering Invariants

1. **`market` and `pools` execute sequentially in the same 15-minute window** so `token_market_snapshots.observed_at` and `pool_snapshots.observed_at` stay within `dislocation_max_skew_seconds` (600s).
2. **Intelligence detection runs only after ingestion completes** (and only if at least one relevant observation table was updated or is within SLA).
3. **Automated report generation runs only after intelligence detection** so newly created `intelligence_events` are persisted and selectable by `select_evidence_package()`.
4. **Pipeline always terminates at `ai_reports.status = 'draft'`.** Automated code has **no reference** to `approve_report`, `record_report_review_decision`, or `publish_report_to_telegram`.

---

## 5. Scheduled and Event-Triggered Report Workflows

### A. Scheduled Reports

- **Market Digest (`scope="market"`):** Recommended cadence **1–2 times per day** (e.g., `08:00 UTC` and/or `20:00 UTC`).
  - Deterministic `trigger_key`: `scheduled:market:{YYYY-MM-DD}:{slot}` (e.g., `scheduled:market:2026-12-11:08`).
- **Watchlist Asset Reports (`scope="asset"`):** Recommended cadence **1 time per day** per configured watchlist asset (initially SOL; optionally USDC or configurable via `watchlist.json` flag `auto_report: true`).
  - Deterministic `trigger_key`: `scheduled:asset:{mint_address}:{YYYY-MM-DD}`.
- **Pool Reports (`scope="pool"`):** On-demand or event-triggered only initially (avoids redundant Gemini spend while only 1 pool is tracked).

### B. Event-Triggered Reports

- **Trigger source:** Newly inserted `intelligence_events` from the current detection cycle (requires `run_intelligence_detection()` to return `created_event_ids: tuple[uuid.UUID, ...]`, a small additive field on `IntelligenceRunSummary`).
- **Severity eligibility:**
  - `critical`: **Eligible** for automated draft generation.
  - `warning`: **Configurable** (default: eligible only for high-signal types such as `price_dislocation`, `liquidity_shift`, `pool_volume_spike`; `info` events **never** trigger AI reports).
- **Scope mapping:**
  - Event with `pool_id` (e.g., `liquidity_shift`, `pool_volume_spike`, `orderflow_imbalance`, `anomalous_trade`) → `scope="pool"`.
  - Event with `asset_id` and no `pool_id` (e.g., `aggregated_price_move_*`, `aggregated_volatility_spike`) → `scope="asset"`.
  - `price_dislocation` (has both `asset_id` and `pool_id`) → `scope="pool"` (or `asset`, configurable; pick one deterministically to avoid generating two reports for one event).
- **Deterministic `trigger_key`:** `event:{event_id}` — guarantees an intelligence event can **never** generate more than one draft report.

### C. Minimum Evidence & Freshness Gate (Pre-Gemini)

Before invoking `GeminiReportClient.generate_report()`:
1. Run `select_evidence_package(session, ...)` deterministically (zero Gemini cost).
2. **Abort automated generation** (log skip reason, spend 0 tokens) if:
   - `len(package.items) < 2` (insufficient evidence), OR
   - `package.report_freshness == "historical_stale"` (unless an explicit operator flag `--allow-stale` is passed manually — automated pipelines must never spend Gemini credits drafting stale reports!).
3. Existing `validate_report_against_evidence()` (exact half-ULP numeric tolerances, `EVIDENCE_FIELD_UNITS`, `as_of` window validation, confidence caps) remains 100% enforced.

### D. Human Governance Boundary (Non-Negotiable)

Automated reporting **never**:
- Calls `submit_report_for_review`, `record_report_review_decision`, or `publish_report_to_telegram`.
- Sets `ai_reports.status` to anything other than `'draft'`.
- Modifies `report_evidence`, `report_approvals`, or `report_publications`.

---

## 6. Database Changes Assessment

### What Existing Tables Already Handle

- `ingestion_runs` & `raw_api_responses` — already track per-job run status, records written, errors, and full raw-response provenance.
- `intelligence_events.dedupe_key` (`UNIQUE`) — already prevents duplicate intelligence events across repeated detection runs.
- `ai_reports`, `report_evidence`, `report_approvals`, `report_publications` — already enforce draft creation, append-only evidence/approvals, and destination-scoped Telegram publishing.

### Minimal Required Schema Addition (Proposed Migration `0007_pipeline_automation`)

To guarantee **database-level idempotency for automated reports** and **pipeline observability** without external queues:

1. **Add nullable unique `trigger_key TEXT` and `trigger_source TEXT` columns to `ai_reports`** (with partial unique index `uq_ai_reports_trigger_key ON ai_reports(trigger_key) WHERE trigger_key IS NOT NULL`):
   - `trigger_source CHECK (trigger_source IN ('manual', 'scheduled', 'event'))` (default `'manual'` so all existing reports remain valid).
   - `trigger_key`: `NULL` for manual CLI reports; deterministic key (`scheduled:...` or `event:{uuid}`) for automated reports.
   - Guarantees at the PostgreSQL level that even under race conditions or restarts, the same scheduled slot or intelligence event can **never** produce duplicate AI reports.
2. **Add `pipeline_runs` table** (lightweight operational log for multi-stage cycles):
   - `id UUID PK`, `stage TEXT NOT NULL`, `status TEXT CHECK (status IN ('running', 'success', 'partial', 'failed', 'skipped_locked'))`, `started_at TIMESTAMPTZ`, `finished_at TIMESTAMPTZ`, `summary_json JSONB`, `error_message TEXT`.
   - Allows operators and monitoring CLIs to inspect automated pipeline health, skipped triggers, and daily Gemini report counts directly from PostgreSQL.

*(Note: `smip_app` receives `SELECT, INSERT, UPDATE` on `pipeline_runs` and the new nullable columns on `ai_reports`; no changes to append-only triggers on `report_evidence` or `report_approvals`.)*

---

## 7. Failure Handling and Idempotency Strategy

| Failure Mode | Mitigation Strategy |
|---|---|
| **Overlapping job executions** | Acquire non-blocking PostgreSQL session advisory lock (`SELECT pg_try_advisory_lock(hashtext('smip:pipeline:' || :stage))`) at cycle start. If already held, log `skipped_locked` and exit `0` cleanly. Lock releases automatically if the process crashes. |
| **Process crash leaving `ingestion_runs` stuck in `running`** | Startup reaper marks any `ingestion_runs` (or `pipeline_runs`) row in `status='running'` older than a configurable stale threshold (e.g., `30 minutes`) as `failed` with `"Marked failed by startup reaper: process terminated unexpectedly"`. |
| **Provider rate limits (HTTP 429) & transient outages** | Reuse existing `backend/providers/http.py` backoff + `backend/ingestion/rate_limit.py` pacing. Individual job failures mark that job `partial`/`failed` without crashing the worker loop; `raw_api_responses` remains preserved. |
| **Incomplete or stale ingestion data** | Detection stage checks table freshness (`collect_operational_status()`) and skips stale/failed datasets; report stage runs `select_evidence_package()` first and aborts before calling Gemini if `report_freshness == 'historical_stale'`. |
| **Duplicate intelligence events** | Existing `intelligence_events.dedupe_key` (`ON CONFLICT DO NOTHING`) guarantees idempotency. |
| **Duplicate automated reports** | Pre-check `trigger_key` + cooldown query in PostgreSQL *before* calling Gemini, backed by `uq_ai_reports_trigger_key` unique index. |
| **Gemini validation failure or API error** | Reject invalid output (existing `ReportValidationError`), record failure in `pipeline_runs`, do **not** retry blindly in a tight loop, and do **not** fall back to a different model. |
| **Graceful shutdown (`SIGINT`/`SIGTERM`)** | Worker catches signal, sets `stop_event`, finishes the currently active stage cleanly, closes HTTP clients and DB pool, releases advisory locks, and exits `0`. |

---

## 8. Gemini Cost-Control Strategy

All automated drafting uses the existing configured production model (`GEMINI_MODEL`, default `gemini-3.8-flash`) with **no automatic model switching or fallback**.

| Control | Recommended Default | Purpose |
|---|---|---|
| **Daily automated report cap** | `MAX_AUTOMATED_REPORTS_PER_DAY = 6` | Hard ceiling queried from `ai_reports` (`trigger_source IN ('scheduled', 'event')` in trailing 24h) before calling Gemini. |
| **Per-run report cap** | `MAX_REPORTS_PER_CYCLE = 2` | Prevents a burst of correlated market anomalies from spawning a storm of simultaneous Gemini calls in a single cycle. |
| **Per-scope cooldown** | `MARKET_REPORT_COOLDOWN_HOURS = 6`<br>`ASSET_REPORT_COOLDOWN_HOURS = 4`<br>`POOL_REPORT_COOLDOWN_HOURS = 4` | Prevents repeated reports on the same asset/pool during sustained volatility. |
| **Event severity gate** | `critical` always eligible; `warning` restricted to allow-listed detector types; `info` excluded | Ensures Gemini is only invoked for material anomalies, not routine noise. |
| **Duplicate suppression** | `trigger_key` unique index (`scheduled:...` / `event:{id}`) | Guarantees an event or scheduled slot never triggers twice. |
| **Pre-Gemini freshness abort** | Skip automated drafting when `report_freshness == 'historical_stale'` | Prevents paying for low-confidence stale reports when ingestion is down. |
| **Scheduled frequency** | 1×/day market digest + 1×/day SOL asset digest (≈2 scheduled reports/day; ≈60/month + bounded event triggers) | Predictable, low monthly Gemini spend while accumulating high-value drafts. |

---

## 9. Testing and Verification Plan

All automated tests run **without** live provider calls, paid Gemini calls, or real Telegram messages:

1. **Offline Unit Tests (`backend/tests/test_pipeline.py`):**
   - Cadence planner (verifies which jobs are due at 15m, 60m, 6h ticks).
   - Report eligibility & cost-control policy (daily cap, per-run cap, cooldown window, severity allow-list, stale-evidence abort before Gemini is called).
   - Deterministic `trigger_key` generation for scheduled slots and event IDs.
   - Graceful shutdown signal handling (`stop_event` halts loop between stages).
2. **PostgreSQL Integration Tests (`@pytest.mark.integration`):**
   - Migration `0007_pipeline_automation` upgrade and downgrade verification.
   - Advisory lock overlap prevention across two independent PostgreSQL connections (second invocation returns `skipped_locked` without executing jobs).
   - Stale-`running` reaper recovers orphaned `ingestion_runs` rows.
   - End-to-end mocked pipeline cycle: mocked ingestion → real deterministic intelligence detection → mocked Gemini draft creation → verifies `status='draft'`, `trigger_key` uniqueness on rerun (0 second Gemini calls!), `0` rows in `report_approvals`, and `0` rows in `report_publications`.
3. **Operational Verification (Post-Implementation):**
   - Run one bounded manual cycle (`uv run python -m backend.scripts.run_pipeline --once --stage ingest-detect`) and inspect `uv run python -m backend.scripts.monitor` to verify freshness, 0 unlinked rows, and 0 stuck runs.

---

## 10. Sequenced Implementation Milestones

### Milestone 5.1 — Migration `0007`, Advisory Locking & Ingestion/Detection Orchestrator
- **Goal:** Safe, lock-protected, repeatable `ingest → detect` pipeline with crash recovery and `created_event_ids` return.
- **Existing modules reused:** `backend/ingestion/runner.py`, `backend/ingestion/jobs/`, `backend/ingestion/context.py`, `backend/ingestion/monitoring.py`, `backend/intelligence/engine.py`, `backend/repositories/provenance.py`.
- **Small additive changes:** Return `created_event_ids` on `IntelligenceRunSummary` in `backend/intelligence/types.py` / `engine.py`; add migration `database/migrations/versions/0007_pipeline_automation.py` (`pipeline_runs` + `ai_reports.trigger_key`/`trigger_source`).
- **New modules:**
  - `backend/pipeline/locks.py` (PostgreSQL advisory lock context manager + stale-run reaper)
  - `backend/pipeline/orchestrator.py` (staged `ingest` → freshness check → `detect`)
  - `backend/scripts/run_pipeline.py` (`--once` CLI entry point)

### Milestone 5.2 — Automated Draft Reporting & Cost-Control Policy
- **Goal:** Scheduled and event-triggered draft generation gated by freshness, cooldowns, `trigger_key` idempotency, and per-run/daily Gemini caps.
- **Existing modules reused:** `backend/reporting/evidence_selector.py`, `backend/reporting/service.py`, `backend/reporting/gemini_client.py`, `backend/repositories/reports.py`, `backend/config.py`.
- **New modules:**
  - `backend/pipeline/policy.py` (centralized `PipelinePolicy` dataclass: cadences, cooldowns, daily/per-run report limits, severity eligibility)
  - `backend/pipeline/reporting_stage.py` (scheduled + event-triggered draft selector and guarded executor)

### Milestone 5.3 — Lightweight Local Worker Loop & Operational Visibility
- **Goal:** Add `--daemon` mode with graceful `SIGINT`/`SIGTERM` shutdown and expose read-only pipeline health in `backend/scripts/monitor.py` (and optionally a read-only `GET /api/v1/pipeline/status` endpoint later).
- **Existing modules reused:** `backend/pipeline/orchestrator.py`, `backend/ingestion/monitoring.py`, `backend/scripts/monitor.py`.
- **New modules:**
  - `backend/pipeline/worker.py` (stdlib `asyncio` scheduler loop with cadence tracking and clean shutdown)

### Milestone 5.4 — Controlled Historical Accumulation & Watchlist Expansion (Optional Follow-On)
- **Goal:** Run the automated `ingest → detect` worker continuously for 24–72 hours to build real baselines for `aggregated_price_movement`, `liquidity_shift`, and `orderflow_imbalance`, then verify and add additional Solana watchlist assets (e.g., JUP, RAY, BONK, WIF) using the existing declarative `database/seeds/watchlist.json`.
