# SMIP — Solana Market Intelligence Protocol

**Track:** CoinGecko × Superteam Hackathon — Analytics Track  
**Live Application:** [https://smip.duckdns.org](https://smip.duckdns.org)  
**Repository:** [https://github.com/Zackmendel/smip_coinverse](https://github.com/Zackmendel/smip_coinverse)  
**Demo Video:** [Watch Project Demonstration (YouTube)](https://youtu.be/gbETAeOrF_Y?si=qaULwjCyX6vmivoT)

SMIP is a data-first Solana market intelligence and editorial research platform. It ingests cross-venue market data from CoinGecko, Solana DEX pool activity from CoinGecko Onchain / GeckoTerminal, and network/supply telemetry from Solana JSON-RPC into PostgreSQL, runs deterministic anomaly detection and sentiment scoring, and publishes evidence-validated research editions through a newspaper-style broadsheet interface (*The SMIP Dispatch*).

---

## 1. Problem and Solution

### The Problem
- **Fragmented Solana surveillance:** Token prices, DEX pool liquidity/volume, SPL token supply, and network throughput live across separate APIs with inconsistent freshness and precision.
- **Unreliable AI market commentary:** LLM-only crypto bots routinely invent figures, conflate DEX pool volume with ecosystem-wide totals, or omit data freshness and coverage limitations.

### The Solution
- **Deterministic data & intelligence layer:** Scheduled ingestion jobs normalize CoinGecko, GeckoTerminal, and Solana RPC data into PostgreSQL 16 (`NUMERIC` precision) and run rule-based detectors with significance scoring and event-group deduplication.
- **Evidence-validated editorial reporting:** Gemini synthesizes hierarchical research editions (`daily_brief`, `market_update_6h`, and secondary briefs) strictly from persisted PostgreSQL evidence IDs. A deterministic numeric validator verifies every claim before publication and automatically withholds failing reports.
- **Editorial publication experience:** Rather than another noisy KPI dashboard, SMIP presents verified intelligence in a broadsheet layout with archival light/dark themes, collapsible navigation, explicit freshness indicators, and honest coverage disclosures.

---

## 2. Product Capabilities

| Capability | Status | Details |
|---|---|---|
| **Editorial Broadsheet Homepage (`/`)** | Active in Production | Recency-selected Lead Edition (`daily_brief` vs `market_update_6h`) with independent `lead_daily_brief` preservation, supporting research briefs, Market Tape, `smip-sentiment-v1.0` card, On-Chain Activity card, and archival light/dark themes. |
| **Markets & Pool Surveillance (`/markets`, `/markets/[mint]`, `/markets/pools/[address]`)** | Active in Production | Volume/liquidity-ranked asset table (priced assets first, 24h volume desc, liquidity desc, NULLs preserved), `TokenMarketChart` (aggregated CoinGecko history), `PoolOhlcvChart` (pool-specific DEX OHLCV with dynamic sub-cent precision), and explicit `Pool-Derived · GeckoTerminal` fallback when CoinGecko snapshots are absent. |
| **Bounded Pool Discovery & Monitoring** | Active in Production | Scheduled 60m `pool_discovery` (GeckoTerminal `trending_pools`/`new_pools` + CoinGecko `search/trending` & `coins/top_gainers_losers` Solana-verified candidates) and 15m `pool_monitoring` with Tier 3 probation, structural validation, and rotating deep-detail OHLCV/trade fetches. |
| **Deterministic Intelligence Feed (`/intelligence`, `/intelligence/[eventId]`)** | Active in Production | Rule-based detectors for market movers, volume anomalies, liquidity shifts, emerging pools, and anomalous trades with significance tiers and provenance. |
| **Verified Reports Archive (`/reports`, `/reports/[id]`)** | Active in Production | Public archive of validated, published research reports with structured evidence tables and coverage windows. |
| **Solana Wallet Subscriber Workspace (`/my-intelligence`)** | Active in Production | Passwordless Phantom/Solana wallet sign-in (Ed25519 signature verification) with personal watchlists, filtered intelligence feed, alert rules, and private research requests (atomic 5/UTC-day quota with idempotency keys). |
| **Administrator Review Desk (`/review`)** | Active in Production | Role-gated workflow for inspecting drafts/withheld reports, recording append-only approvals/rejections, and publishing approved reports to Telegram. |
| **Social Sentiment & Non-Vote TPS** | Deferred | Intentionally deferred rather than approximated; explicitly disclosed in API responses and UI cards. |

---

## 3. Screenshots

Genuine screenshots captured from the live production deployment ([https://smip.duckdns.org](https://smip.duckdns.org)):

| Editorial Homepage — Archival Light Theme | Editorial Homepage — Archival Dark Theme |
|---|---|
| ![Editorial Homepage Light Theme](docs/screenshots/homepage-light.png) | ![Editorial Homepage Dark Theme](docs/screenshots/homepage-dark.png) |

| Markets & Token Chart | Intelligence Feed & Research Report |
|---|---|
| ![Markets and Token Chart](docs/screenshots/markets-chart.png) | ![Intelligence and Research Report](docs/screenshots/intelligence-report.png) |

---

## 4. Architecture Overview & Data Flow

```text
Collect (CoinGecko Pro, CoinGecko Onchain / GeckoTerminal, Solana JSON-RPC)
   │
   ▼
Discover (Bounded 60m pool_discovery: GeckoTerminal sweeps + Solana-verified CoinGecko signals)
   │
   ▼
Monitor (15m market + pools + pool_monitoring: Tier 3 probation → promotion → rotating OHLCV/trades)
   │
   ▼
Analyse (Deterministic anomaly detectors, significance scoring, smip-sentiment-v1.0, on-chain telemetry)
   │
   ▼
Validate (Structured PostgreSQL evidence → Gemini synthesis → Deterministic numeric claim check)
   │
   ▼
Publish (Editorial broadsheet UI, Reports Archive, Subscriber Workspace, Telegram Review Desk)
```

For deeper architectural details, see [docs/HACKATHON_SUBMISSION.md](docs/HACKATHON_SUBMISSION.md), [docs/V2_ARCHITECTURE_BASELINE.md](docs/V2_ARCHITECTURE_BASELINE.md), [docs/DATA_MODEL.md](docs/DATA_MODEL.md), and [docs/OPERATIONS.md](docs/OPERATIONS.md).

---

## 5. CoinGecko API Integration

**Powered by [CoinGecko API](https://www.coingecko.com/)**

SMIP integrates both the **CoinGecko Pro API** (`backend/providers/coingecko.py`) and the **CoinGecko Onchain / GeckoTerminal API** (`backend/providers/onchain.py`). All responses are parsed with exact `Decimal` precision and persisted in PostgreSQL before any frontend or AI component consumes them.

### Actively Used in Production
- **CoinGecko Pro API (`pro-api.coingecko.com/api/v3/`):**
  - `GET /coins/markets` (`backend/ingestion/jobs/market.py`) — Aggregated cross-venue price, market cap, 24h volume, and 24h change for tracked Solana assets with verified `coingecko_id`.
  - `GET /simple/token_price/solana` (`backend/ingestion/jobs/market.py`) — Batched USD pricing for watchlist and active discovered Solana mints without a `coingecko_id` (bounded to 100 mints/cycle in batches of 30).
  - `GET /search/trending` & `GET /coins/top_gainers_losers` (`backend/ingestion/discovery_signals.py`) — Global candidate-discovery signals strictly filtered and verified against Solana mints before entering bounded pool discovery.
  - `GET /news` (`backend/ingestion/jobs/news.py`) — External crypto news persisted for contextual editorial metadata (zero-weighted in sentiment).
- **CoinGecko Onchain API (`pro-api.coingecko.com/api/v3/onchain`) with keyless GeckoTerminal fallback (`api.geckoterminal.com/api/v2`):**
  - Paginated Solana pool discovery (`trending_pools`, `new_pools`, `pools`, `search`) via `backend/ingestion/jobs/pool_discovery.py` (including strict base/quote symbol extraction from pool metadata).
  - Batched multi-pool snapshots (up to 30 pools/request) via `backend/ingestion/jobs/pools.py` and `pool_monitoring.py`.
  - Rotating deep pool details (pool info, OHLCV candles, recent trades) via `backend/ingestion/jobs/pool_details.py` and `pool_monitoring.py`.
  - Token top-holder concentration snapshots via `backend/ingestion/jobs/holders.py`.

### Implemented in Provider (Available / Smoke-Tested, Not Called in Active Jobs)
- `get_simple_price`, `get_market_chart`, `get_coin_ohlc`, `search_tokens`, `get_coin_categories`, and `get_insights`.

### Separation of Aggregated vs. Pool-Derived Data
- CoinGecko `token_market_snapshots` represent cross-venue aggregated token pricing and are kept strictly separate from GeckoTerminal `pool_snapshots` and `ohlcv_candles`.
- When a newly discovered Solana token does not yet have a CoinGecko snapshot, `/markets/[mint]` explicitly labels any associated pool metrics as **`Pool-Derived · GeckoTerminal`** and never fabricates aggregated market cap or token-wide charts.

---

## 6. Solana Integration

Solana is fundamental to SMIP's market coverage, on-chain telemetry, and user identity model:

- **SPL Token & DEX Pool Surveillance:** All tracked assets are keyed by verified Base58 Solana mint addresses; all monitored DEX pools and OHLCV/trade histories are Solana-native.
- **Solana JSON-RPC (`backend/providers/solana_rpc.py`):**
  - **Active in production:** `getTokenSupply` (SPL supply observations), `getRecentPerformanceSamples` (duration-weighted total TPS over the latest 5 valid samples), and `getEpochInfo` (live epoch number and progress in the broadsheet masthead and On-Chain Activity card).
  - **Implemented / available:** `getHealth`, `getAccountInfo`, `getTokenLargestAccounts`, `getTokenAccountsByOwner`, `getSignaturesForAddress`, `getTransaction`, and `getMultipleAccounts`.
- **Solana Wallet Authentication (`backend/auth/service.py`, `frontend/src/components/auth/`):**
  - Passwordless Phantom/Solana wallet sign-in using server-issued, domain-bound, one-time challenges with short TTLs.
  - Server-side **Ed25519 signature verification**, HMAC-hashed revocable PostgreSQL sessions, `HttpOnly` cookies, and CSRF + `Origin`/`Referer` enforcement.

---

## 7. Intelligence Methodology & Report Lifecycle

- **Deterministic Anomaly Detection:** Rule-based detectors evaluate persisted PostgreSQL observations for market movers, volume anomalies, liquidity shifts, emerging pool activity, and anomalous trades—assigning significance tiers (`meaningful_event`, `report_worthy`) and deduplicating via `event_group_key`.
- **Deterministic Sentiment (`smip-sentiment-v1.0`):** 5-pillar exact `Decimal` composite index (SOL momentum, volume-weighted breadth, DEX buy transaction share, matched-cohort liquidity conditions, orthogonal intelligence signals). Persists `insufficient_data` with `null` score when pillar completeness < `0.50`.
- **Evidence-Backed AI Reporting:** Gemini generates hierarchical editions strictly from registered canonical PostgreSQL evidence fields under a shared global budget (3 calls/cycle, 16 calls/UTC day). A deterministic numeric validator checks every quantitative claim against exact `Decimal` evidence (half-ULP rounding tolerance) and automatically **withholds** reports that fail validation.
- **Report Types & Publication Lifecycle:**
  - **Primary Editions:** `daily_brief` and `market_update_6h` — homepage selects the newest validated, published primary edition as `lead_edition` while always preserving the latest validated `daily_brief` independently (`lead_daily_brief`).
  - **Secondary Briefs:** `market_movers`, `volume_anomalies`, `liquidity_watch`, `emerging_tokens`, `onchain_activity`.
  - **Lifecycle:** `draft` → deterministic validation → `published` (public) or `withheld` (admin-only Review Desk) → optional Telegram publication after explicit append-only approval.

---

## 8. Technology Stack

- **Frontend (`frontend/`):** Next.js 16 (App Router, Turbopack), React 19, TypeScript 5.8, Tailwind CSS 4, TradingView Lightweight Charts 5, Lucide icons.
- **Backend (`backend/`):** Python 3.14 (`uv`), FastAPI, Uvicorn, Pydantic v2, async SQLAlchemy 2.0 (`asyncpg`), `httpx`, `cryptography` (Ed25519 + `SMIPENC1` AES-256-GCM backups).
- **Database (`database/`):** PostgreSQL 16 with 16 reversible Alembic migrations (`0001_core_foundation` through `0016_rate_limiting`), least-privilege role separation (`smip_app` DML-only vs. `smip_migrator` DDL), append-only triggers on audit/snapshot tables, and `UNLOGGED` distributed rate-limit buckets.

---

## 9. Local Development Setup

### Prerequisites
- **Python:** `3.14` (managed via [`uv`](https://docs.astral.sh/uv/); see `.python-version`)
- **Node.js:** `22+` (with `npm`)
- **PostgreSQL:** `16` (via Docker Compose or local PostgreSQL 16)

### Setup & Startup Commands
```bash
# 1. Clone and install backend dependencies
git clone https://github.com/Zackmendel/smip_coinverse.git
cd smip_coinverse
uv sync

# 2. Install frontend dependencies
cd frontend && npm install && cd ..

# 3. Configure environment and start PostgreSQL 16
cp .env.example .env
# Fill in local DB passwords and API keys in .env (see Section 10)
docker compose up -d

# 4. Run all Alembic migrations (0001 through 0016)
uv run alembic -c database/alembic.ini upgrade head

# 5. Start FastAPI backend (Terminal 1)
uv run uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload

# 6. Start Next.js frontend (Terminal 2)
cd frontend && cp .env.example .env.local && npm run dev
```

Open [http://127.0.0.1:3000](http://127.0.0.1:3000) (API OpenAPI docs: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)).

---

## 10. Environment Configuration

- **Backend (`.env`, copied from [.env.example](.env.example)):**
  - **Required for local startup:** `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `SMIP_APP_USER`, `SMIP_APP_PASSWORD`, `DATABASE_URL`, `DATABASE_MIGRATION_URL`, `SMIP_ADMIN_WALLET_ADDRESS`, `SMIP_AUTH_SESSION_SECRET` (min 32 random chars).
  - **Required for live ingestion:** `COINGECKO_API_KEY`, `COINGECKO_BASE_URL`, `COINGECKO_ONCHAIN_BASE_URL`, `GECKOTERMINAL_BASE_URL`, `SOLANA_RPC_URL`.
  - **Optional:** `GEMINI_API` / `GEMINI_MODEL`, `TELEGRAM_*`, `SMIP_RATE_LIMIT_*`, `SMIP_BACKUP_*`.
- **Frontend (`frontend/.env.local`, copied from [frontend/.env.example](frontend/.env.example)):**
  - `NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8000` (pass the public HTTPS origin at build time for production builds).

---

## 11. Testing

```bash
# Backend offline unit tests (no PostgreSQL required)
uv run pytest -v -m "not integration"

# Full backend unit + PostgreSQL integration suite
uv run pytest -v

# Frontend typecheck and lint
cd frontend && npm run typecheck && npm run lint
```

---

## 12. CoinGecko Attribution

- **Market & On-Chain DEX Data:** Powered by [CoinGecko API](https://www.coingecko.com/) (CoinGecko Pro API and CoinGecko Onchain / GeckoTerminal).
- **Network & SPL Supply Telemetry:** Solana JSON-RPC.
- **Interactive Charts:** TradingView Lightweight Charts.

---

## 13. Coverage Limitations & Known Constraints

- **Registered vs. actively monitored assets:** Discovery registers Solana assets/pools from bounded GeckoTerminal and CoinGecko sweeps; only pools passing structural validation and Tier 3 probation receive rotating deep-detail OHLCV/trade fetches.
- **Non-exhaustive DEX scope:** Tracked DEX aggregates reflect monitored pools only, not 100% of Solana-wide DEX volume.
- **Deferred metrics:** Non-vote TPS, network-wide active wallets, historical RPC analytics, and social sentiment remain deferred rather than estimated.
- **Shared Gemini budget:** Automated reporting is capped at 3 calls/cycle and 16 calls/UTC day; once exhausted, remaining triggers defer until `00:00 UTC`.

---

## 14. Vision, Current Gap & Roadmap

SMIP is being developed toward a comprehensive, evidence-driven intelligence and research publication platform for the Solana ecosystem.

### The Underlying Problem
Solana market information is fragmented across aggregated market data, DEX pools, token discovery services, blockchain observations, and external information sources. Individual data points do not automatically explain which developments matter, how significant they are, or what evidence supports an interpretation. SMIP bridges that gap by connecting data collection, discovery, monitoring, deterministic analysis, evidence validation, and automated research publication.

### Strategic Roadmap (Planned — Not Yet Implemented)

1. **Broader Solana ecosystem coverage**
   - Expand token and DEX pool discovery across supported data sources.
   - Improve asset identity and metadata resolution.
   - Increase historical observation depth and monitoring coverage.
   - Improve coverage transparency, eligibility tracking, and discovery quality.
   - Work toward a more representative view of Solana's long tail without promising exhaustive coverage.

2. **Deeper market and on-chain intelligence**
   - Improve cross-pool and cross-token analysis.
   - Develop richer liquidity, market structure, and risk analysis.
   - Expand historical comparisons and meaningful trend detection.
   - Improve network and wallet activity analysis where reliable data is available.
   - Develop transparent, measurable sentiment indicators, adding social sentiment only when suitable data and methodology are available.

3. **More sophisticated research publication**
   - Improve Daily Briefs and six-hour Market Updates.
   - Develop sector and narrative research.
   - Expand token-specific research and historical performance analysis.
   - Improve the synthesis of secondary intelligence into comprehensive ecosystem reports.
   - Continue strengthening evidence validation and report quality.

4. **Personalized intelligence and sustainable product development**
   - Evolve watchlists, alerts, and research requests.
   - Develop a richer subscriber research workspace.
   - Explore personalized research delivery and notification channels.
   - Evaluate subscription-based monetization once the product's recurring value is established.

### Bridging the Gap
Between today's live product and this long-term destination, several intentional engineering milestones remain:
- Coverage is expanding through scheduled discovery, but is not exhaustive across all Solana venues.
- Discovery and historical observation depth are still maturing as more 15-minute and 60-minute cycles accumulate.
- Some newly discovered long-tail tokens have incomplete provider metadata or market coverage.
- Intelligence signal quality and anomaly baselines naturally strengthen as historical observations deepen.
- Advanced wallet, social, and sector research will require additional reliable data sources and deterministic methodology.

### Vision Statement
> SMIP aims to evolve from a Solana market monitoring and automated reporting platform into a trusted research publication and intelligence layer for the ecosystem—one that helps people understand not just what is happening, but why it matters and what evidence supports that conclusion.

---

## 15. Security Considerations

- `.env`, `frontend/.env.local`, and `smip_backup.key` are excluded via `.gitignore` and never committed.
- Production PostgreSQL binds to `127.0.0.1` only, enforces least-privilege `smip_app` vs. `smip_migrator` roles, and protects audit/snapshot tables with append-only database triggers.
- Off-site GCS backups use authenticated `SMIPENC1` AES-256-GCM encryption (`backend/scripts/backup_crypto.py`).
- State-changing authenticated endpoints enforce `HttpOnly` session cookies, CSRF tokens, `Origin`/`Referer` checks, and PostgreSQL `UNLOGGED` rate limiting.

---

## 16. License

No `LICENSE` file is currently present in this repository (all rights reserved by default unless a license is explicitly added).
