# SMIP — Solana Market Intelligence Protocol

**Live Application:** [https://smip.duckdns.org](https://smip.duckdns.org)  
**Repository:** [https://github.com/Zackmendel/smip_coinverse](https://github.com/Zackmendel/smip_coinverse)  
**Built for:** Superteam × CoinGecko Hackathon

SMIP is a data-first Solana market intelligence and editorial research platform. It ingests cross-venue market data from CoinGecko, Solana DEX pool activity from CoinGecko Onchain / GeckoTerminal, and network/supply telemetry from Solana JSON-RPC into PostgreSQL, runs deterministic anomaly detection and sentiment scoring, and publishes evidence-validated research editions through a newspaper-style broadsheet interface (*The SMIP Dispatch*).

---

## 1. Project Overview

Crypto market participants on Solana face fragmented price feeds, noisy social commentary, and AI-generated summaries that frequently hallucinate numbers or cite unverifiable claims. SMIP solves this by enforcing a strict **PostgreSQL source of truth** and **deterministic analytics before AI synthesis**:

- Every market snapshot, DEX pool observation, OHLCV candle, trade, holder concentration snapshot, and intelligence event is persisted with raw provenance and exact `Decimal` precision.
- Automated research reports are generated from structured PostgreSQL evidence bundles and must pass deterministic numeric claim validation before publication.
- Public readers consume validated editions, live market/pool pages, deterministic sentiment, and on-chain activity; allowlisted Solana wallet holders access personal watchlists, alert rules, and private research requests.

---

## 2. Problem and Solution

### The Problem
- **Fragmented Solana surveillance:** Token prices, DEX pool liquidity/volume, SPL token supply, and network throughput live across separate APIs with inconsistent freshness and precision.
- **Unreliable AI market commentary:** LLM-only crypto bots routinely invent figures, conflate DEX pool volume with ecosystem-wide totals, or omit data freshness and coverage limitations.

### The Solution
- **Deterministic data & intelligence layer:** Bounded ingestion jobs normalize CoinGecko, GeckoTerminal, and Solana RPC data into PostgreSQL 16 (`NUMERIC` precision) and run rule-based detectors with significance scoring and event-group deduplication.
- **Evidence-validated editorial reporting:** Gemini synthesizes hierarchical research editions (`daily_brief`, `market_update_6h`, and secondary briefs) strictly from persisted evidence IDs. A deterministic validator verifies every numeric claim against PostgreSQL records and withholds reports that fail validation.
- **Editorial publication experience:** Rather than another noisy KPI dashboard, SMIP presents verified intelligence in a broadsheet layout with archival light and dark themes, explicit freshness indicators, and honest coverage disclosures.

### Intended Users
- **Solana traders, analysts, and researchers** who need verifiable market structure, pool liquidity surveillance, and daily/6-hour research briefs.
- **Solana subscribers** (allowlisted wallet holders) who want personal watchlists, tailored intelligence feeds, alert rules, and private on-demand research reports.
- **Editorial administrators** who review, approve, reject, or publish validated reports to Telegram channels via the Review Desk.

---

## 3. Key Capabilities

- **Editorial Broadsheet Homepage (`/`):** Recency-selected lead edition (`daily_brief` or `market_update_6h`), supporting secondary briefs, timestamped market tape, deterministic Market Sentiment card (`smip-sentiment-v1.0`), On-Chain Activity card (DEX Activity separated from Solana Network Throughput), and archival light/dark theme toggle.
- **Markets & Pool Surveillance (`/markets`, `/markets/[mint]`, `/markets/pools/[address]`):** Tracked Solana assets, monitored DEX pools, interactive TradingView Lightweight Charts OHLCV candles, and recent trade history.
- **Deterministic Intelligence Feed (`/intelligence`, `/intelligence/[eventId]`):** Rule-based market, volume, liquidity, emerging-pool, and anomalous-trade events with significance tiers, confidence, and evidence provenance.
- **Verified Reports Archive (`/reports`, `/reports/[id]`):** Public archive of validated, published research reports with structured evidence tables and coverage windows.
- **Solana Wallet Subscriber Workspace (`/my-intelligence`):** Passwordless Phantom/Solana wallet sign-in with personal watchlists, filtered intelligence feed, alert rules, and private research requests (atomic 5/UTC-day quota with idempotency keys).
- **Administrator Review Desk (`/review`):** Role-gated workflow for inspecting drafts/withheld reports, recording append-only approvals/rejections, and publishing approved reports to Telegram.

---

## 4. Live Application

- **Production URL:** [https://smip.duckdns.org](https://smip.duckdns.org)
- **Public API Health:** [https://smip.duckdns.org/api/v1/editorial/homepage](https://smip.duckdns.org/api/v1/editorial/homepage)
- **Deployment:** Google Cloud Compute Engine (Ubuntu 24.04, PostgreSQL 16, FastAPI + Uvicorn, Next.js 16, Nginx with Let's Encrypt HTTPS, and `SMIPENC1` AES-256-GCM encrypted off-site GCS backups).

---

## 5. How SMIP Works

```text
Collect (CoinGecko Pro, CoinGecko Onchain / GeckoTerminal, Solana RPC)
   │
   ▼
Persist (PostgreSQL 16, exact NUMERIC precision, raw API traceability)
   │
   ▼
Detect (Deterministic anomaly detectors, significance scoring, deduplication)
   │
   ▼
Analyse (smip-sentiment-v1.0 5-pillar index, DEX aggregate & Solana RPC throughput)
   │
   ▼
Validate (Structured evidence selection → Gemini synthesis → Deterministic numeric claim check)
   │
   ▼
Publish (Editorial broadsheet UI, Reports Archive, Subscriber Workspace, Telegram Review Desk)
```

---

## 6. CoinGecko Integration

**Powered by [CoinGecko API](https://www.coingecko.com/)**

SMIP integrates both the **CoinGecko Pro API** (`backend/providers/coingecko.py`) and the **CoinGecko Onchain / GeckoTerminal API** (`backend/providers/onchain.py`). All provider responses are parsed with `Decimal` precision and stored in PostgreSQL before any frontend or AI component consumes them.

### Actively Used in the Running Pipeline
- **CoinGecko Pro API (`pro-api.coingecko.com/api/v3/`):**
  - `GET /coins/markets` (`backend/ingestion/jobs/market.py`) — Cross-venue price, market cap, 24h volume, and 24h price change for tracked Solana assets with verified `coingecko_id`.
  - `GET /simple/token_price/solana` (`backend/ingestion/jobs/market.py`) — USD pricing for tracked Solana mints without a `coingecko_id`.
  - `GET /news` (`backend/ingestion/jobs/news.py`) — External crypto news persisted for contextual editorial metadata (explicitly excluded from deterministic sentiment scoring).
- **CoinGecko Onchain API (`pro-api.coingecko.com/api/v3/onchain`) with keyless GeckoTerminal fallback (`api.geckoterminal.com/api/v2`):**
  - Paginated Solana pool discovery (`trending_pools`, `new_pools`, `pools`, `search`) via `backend/ingestion/jobs/pool_discovery.py`.
  - Batched multi-pool snapshots (up to 30 pools/request) via `backend/ingestion/jobs/pools.py` and `pool_monitoring.py`.
  - Deep pool details (pool info, OHLCV candles, recent trades) via `backend/ingestion/jobs/pool_details.py` and `pool_monitoring.py`.
  - Token top-holder concentration snapshots via `backend/ingestion/jobs/holders.py`.

### Implemented in Provider (Smoke-Tested / Available, Not Called in Active Pipeline Jobs)
- `CoinGeckoProvider` also implements `get_simple_price`, `get_market_chart`, `get_coin_ohlc`, `search_tokens`, `get_trending_search`, `get_top_gainers_losers`, `get_coin_categories`, and `get_insights` (used in provider smoke probes and available for future extensions).

### Contribution to User-Facing Intelligence
- **Market Observations & Charts:** Powers `/markets`, token detail history, DEX pool OHLCV charts, and the homepage Market Tape.
- **Deterministic Sentiment (`smip-sentiment-v1.0`):** CoinGecko data drives Pillar 0 (SOL momentum) and Pillar 1 (volume-weighted market breadth); CoinGecko Onchain / GeckoTerminal data drives Pillar 2 (DEX buy transaction share) and Pillar 3 (matched-cohort liquidity conditions).
- **Evidence-Validated Reports:** Persisted CoinGecko and Onchain snapshots supply verifiable evidence rows for automated research generation.

---

## 7. Solana Integration

Solana is fundamental to SMIP's market coverage, on-chain telemetry, and user identity model—not an incidental add-on.

### Solana JSON-RPC (`backend/providers/solana_rpc.py`)
- **Actively called in the running pipeline:**
  - `getTokenSupply` (`backend/ingestion/jobs/supply.py`) — Persists SPL token supply observations for tracked Solana mints.
  - `getRecentPerformanceSamples` (`backend/intelligence/onchain_activity.py`) — Computes duration-weighted total network TPS (`SUM(numTransactions) / SUM(samplePeriodSecs)`) over the latest 5 valid performance samples.
  - `getEpochInfo` (`backend/intelligence/onchain_activity.py`) — Tracks current Solana epoch number and epoch completion progress for the broadsheet masthead and On-Chain Activity card.
- **Implemented in provider (smoke-tested / available, not called in active pipeline jobs):** `getHealth`, `getAccountInfo`, `getTokenLargestAccounts`, `getTokenAccountsByOwner`, `getSignaturesForAddress`, `getTransaction`, and `getMultipleAccounts`.
- **Honest scope note:** Solana JSON-RPC provides current throughput and epoch telemetry rather than complete historical network analytics; non-vote TPS and network-wide active wallets are explicitly marked as deferred in API responses and UI disclosures.

### Solana Wallet Authentication (`backend/auth/service.py`, `frontend/src/components/auth/`)
- Passwordless sign-in via Phantom (and compatible Solana wallets) using server-generated, domain-bound, one-time challenges with short TTLs.
- Server-side **Ed25519 signature verification**, HMAC-hashed revocable PostgreSQL sessions, `HttpOnly` cookies, and CSRF + `Origin`/`Referer` enforcement.
- No email/password accounts and no private-key custody.

---

## 8. Architecture and Technology Stack

- **Frontend (`frontend/`):** Next.js 16 (App Router, Turbopack), React 19, TypeScript 5.8, Tailwind CSS 4, TradingView Lightweight Charts 5, Lucide icons.
- **Backend (`backend/`):** Python 3.14 (`uv`), FastAPI, Uvicorn, Pydantic v2, async SQLAlchemy 2.0 (`asyncpg`), `httpx`, `cryptography` (Ed25519 + AES-256-GCM backups).
- **Database (`database/`):** PostgreSQL 16 with 16 reversible Alembic migrations (`0001_core_foundation` through `0016_rate_limiting`), least-privilege role separation (`smip_app` DML-only vs. `smip_migrator` DDL), append-only PostgreSQL triggers on audit/snapshot tables, and `UNLOGGED` distributed rate-limit buckets.
- **AI Synthesis & Guardrails (`backend/reporting/`):** Google Gemini report generation strictly bounded by structured PostgreSQL evidence, deterministic numeric claim validation (with exact `Decimal` precision and half-ULP rounding checks), and a shared global Gemini usage ceiling (3 calls/cycle, 16 calls/UTC day).

For deeper architectural details, see [docs/HACKATHON_SUBMISSION.md](docs/HACKATHON_SUBMISSION.md), [docs/V2_ARCHITECTURE_BASELINE.md](docs/V2_ARCHITECTURE_BASELINE.md), [docs/DATA_MODEL.md](docs/DATA_MODEL.md), and [docs/OPERATIONS.md](docs/OPERATIONS.md).

---

## 9. Local Development Setup

### Prerequisites
- **Python:** `3.14` (managed via [`uv`](https://docs.astral.sh/uv/); see `.python-version`)
- **Node.js:** `22+` (with `npm`)
- **PostgreSQL:** `16` (via Docker Compose or local PostgreSQL 16 installation)

### 1. Clone and Install Backend Dependencies
```bash
git clone https://github.com/Zackmendel/smip_coinverse.git
cd smip_coinverse
uv sync
```

### 2. Install Frontend Dependencies
```bash
cd frontend
npm install
cd ..
```

### 3. Start PostgreSQL 16
```bash
cp .env.example .env
# Edit .env with your local database passwords and API keys (see Section 10)
docker compose up -d
```

> `database/init/01_roles.sh` runs automatically on a fresh `smip_pgdata` volume to provision the least-privilege `smip_app` role alongside `smip_migrator`.

### 4. Apply Database Migrations (`0001`–`0016`)
```bash
uv run alembic -c database/alembic.ini upgrade head
```

---

## 10. Environment Configuration

- **Backend (`.env`, copied from [.env.example](.env.example)):**
  - **Required for basic local operation:** `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `SMIP_APP_USER`, `SMIP_APP_PASSWORD`, `DATABASE_URL`, `DATABASE_MIGRATION_URL`, `SMIP_ADMIN_WALLET_ADDRESS`, `SMIP_AUTH_SESSION_SECRET` (min 32 random chars).
  - **Required for live data ingestion:** `COINGECKO_API_KEY`, `COINGECKO_BASE_URL`, `COINGECKO_ONCHAIN_BASE_URL`, `GECKOTERMINAL_BASE_URL`, `SOLANA_RPC_URL`.
  - **Optional / feature-specific:** `GEMINI_API` and `GEMINI_MODEL` (AI report generation), `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHANNEL_CHAT_ID` / `TELEGRAM_PRIVATE_CHAT_ID` (approved report publishing), `SMIP_RATE_LIMIT_*` (rate-limit tuning), `SMIP_BACKUP_*` (PostgreSQL backup paths).
- **Frontend (`frontend/.env.local`, copied from [frontend/.env.example](frontend/.env.example)):**
  - `NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8000` (for production builds, pass the public HTTPS origin at build time).

---

## 11. Running the Application

### Start the FastAPI Backend (Terminal 1)
```bash
uv run uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
```

### Start the Next.js Frontend (Terminal 2)
```bash
cd frontend
cp .env.example .env.local
npm run dev
```

Open [http://127.0.0.1:3000](http://127.0.0.1:3000) in your browser. The FastAPI OpenAPI docs are available at [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

---

## 12. Testing

```bash
# Backend offline unit tests (no PostgreSQL required)
uv run pytest -v -m "not integration"

# Full backend unit + PostgreSQL integration suite
uv run pytest -v

# Frontend typecheck and lint
cd frontend && npm run typecheck && npm run lint
```

---

## 13. Screenshots

> Genuine screenshots from the live production deployment ([https://smip.duckdns.org](https://smip.duckdns.org)) are stored in `docs/screenshots/`.

| Editorial Homepage — Archival Light Theme | Editorial Homepage — Archival Dark Theme |
|---|---|
| ![Editorial Homepage Light Theme](docs/screenshots/homepage-light.png) | ![Editorial Homepage Dark Theme](docs/screenshots/homepage-dark.png) |

| Markets & Token OHLCV Chart | Intelligence Feed / Research Report |
|---|---|
| ![Markets and Token Chart](docs/screenshots/markets-chart.png) | ![Intelligence and Research Report](docs/screenshots/intelligence-report.png) |

---

## 14. Data Coverage, Accuracy and Limitations

- **Bounded DEX coverage:** Tracked Solana DEX aggregates reflect monitored pools discovered through configured CoinGecko Onchain / GeckoTerminal endpoints (`trending_pools`, `new_pools`, `pools`, `search`), not exhaustive Solana-wide DEX volume. Every API response and UI card explicitly discloses this non-exhaustive scope.
- **Solana RPC scope:** Network telemetry reports duration-weighted total TPS and epoch progress from recent performance samples. Non-vote TPS, network-wide active wallets, and historical network analytics are intentionally deferred rather than approximated.
- **Deterministic sentiment:** `smip-sentiment-v1.0` uses exact `Decimal` math across 5 measurable pillars and persists `insufficient_data` (with null score) when pillar completeness falls below `0.50`. Missing values are never substituted with zero.
- **No social sentiment fabrication:** External news is displayed as contextual metadata (weight `0.00`); social sentiment is deferred until a verifiable source is integrated.

---

## 15. Attribution

- **Market & On-Chain DEX Data:** Powered by [CoinGecko API](https://www.coingecko.com/) (CoinGecko Pro API and CoinGecko Onchain / GeckoTerminal).
- **Network & SPL Supply Telemetry:** Solana JSON-RPC.
- **Interactive Charts:** TradingView Lightweight Charts.

---

## 16. Security and Responsible Configuration

- Never commit `.env`, `frontend/.env.local`, API keys, or backup encryption keys (`smip_backup.key` and `.env` are excluded via `.gitignore`).
- Production PostgreSQL binds to `127.0.0.1` only, enforces least-privilege `smip_app` vs. `smip_migrator` roles, and protects audit/snapshot tables with append-only database triggers.
- Off-site database backups use authenticated `SMIPENC1` AES-256-GCM encryption (`backend/scripts/backup_crypto.py`).
- All state-changing authenticated endpoints enforce HttpOnly session cookies, CSRF tokens, `Origin`/`Referer` validation, and PostgreSQL-backed rate limiting.
