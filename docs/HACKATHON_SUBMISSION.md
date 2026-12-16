# SMIP — Hackathon Technical Overview

**Project:** SMIP — Solana Market Intelligence Protocol  
**Live Application:** [https://smip.duckdns.org](https://smip.duckdns.org)  
**Demo Video:** [Watch Project Demonstration (YouTube)](https://youtu.be/gbETAeOrF_Y?si=qaULwjCyX6vmivoT)  
**Repository:** [https://github.com/Zackmendel/smip_coinverse](https://github.com/Zackmendel/smip_coinverse)  
**Hackathon:** CoinGecko × Superteam Hackathon — Analytics Track

This document complements [README.md](../README.md) with a concise technical walkthrough of SMIP's data pipeline, CoinGecko and Solana integrations, deterministic validation architecture, and honest coverage boundaries.

---

## 1. The Problem SMIP Addresses

Solana's market structure moves rapidly across centralized venues, decentralized liquidity pools, and on-chain SPL token state. Existing tools typically fail in one of two ways:

1. **Fragmented raw feeds** that require analysts to manually cross-reference token prices, pool liquidity, trade anomalies, SPL supply, and network throughput.
2. **Unconstrained AI summaries** that hallucinate figures, hide stale data, or present bounded DEX samples as Solana-wide ecosystem totals.

SMIP bridges this gap by combining a **PostgreSQL-backed deterministic intelligence engine** with an **evidence-validated editorial publication workflow**.

---

## 2. End-to-End Product Workflow

1. **Collect:** Scheduled pipeline runs (`run_pipeline_once()`) ingest data from CoinGecko Pro, CoinGecko Onchain / GeckoTerminal, and Solana JSON-RPC under explicit rate limits and advisory locks.
2. **Persist:** Normalizers convert all financial figures to exact `Decimal` values (`NUMERIC` in PostgreSQL) and record raw API provenance (`raw_api_responses`, `ingestion_runs`).
3. **Detect:** Deterministic detectors evaluate persisted observations for market movers, volume anomalies, liquidity shifts, emerging pool activity, and anomalous trades—assigning significance tiers (`meaningful_event`, `report_worthy`) and deduplicating via `event_group_key`.
4. **Analyse:** On a 60-minute cadence, SMIP computes append-only `market_sentiment_snapshots` (`smip-sentiment-v1.0`) and `onchain_activity_snapshots` (`dex_aggregate` and `network` scopes).
5. **Validate:** Hierarchical report triggers assemble bounded evidence bundles from PostgreSQL, invoke Gemini under a shared global budget (3 calls/cycle, 16 calls/UTC day), and run a deterministic numeric claim validator against the stored evidence. Reports with unsupported or mismatched figures are withheld automatically.
6. **Publish & Explore:** Validated reports appear on *The SMIP Dispatch* broadsheet homepage and `/reports` archive; allowlisted Solana wallet holders personalize feeds, alerts, and private research in `/my-intelligence`; administrators approve and publish to Telegram in `/review`.

---

## 3. CoinGecko Integration & Real Contribution

**Powered by [CoinGecko API](https://www.coingecko.com/)**

- **Cross-venue token market data (`CoinGeckoProvider`):**
  - `GET /coins/markets` and `GET /simple/token_price/solana` (both watchlist and bounded batches of discovered Solana mints) populate `token_market_snapshots` (USD price, market cap, 24h volume, 24h change).
  - `GET /search/trending` and `GET /coins/top_gainers_losers` (`backend/ingestion/discovery_signals.py`) supply candidate-discovery signals that are strictly verified against Solana mints before entering bounded pool discovery.
  - Feeds the homepage Market Tape, volume/liquidity-ranked `/markets` directory, `TokenMarketChart` history, and Pillars 0–1 of `smip-sentiment-v1.0`.
  - `GET /news` populates `external_news_items` for contextual editorial display (explicitly zero-weighted in sentiment).
- **Solana DEX pool & holder data (`OnchainProvider`):**
  - Targets `pro-api.coingecko.com/api/v3/onchain` (keyed) with keyless fallback to `api.geckoterminal.com/api/v2`.
  - Paginated pool discovery (`trending_pools`, `new_pools`, `pools`, `search`), batched multi-pool monitoring (up to 30 pools/call), deep pool details (OHLCV candles + recent trades), and token top-holder snapshots.
  - Feeds TradingView OHLCV charts, DEX anomaly detectors, `dex_aggregate` on-chain activity snapshots, and Pillars 2–3 of `smip-sentiment-v1.0` (DEX buy transaction share and matched-cohort liquidity conditions).

---

## 4. Solana Integration & Real Contribution

- **Solana JSON-RPC (`SolanaRPCProvider`):**
  - `getTokenSupply` tracks SPL token supply changes for monitored mints.
  - `getRecentPerformanceSamples` (latest 5 valid samples) calculates duration-weighted total TPS (`SUM(numTransactions) / SUM(samplePeriodSecs)`).
  - `getEpochInfo` supplies live epoch number and progress for the broadsheet masthead and On-Chain Activity card.
- **Solana Wallet Identity (`backend/auth/service.py`):**
  - Passwordless authentication using Phantom/Solana wallets, server-issued domain-bound one-time challenges, Ed25519 signature verification, HMAC-hashed revocable PostgreSQL sessions, HttpOnly cookies, and CSRF protection.
  - Powers tenant-isolated subscriber workspaces (`/my-intelligence`) and role-gated editorial administration (`/review`).

---

## 5. Deterministic Analysis & Evidence Validation Before AI

SMIP treats LLMs as **bounded synthesis engines, never as data sources**:

- **Append-only evidence & snapshots:** `report_evidence`, `report_approvals`, `market_sentiment_snapshots`, and `onchain_activity_snapshots` are protected by PostgreSQL `BEFORE UPDATE OR DELETE` triggers and least-privilege `smip_app` grants.
- **Canonical evidence contract:** Gemini receives only structured evidence IDs and registered canonical fields/units—never arbitrary unverified text.
- **Numeric claim verification:** Every quantitative claim in generated prose is extracted, normalized (handling financial abbreviations, percentages/ratios, and ordinal labels), and checked against exact PostgreSQL `Decimal` evidence using half-ULP rounding tolerance. Failing reports are persisted as withheld rather than published.

---

## 6. How Users Consume Published Research

- **Public Visitors:** Read the latest validated lead edition (`daily_brief` or `market_update_6h`), supporting secondary briefs, live market/pool pages, deterministic sentiment, and on-chain activity—with archival light and dark themes and a collapsible navigation rail.
- **Authenticated Subscribers:** Sign in with an allowlisted Solana wallet to manage personal asset/pool watchlists, view a personalized intelligence feed, configure alert rules, and submit private research requests (enforced atomically at 5 requests/UTC day with client idempotency keys).
- **Administrators:** Review drafts/withheld reports, inspect approval audit history, and trigger Telegram publication from the Review Desk.

---

## 7. Honest Data Coverage & Technical Limitations

- **Non-exhaustive DEX scope:** Tracked DEX aggregates cover only monitored pools discovered via configured CoinGecko Onchain / GeckoTerminal sweeps, not 100% of Solana DEX activity.
- **Deferred network metrics:** Non-vote TPS, network-wide active wallets, and historical RPC analytics are intentionally deferred rather than estimated.
- **Insufficient-data handling:** When sentiment pillar completeness is below `0.50`, SMIP persists `status = insufficient_data` with a `null` score and low confidence rather than substituting `0`.
- **Rate-limit storage:** Distributed rate limiting uses PostgreSQL `UNLOGGED` tables (`api_rate_limit_buckets`), which reset on an unclean PostgreSQL shutdown—an accepted trade-off to avoid introducing Redis.
