# Solana Market Intelligence Platform (SMIP)
## Product Requirements Document — Version 2.0

**Product:** Solana Market Intelligence Platform  
**Document:** V2 Product Requirements Document  
**Status:** Proposed source of truth for V2 implementation  
**Coverage:** Solana ecosystem  
**Primary experience:** Automated research publication and market intelligence  
**Existing product:** V1 completed  
**Implementation:** New Git branch: `v2`

---

# 1. Executive Summary

SMIP is a Solana-focused market intelligence and research publication platform. It continuously collects and analyses market, decentralised exchange (DEX), on-chain and relevant news data across the Solana ecosystem. It identifies significant developments, turns validated findings into structured research reports, and makes those reports accessible through a public research website.

V2 changes the product's centre of gravity.

V1 established the foundational data platform, market and token analytics, intelligence detection, evidence-backed AI reporting, report storage, a review workflow and Telegram publishing.

V2 evolves this into a **research-first publication platform**.

A visitor should be able to open SMIP and immediately understand:

- What happened in the Solana ecosystem today?
- Which tokens are performing unusually well or poorly?
- Where is trading activity increasing or declining?
- Which pools are experiencing significant liquidity changes?
- Which new tokens are beginning to attract meaningful activity?
- What important news and ecosystem developments matter?
- What notable on-chain activity has occurred?
- What is the overall state of the Solana market?

The answers should be presented through readable research articles, concise intelligence reports, evidence-backed observations and supporting visualisations—not primarily through KPI cards and dense tables.

## 1.1 Product Vision

> To become a continuously updated research publication for the Solana ecosystem, transforming broad market and on-chain data into accessible, evidence-backed intelligence.

## 1.2 Product Positioning

SMIP is:

- A Solana market research publication.
- A market and liquidity intelligence platform.
- A token and pool discovery and research platform.
- An automated research-reporting system.
- A historical archive of market intelligence.

SMIP is not:

- A cryptocurrency exchange or trading execution terminal.
- A token recommendation or price-prediction service.
- A generic cryptocurrency news aggregator.
- An unrestricted AI chatbot.
- A platform that presents unsupported AI-generated market commentary as fact.

## 1.3 Core Product Principle

**The intelligence engine determines what happened. The research engine explains why it may matter. The publication layer makes the findings accessible.**

Deterministic calculations and validated source data must underpin material claims. AI is responsible for synthesis, explanation and readable presentation—not inventing market facts.

---

# 2. Product Objectives

| Objective | Intended outcome |
|---|---|
| Ecosystem visibility | Understand the current state of the Solana ecosystem |
| Market discovery | Identify leading tokens, unusual activity and emerging opportunities for further research |
| Liquidity intelligence | Identify meaningful liquidity additions, withdrawals and deterioration |
| On-chain intelligence | Surface notable activity supported by available chain data |
| Automated research | Produce comprehensive ecosystem reports and focused intelligence reports |
| Historical intelligence | Preserve reports, events and observations for future comparison |
| Public distribution | Make validated reports accessible through permanent website URLs |
| Personalised intelligence | Eventually allow registered users to monitor selected assets and request research |

The primary measure of product value is whether people find the research useful and return to consume it—not simply how many metrics the platform displays.

---

# 3. Target Users

## 3.1 Traders and Investors

**Needs**
- Understand significant market movements.
- Identify unusual volume and liquidity conditions.
- Discover tokens attracting increasing activity.
- Investigate potential market risks.
- Read concise market summaries.

**Expected value:** Less time spent gathering information across multiple platforms.

## 3.2 Researchers and Analysts

**Needs**
- Historical market and pool information.
- Evidence-backed reports.
- Consistent metrics and comparisons.
- Token and ecosystem research.
- Source attribution and transparent limitations.

**Expected value:** Faster and more consistent research.

## 3.3 Crypto Communities and Project Teams

**Needs**
- Daily and periodic ecosystem reports.
- Token-specific research.
- Shareable market developments.
- Relevant news and activity summaries.
- Social content based on research.

**Expected value:** Easier access to credible ecosystem intelligence and reusable research content.

## 3.4 Future Registered Subscribers

Registered users will eventually be able to:
- Track selected tokens and pools.
- Configure personal intelligence feeds.
- Define signals and notification preferences.
- Request token-specific or customised research.
- Review, edit and approve content for their own social distribution.

This is a later product capability, not a prerequisite for the public research experience.

---

# 4. Product Scope and Priorities

V2 is an evolution of the completed V1 platform, not a replacement or a ground-up rebuild.

| Priority | Scope |
|---|---|
| P0 | Research-first public homepage |
| P0 | Comprehensive Solana Daily Brief |
| P0 | Six-hour ecosystem market updates |
| P0 | Secondary periodic intelligence reports |
| P0 | Ecosystem-wide eligible pool discovery and monitoring |
| P0 | Expanded intelligence detection across discovered pools |
| P0 | Report persistence, archive and public publication |
| P0 | Editorial report feed and report navigation |
| P0 | Data coverage and source-freshness transparency |
| P1 | Improved market sentiment methodology |
| P1 | Expanded on-chain activity intelligence |
| P1 | Registered-user watchlists and personalised alerts |
| P1 | Subscriber research requests and private Review Desk |
| P2 | Advanced historical comparisons and research tools |
| P2 | Additional distribution integrations |
| P2 | Advanced social sentiment and network analytics, subject to data availability |

---

# 5. Public Website and Information Architecture

## 5.1 Homepage: Research Publication

The homepage is the most important frontend change in V2.

It must become a newspaper-style editorial research homepage rather than a conventional market dashboard.

The visual identity may retain the existing warm editorial design, typography and newspaper-inspired presentation. The existing design mockup is visual inspiration, not a rigid content or layout specification.

### Homepage content hierarchy

The homepage should present content in the following order.

**1. Lead Solana Daily Brief**

The most prominent content on the homepage.

It should include:
- Headline and publication date.
- Concise executive summary.
- Main developments of the reporting period.
- Important market statistics.
- Selected market movers.
- Significant volume and liquidity developments.
- Emerging tokens and notable activity.
- Relevant news.
- Sentiment assessment.
- Links to supporting mini reports and token research.

The lead report must tell a coherent story about the Solana ecosystem, not simply list metrics.

**2. Latest Intelligence and Research**

A chronological stream of newly published reports, including:
- Six-hour market updates.
- Volume anomaly reports.
- Liquidity reports.
- Emerging token reports.
- Significant price movement reports.
- Notable on-chain activity reports.
- Other qualifying research.

Reports should appear as they are published, without waiting for the next daily briefing.

**3. Market Movers**

A compact editorial section showing significant top-performing and declining tokens across supported timeframes.

**4. Unusual Volume Activity**

Tokens with materially unusual trading volume compared with an appropriate historical baseline.

**5. Liquidity Watch**

Notable liquidity increases, withdrawals, deterioration and other relevant pool developments.

**6. Emerging Tokens**

Newly discovered tokens and pools that meet defined activity, liquidity and eligibility criteria.

**7. Ecosystem News**

Relevant external crypto and Solana ecosystem news, integrated from the existing Intelligence/news functionality.

News must be distinguished from SMIP's own research and detected events.

**8. Market Sentiment**

A transparent, evidence-based assessment of current market conditions.

**9. On-chain Activity**

Selected notable network and DEX activity, clearly labelled according to the actual data coverage.

**10. Compact Market Snapshot**

A supporting market summary containing relevant metrics such as:
- SOL price and performance.
- Ecosystem market capitalisation where available.
- Aggregate trading volume where definitions and coverage permit.
- Market breadth.
- Data freshness.

Metrics support the editorial experience; they do not dominate it.

### Homepage behaviour

- The latest successfully published Daily Brief should occupy the lead position.
- Newly published reports should appear in the latest research feed.
- Each report must link to its permanent report page.
- Homepage sections should be independently queryable and should not require the frontend to assemble research from raw provider APIs.
- Missing or stale information must be labelled rather than silently presented as current.
- Empty sections should have meaningful empty states.
- Mobile layouts must preserve editorial hierarchy and readability.

## 5.2 Navigation

Recommended public navigation:

| Page | Purpose |
|---|---|
| Home / Research | Editorial homepage and latest publications |
| Markets | Searchable token and pool analytics |
| Intelligence | Detected events and external news |
| Token Research | Token investigation and research |
| Reports / Archive | Historical report discovery |
| My Intelligence | Future registered-user workspace |

The existing market overview functionality should remain available under Markets, but it should no longer be the homepage.

Existing token pages, pool inspector, Intelligence pages and report reader should be reused and improved where necessary.

---

# 6. Reporting System

Automated reporting is the core differentiator of SMIP.

V2 introduces a hierarchical reporting model with two main categories.

## 6.1 Primary Ecosystem Reports

These reports describe the overall state of the Solana ecosystem.

### A. Solana Daily Brief

**Frequency:** Daily  
**Reporting window:** The preceding 24-hour period, ending at the defined daily reporting cut-off.

The Daily Brief is the main publication of the platform.

It should synthesise:
- Market conditions and SOL performance.
- Ecosystem market breadth.
- Top-performing and declining tokens.
- Significant trading-volume developments.
- Liquidity additions and withdrawals.
- Major volume and price anomalies.
- Emerging tokens and newly active pools.
- Significant on-chain activity supported by available data.
- Relevant external news.
- Overall market sentiment.
- Important risks, uncertainties and data limitations.

The report should explain the most important developments and how they relate to one another.

It should link to relevant mini reports and token research pages so readers can investigate individual developments.

**Important:** The Daily Brief should use accumulated validated observations, intelligence events and relevant secondary reports from its reporting window. It should not independently rediscover every anomaly or duplicate the work of the intelligence engine.

### B. Six-Hour Solana Market Update

**Frequency:** Every six hours  
**Reporting window:** The preceding six-hour period.

Purpose:
- Explain what has changed since the previous update.
- Highlight significant token movements.
- Summarise volume and liquidity developments.
- Identify newly significant intelligence events.
- Include relevant news and contextual developments.

These reports provide shorter rolling updates between Daily Brief publications.

### C. Weekly Ecosystem Review

**Frequency:** Weekly  
**Initial schedule:** Monday, 08:00 UTC.

Purpose:
- Review ecosystem performance over the preceding week.
- Identify sector and token trends.
- Summarise recurring anomalies.
- Highlight persistent liquidity developments.
- Compare weekly market conditions.
- Identify notable ecosystem developments and uncertainties.

## 6.2 Secondary Intelligence Reports

These are focused reports generated from validated observations and qualifying intelligence events.

| Report | Initial frequency | Purpose |
|---|---|---|
| Volume Anomalies | Every 4 hours | Unusual trading activity relative to historical baselines |
| Liquidity Watch | Every 6 hours | Significant liquidity changes and pool risks |
| Market Movers | Every 6 hours | Significant token performance movements |
| Emerging Tokens | Daily | Newly discovered tokens and pools meeting eligibility criteria |
| Significant Price Movements | Event-triggered | Material price movements supported by market data |
| Notable On-chain Activity | Event-triggered or periodic | Significant observable network or DEX activity |
| Token Research | On demand or event-triggered | Deeper analysis of a token when justified |

These frequencies are initial operating targets. They do not require every upstream API to be polled at the same frequency.

The ingestion system should collect data according to source limits, cost and required freshness. The intelligence engine evaluates newly available observations. Reports are generated only when their scheduled window or event criteria are satisfied.

## 6.3 Report Hierarchy

The relationship between reports should be:

1. Raw market and on-chain observations are collected.
2. Deterministic calculations and intelligence detectors identify meaningful developments.
3. Secondary intelligence reports explain focused developments.
4. Primary ecosystem reports synthesise the relevant evidence and secondary reports.
5. Reports are validated, persisted and made publicly available.

This hierarchy reduces duplicated analysis, improves consistency and controls AI generation costs.

## 6.4 Report Structure

Each report should support a structured format appropriate to its type.

Common elements:
- Headline.
- Report type.
- Executive summary.
- Reporting period.
- Publication timestamp.
- Key findings.
- Supporting metrics.
- Relevant tokens, pools and events.
- Historical comparisons where available.
- Interpretation and context.
- Risks and uncertainties.
- Data limitations.
- Source and evidence references.
- Related reports.
- Suggested charts or visualisations where useful.

The Daily Brief should have a more comprehensive editorial structure than a mini report.

## 6.5 Report Generation and Publication Rules

Public editorial reports are automatically generated and published after successful validation.

**Public report generation must not wait for human approval.**

The system must:
- Generate reports from structured research context.
- Validate material numerical claims against evidence.
- Verify evidence references.
- Check reporting-period consistency.
- Check data freshness.
- Record model and prompt versions.
- Preserve generation and validation metadata.
- Store the report in the database.
- Publish it to the public website.
- Assign a permanent URL.
- Make it available to the homepage, feed and archive.

If validation fails or evidence is insufficient, the report must be withheld or appropriately qualified. It must not be published as a fully supported report merely because generation succeeded.

A generation failure must not prevent other independent reports from being generated.

## 6.6 Report Storage and Historical Archive

All generated reports must be persisted in PostgreSQL.

Reports must remain queryable independently of the homepage or current reporting window.

Each report should have:
- A stable identifier.
- A permanent URL or slug.
- Report type.
- Scope.
- Visibility.
- Reporting period.
- Generation timestamp.
- Publication timestamp, where applicable.
- Model and prompt version.
- Validation outcome.
- Publication status.
- Evidence references.
- Related intelligence events.
- Version history where reports are regenerated or materially revised.

The archive must support filtering by report type, date and relevant asset.

---

# 7. Ecosystem-Wide Pool Discovery and Monitoring

## 7.1 Objective

V1's monitoring coverage is limited by its initial watchlist and small number of pools.

V2 must move beyond monitoring only predefined assets and pools.

The system should discover and monitor the broader Solana DEX pool universe through supported data providers.

The goal is to identify significant activity across eligible Solana pools, including pools for tokens that are not already on the platform's watchlist.

## 7.2 Discovery Requirements

The discovery system must:
- Discover pools across supported Solana DEX sources.
- Identify associated token mints.
- Register newly discovered assets and pools.
- Maintain token-to-pool relationships.
- Detect newly created pools.
- Discover additional pools for already-known tokens.
- Track pool activity and availability.
- Avoid duplicate asset and pool records.
- Record provider and discovery provenance.

## 7.3 Pool Eligibility

Literal, guaranteed monitoring of every pool on Solana is not a realistic initial service guarantee.

V2 should aim to discover the broadest practical pool universe supported by available providers, subject to explicit eligibility, provider coverage, rate limits, data quality and capacity.

Eligibility criteria should be configurable and may include:
- Valid token mint and pool identifiers.
- Supported DEX and pool type.
- Minimum available liquidity.
- Minimum trading activity.
- Sufficient data availability.
- Provider reliability.
- Exclusion of known invalid or unsupported pools.

The system must not silently equate discovered pools with fully monitored pools.

## 7.4 Coverage Transparency

Maintain coverage information sufficient to explain:
- Number of discovered pools.
- Number of eligible pools.
- Number actively monitored.
- Number excluded and reasons.
- Last successful observation.
- Provider/source coverage.
- Monitoring failures and stale data.

Where coverage is incomplete, the UI and reports must communicate that limitation.

## 7.5 Monitoring and Intelligence

Eligible pools should be monitored for:
- Trading-volume anomalies.
- Liquidity increases.
- Liquidity withdrawals and deterioration.
- Abnormal price movements.
- Buy/sell volume imbalance where data supports it.
- Unusual trades.
- Newly created or newly active pools.
- Token activity across multiple pools.
- Price and liquidity divergence across pools.
- Significant changes in pool activity.

Pool-level and token-level intelligence must be distinguished.

A token with multiple pools should be analysed using available aggregate token information as well as individual pool information. The system must not incorrectly treat one pool as the complete token market.

---

# 8. Intelligence Engine

The intelligence engine remains deterministic and independent of AI report writing.

## 8.1 Core Responsibilities

- Calculate market metrics.
- Compare current observations with historical baselines.
- Detect significant anomalies.
- Classify events.
- Assign severity and significance.
- Deduplicate related events.
- Preserve evidence and provenance.
- Provide structured inputs to the report generator.

## 8.2 Event Categories

| Category | Examples |
|---|---|
| Price | Significant movement, abnormal volatility |
| Volume | Volume spike, unusual trading activity |
| Liquidity | Liquidity increase, withdrawal, deterioration |
| Trading activity | Buy/sell imbalance, unusual trade |
| Discovery | New pool, newly active token |
| Cross-pool | Divergent prices or liquidity conditions |
| Holder activity | Concentration changes where reliable data exists |
| On-chain | Notable transfers or activity supported by the data source |
| Market-wide | Broad market movements and changes in market breadth |

Each event should contain:
- Event type.
- Asset and/or pool identifiers.
- Detection timestamp.
- Observation period.
- Relevant metrics.
- Historical baseline.
- Severity.
- Significance score or classification.
- Evidence references.
- Detection rule/version.
- Confidence or data-quality information.
- Link to relevant research.

## 8.3 Significance and Deduplication

The platform should not publish every detected event.

It must distinguish between:
- A detected condition.
- A meaningful intelligence event.
- A report-worthy development.

Use configurable significance criteria, deduplication and event grouping to prevent noisy or repetitive reporting.

Related events may be grouped into one report where that improves the reader's understanding.

The platform should preserve underlying events even when they are not individually published.

---

# 9. Market Sentiment

V2 should introduce an evidence-based market sentiment assessment.

Sentiment must not be based solely on an LLM's interpretation of market conditions.

## 9.1 Initial Methodology

Develop a transparent composite indicator using available measurable signals, such as:
- Token market breadth.
- Volume-weighted market breadth.
- SOL and ecosystem performance.
- Liquidity expansion and contraction.
- Trading activity and buy/sell indicators where reliable.
- Positive and negative intelligence events.
- Significant market-wide developments.

The methodology must define the inputs, weighting, observation periods and treatment of missing data.

## 9.2 Output

Suggested classifications:
- Bullish.
- Moderately bullish.
- Neutral.
- Moderately bearish.
- Bearish.

The sentiment result must include:
- Observation period.
- Underlying contributing indicators.
- Explanation of the assessment.
- Data completeness.
- Confidence or limitations.
- Historical comparison where available.

Sentiment should be presented as an analytical summary, not a prediction of future price movement.

Comprehensive social-media sentiment analysis is deferred.

---

# 10. On-chain Activity Intelligence

V2 should expand on-chain reporting, but must distinguish between different types of activity.

## 10.1 DEX Activity

Where data is available:
- DEX transaction activity.
- Pool trade counts.
- Unique trading participants where reliably derivable.
- Buy/sell activity.
- Large trades.
- Changes in trading participation.

## 10.2 Network Activity

Where supported by an appropriate source:
- Network transaction counts.
- Active addresses.
- Significant transfers.
- Notable wallet activity.
- Other meaningful network-level indicators.

The system must not present DEX activity as total Solana network activity.

Solana RPC access alone should not be assumed to provide a complete historical network index. V2 must assess source capability and data coverage before publishing network-wide metrics.

## 10.3 Evidence and Attribution

Wallet-level conclusions must only be made where the underlying data supports them.

For example, large token accounts must not automatically be interpreted as unique wallet owners. Unknown ownership, incomplete indexing and unavailable transaction history must be disclosed.

---

# 11. External News

The existing Intelligence/news functionality should be retained and integrated into the editorial homepage.

Requirements:
- Display relevant Solana and broader crypto news.
- Preserve original publisher attribution.
- Link to the original article.
- Store source and publication metadata.
- Deduplicate repeated stories where practical.
- Distinguish external news from SMIP-generated research.
- Allow reports to reference relevant news as contextual evidence.

SMIP must not simply reproduce external articles. It should provide its own evidence-backed analysis and context.

---

# 12. Subscriber Intelligence Workspace — Future Feature

This is a later phase and must remain separate from the public editorial publication workflow.

## 12.1 Purpose

Registered subscribers should eventually be able to track specific assets, configure personal signals and request research.

Potential capabilities:
- Personal watchlists.
- Token and pool monitoring.
- Custom event thresholds.
- Personal intelligence feeds.
- Notifications.
- On-demand token research.
- Custom report requests.
- Social content generation.
- Private report history.

## 12.2 Review Desk

The existing V1 Review Desk should eventually evolve into a subscriber-oriented workspace.

It should support review of user-controlled outputs, including:
- Custom research requests.
- Social media drafts.
- Telegram publication previews.
- Edits and approval history.
- User-selected publication destinations.

## 12.3 Approval Boundary

There are two distinct workflows:

**Public editorial workflow**
- Automated generation.
- Automated validation.
- Automatic website publication after successful validation.
- No human approval requirement for routine public research.

**Subscriber-controlled distribution workflow**
- User requests or selects content.
- Content is generated or prepared.
- User reviews and edits.
- User explicitly approves external publication.
- Publication is recorded and auditable.

The existing Telegram integration should not be repurposed to automatically distribute every public report.

## 12.4 Authentication & Commercial Scope

- **Initial single-administrator Solana wallet authentication (implemented in V2.4):** Signature-only Solana wallet authentication (Phantom initially, extensible to other Solana wallets) protects internal reports, drafts, withheld reports, the Review Desk, approval actions, and Telegram publishing controls for one configured administrator wallet (`SMIP_ADMIN_WALLET_ADDRESS`). Public research reading remains accessible without login.
- **Future multi-user / subscriber workspace (V2.6):** Multi-user authorization, per-user resource ownership, personal watchlists, alerts, private research requests, and the Subscriber Review Desk will extend the V2.4 wallet-authentication foundation when V2.6 is implemented.
- **Out of current product direction:** Public self-registration, email/password accounts, private-key custody, paid-tier billing, and subscription entitlements are not part of the current product direction.

---

# 13. Data Model and Backend Requirements

V2 should extend the existing V1 schema and services rather than create parallel systems.

The existing database already includes market observations, pools, intelligence events, reports, evidence, approvals, publications, pipeline runs and automated trigger claims.

The implementation must inspect the existing schema before proposing migrations.

## 13.1 Report Metadata

The report model should support the following concepts, whether through existing columns, carefully chosen new columns or structured metadata:

| Field | Purpose |
|---|---|
| report_type | Daily brief, market update, volume anomaly, liquidity watch, etc. |
| scope | Ecosystem, token, pool or user |
| visibility | Public or private |
| publication_status | Unpublished, published or withheld |
| coverage_period | Start and end of the reporting window |
| generated_at | Generation timestamp |
| published_at | Public publication timestamp |
| slug | Stable report URL |
| version | Report revision |
| validation_status | Validation outcome |
| model | Model used |
| prompt_version | Prompt/template version |

The existing V1 report lifecycle and approval model must be reviewed carefully. Public editorial publication should not be forced through an approval state designed for the subscriber workflow.

## 13.2 Report Relationships

Where useful, reports should be associated with:
- Intelligence events.
- Evidence records.
- Assets.
- Pools.
- News items.
- Other reports.
- Reporting periods.

The Daily Brief should be able to reference the secondary reports and intelligence events it synthesises.

## 13.3 Data Integrity

Retain V1 requirements:
- Financial values use exact Decimal/NUMERIC handling.
- Timestamps use UTC.
- Observations retain source provenance.
- Report evidence remains auditable.
- Writes are idempotent.
- Duplicate events and reports are prevented through stable trigger keys and deduplication.
- Historical evidence must not be silently rewritten.

---

# 14. Technical Architecture and Constraints

V2 should build on the completed V1 technology stack.

| Layer | Existing direction |
|---|---|
| Frontend | Next.js, React, TypeScript, Tailwind CSS |
| Backend | Python, FastAPI |
| Database | PostgreSQL |
| ORM and migrations | SQLAlchemy, Alembic |
| Market data | CoinGecko |
| DEX data | GeckoTerminal and supported providers |
| On-chain data | Solana RPC and additional sources where justified |
| AI reporting | Gemini |
| Charts | TradingView Lightweight Charts |
| Scheduling | Existing Python pipeline and systemd scheduling |

## 14.1 Architectural Principles

- Reuse existing V1 provider clients, normalisers, repositories and pipeline infrastructure.
- Extend PostgreSQL first; do not introduce a new analytical database without demonstrated need.
- Keep ingestion, intelligence detection, report generation, validation and publication logically separate.
- Do not allow frontend components to call external market-data providers directly.
- Keep all API secrets server-side.
- Maintain source-specific freshness and coverage metadata.
- Keep report generation bounded and cost-aware.
- Do not introduce Redis, Celery, DuckDB, Kafka or other infrastructure without a specific measured requirement.
- Preserve existing environment configuration and operational deployment.
- Avoid unnecessary rewrites of working V1 functionality.

## 14.2 AI Cost and Reliability

AI calls should be driven by meaningful report triggers, not every ingestion cycle.

Requirements:
- Use structured inputs rather than unrestricted raw provider responses.
- Reuse validated intelligence and secondary reports in primary reports.
- Apply deduplication and idempotency.
- Enforce bounded retries and backoff.
- Record token usage and model metadata.
- Validate numerical claims before publication.
- Avoid unnecessary regeneration.
- Keep model selection configurable.
- Do not silently switch models when a generation fails.

---

# 15. Non-functional Requirements

| Area | Requirement |
|---|---|
| Reliability | Failed jobs must be observable and retryable |
| Data freshness | Source-specific update timestamps must be visible |
| Data quality | Incomplete and stale observations must be identified |
| Accuracy | Material report claims must be evidence-backed |
| Performance | Public pages should remain responsive as the report archive grows |
| Security | Secrets must not be exposed to the browser |
| Auditability | Report generation, validation and publication must be traceable |
| Idempotency | Repeated scheduled triggers must not create duplicate reports |
| Scalability | Pool discovery and monitoring must respect provider limits and capacity |
| Maintainability | Report templates, detection rules and provider integrations must be versioned |
| Recoverability | Operational data and reports must be backed up |
| Accessibility | Editorial pages must remain readable and usable on mobile |

## 15.1 Editorial and Data Integrity Rules

1. Never invent numerical claims.
2. Never present an interpretation as an observed fact.
3. Never describe incomplete pool coverage as complete ecosystem coverage.
4. Never present DEX activity as total network activity.
5. Never infer wallet ownership from account data that does not establish it.
6. Never publish a report with failed material evidence validation.
7. Clearly label stale, incomplete or unavailable information.
8. Preserve source attribution and reporting periods.
9. Do not imply that market sentiment predicts future performance.
10. Clearly communicate uncertainty.

---

# 16. Success Metrics

V2 success should be measured across data coverage, research quality, publication reliability and reader engagement.

## 16.1 Platform Metrics

| Metric | Initial target |
|---|---|
| Scheduled ingestion success | At least 98% |
| Duplicate intelligence events | Below 1% |
| Successful scheduled report generation | At least 95% |
| Published reports with valid evidence references | 100% |
| Published reports with source attribution | 100% |
| Report trigger idempotency | No duplicate publication for the same trigger |
| Public report availability | Every published report has a permanent URL |
| Pool coverage visibility | Coverage and exclusions are measurable and exposed |

Targets should be measured over a defined operating period and adjusted when provider limitations are understood.

## 16.2 Product Metrics

- Daily and weekly active readers.
- Daily Brief readership.
- Reports read per visitor.
- Repeat visitors.
- Report shares.
- Token research page visits.
- Report archive usage.
- Subscriber watchlists created, once implemented.
- Subscriber alert engagement, once implemented.

The most important product signal is repeat consumption of SMIP research.

---

# 17. V2 Implementation Roadmap

V2 should be implemented incrementally on a new `v2` Git branch.

The roadmap is ordered by dependency. The public homepage should not be built around placeholder research while the underlying reporting and data coverage remain incomplete.

Each phase must have a defined verification checkpoint. Work should stop at the checkpoint for review before proceeding to the next phase.

## V2.0 — Product and Architecture Baseline

**Objective:** Establish the V2 implementation contract before changing the application.

Deliverables:
- This PRD accepted as the V2 product source of truth.
- Existing V1 architecture and schema mapped to V2 requirements.
- Report taxonomy and reporting windows defined.
- Public editorial and subscriber workflows separated.
- Pool discovery and monitoring coverage requirements defined.
- V2 branch created from the completed V1 baseline.
- Implementation backlog ordered by dependency.

Verification checkpoint:
- Every major V2 requirement maps to an existing capability, a required change or a deferred feature.
- No unnecessary V1 rewrite is proposed.
- Database and pipeline changes are identified before implementation.

## V2.1 — Ecosystem-Wide Pool Discovery and Coverage

**Objective:** Expand the monitored Solana market beyond the initial V1 watchlist.

Deliverables:
- Supported DEX and pool-source inventory.
- Pool discovery service.
- Asset and pool registration.
- Multi-pool token relationships.
- Discovery provenance.
- Pool eligibility rules.
- Discovery pagination and bounded refresh strategy.
- Monitoring coverage metadata.
- Exclusion and failure tracking.
- Operational coverage reporting.

Verification checkpoint:
- The system discovers and registers pools beyond the existing watchlist.
- Duplicate assets and pools are prevented.
- Eligible and excluded pools can be distinguished.
- Coverage, last observation and exclusion reasons are queryable.
- Provider limits and incomplete coverage are handled explicitly.

**Important:** Do not claim complete Solana pool coverage unless the actual data sources establish it.

## V2.2 — Expanded Intelligence Engine

**Objective:** Make meaningful intelligence detection work across the discovered eligible pool universe.

Deliverables:
- Volume anomaly detection across eligible pools.
- Liquidity increase and withdrawal detection.
- Price movement detection.
- New pool and emerging activity detection.
- Cross-pool comparisons.
- Token-level aggregation where supported.
- Improved event grouping and deduplication.
- Significance classification.
- Event evidence and provenance.
- Monitoring observability.

Verification checkpoint:
- Controlled datasets produce expected events.
- Events are associated with the correct tokens and pools.
- Repeated observations do not create duplicate events.
- Detection works beyond the original SOL/USDC pool.
- Unsupported calculations are not presented as valid findings.

## V2.3 — Hierarchical Reporting Engine

**Objective:** Introduce the new report taxonomy and automatic public editorial publication.

Deliverables:
- Report type and scope support.
- Reporting-period support.
- Secondary report templates.
- Six-hour market update.
- Volume anomaly reports.
- Liquidity Watch reports.
- Market Movers reports.
- Emerging Token reports.
- Daily Brief synthesis.
- Weekly Ecosystem Review.
- Report relationships and related-event references.
- Validation and publication lifecycle.
- Permanent report URLs.
- Historical report querying.
- Generation usage and cost metadata.

Verification checkpoint:
- Secondary reports can be generated from actual validated observations.
- The Daily Brief synthesises the preceding 24-hour period and relevant mini reports.
- Six-hour updates use their own rolling reporting windows.
- Reports are persisted and queryable.
- Validated public reports publish automatically without entering the subscriber approval workflow.
- Failed validation results in withholding or appropriate qualification.
- Duplicate triggers do not create duplicate publications.

## V2.4 — Research-First Editorial Homepage, Archive and Administrator Wallet Authentication

**Objective:** Transform the public website into the research publication experience while protecting administrative reporting workflows with single-administrator Solana wallet authentication.

Deliverables:
- New editorial homepage (`/`), with V1 Market Overview dashboard restored under `/markets`.
- Daily Brief lead story.
- Latest research feed.
- Market Movers section.
- Volume Anomalies section.
- Liquidity Watch section.
- Emerging Tokens section.
- External news section.
- Sentiment section, subject to methodology readiness (`not_implemented` until V2.5).
- On-chain activity section, subject to data readiness (`not_implemented` until V2.5).
- Compact market snapshot.
- Report archive and filtering (server-enforced public-only for visitors; complete archive gated to authenticated administrator).
- Permanent report reader pages (`/reports/{slug}` and UUID compatibility).
- Single-administrator Solana wallet authentication foundation (Migration `0013_admin_wallet_auth`, Ed25519 SIWS signature verification, PostgreSQL-backed one-time challenges and revocable sessions, `HttpOnly` cookies, CSRF/Origin validation) protecting internal reports, Review Desk, approvals, and Telegram publishing.
- Responsive desktop and mobile layouts.

Verification checkpoint:
- The homepage prioritises published research over dashboard metrics.
- Newly published reports appear in the feed.
- The Daily Brief occupies the lead position.
- Each report opens its permanent URL.
- Existing Markets (including V1 Market Overview), token, pool and Intelligence functionality remains accessible.
- Missing or stale content is clearly labelled.
- The homepage does not depend on frontend-side assembly of raw market data.
- Public visitors can access only validated published public reports; internal reports, drafts, withheld reports, Review Desk, approvals, and Telegram endpoints require the authenticated administrator wallet.

## V2.5 — Market Sentiment and On-chain Intelligence

**Objective:** Expand the analytical depth of ecosystem reporting.

Deliverables:
- Documented sentiment methodology.
- Composite sentiment calculation.
- Sentiment history and contributing indicators.
- DEX activity reporting.
- Network activity source assessment.
- Supported notable transfer and wallet activity.
- Data coverage and attribution safeguards.
- Report integration.

Verification checkpoint:
- Sentiment can be reproduced from documented inputs.
- Missing data does not silently distort the result.
- DEX and network activity are clearly distinguished.
- Wallet-level claims are supported by appropriate evidence.
- Reports explain limitations.

## V2.6 — Subscriber Intelligence Workspace

**Objective:** Introduce personalised intelligence and user-controlled distribution by extending the V2.4 wallet-authentication foundation to multiple authorised subscribers.

Deliverables:
- Multi-user / subscriber authorisation and per-user data ownership (extending the V2.4 Solana wallet-authentication foundation; no public self-registration or email/password accounts).
- User watchlists.
- Token and pool tracking.
- Personal intelligence feed.
- Configurable alerts.
- Research requests.
- Private report visibility.
- Subscriber Review Desk.
- Social content preparation.
- User-controlled Telegram publication.
- Audit history.

Verification checkpoint:
- Users can only access their own private research and settings.
- Public reports remain independent of subscriber workflows.
- External publishing requires explicit user approval.
- Telegram distribution remains separate from automated public website publication.

## V2.7 — Hardening and Production Readiness

**Objective:** Validate the completed V2 experience under realistic operating conditions.

Deliverables:
- End-to-end pipeline tests.
- Data coverage and quality checks.
- Report generation and validation tests.
- Publication idempotency tests.
- Homepage and report archive performance checks.
- Security review, including API and authentication rate limiting (required before public internet exposure).
- Expired authentication challenge and session row cleanup/pruning.
- Failure recovery checks.
- Operational monitoring.
- Backup and restore verification.
- Documentation and deployment updates.

Verification checkpoint:
- Scheduled ingestion and reporting operate reliably.
- Reports remain evidence-backed.
- Failures are visible and recoverable.
- Public pages remain responsive.
- No public report can be accidentally published through the subscriber workflow.
- Operational documentation reflects the actual deployment.

---

# 18. Implementation Rules for the V2 Branch

The following rules govern development.

1. V1 is considered complete. V2 must build on it rather than reopen completed work without a demonstrated reason.
2. Inspect the relevant existing implementation before proposing new tables, services or endpoints.
3. Reuse existing provider clients, database repositories, report validation and pipeline infrastructure wherever practical.
4. Avoid parallel implementations of functionality that already exists.
5. Keep implementation phases focused and verifiable.
6. Do not implement future subscriber functionality ahead of its roadmap phase.
7. Do not introduce new infrastructure without a concrete requirement.
8. Do not change working V1 behaviour without explaining the impact.
9. Preserve `.env` and existing secrets/configuration.
10. Financial precision, UTC timestamps, provenance and idempotency remain mandatory.
11. Do not automatically send public reports to Telegram or other external channels.
12. Do not begin a later phase until the current phase has passed its verification checkpoint and has been reviewed.

---

# 19. Explicitly Deferred Scope

The following are not part of the initial V2 public research implementation:

- Trading execution.
- Wallet connections for trading *(note: signature-only Solana wallet login without transactions or private-key custody is implemented in V2.4 for administrator access)*.
- Public self-registration, email/password accounts, and private-key custody.
- Price prediction models.
- Cross-chain analytics.
- Advanced wash-trading attribution.
- Comprehensive social-media sentiment.
- Dedicated RWA analytics.
- Complex billing and subscription infrastructure.
- Automatic public-report distribution to Telegram.
- Direct X or LinkedIn integrations.
- Guaranteed indexing of every Solana transaction or every pool.

These may be reconsidered when the core research publication demonstrates value and the required data sources and business case are established.

---

# 20. Final Product Definition

SMIP V2 is a **Solana research publication platform backed by an ecosystem-wide market intelligence engine**.

Its public experience is built around automatically generated, evidence-backed research.

The Daily Brief tells the broader story of the Solana ecosystem over the preceding 24 hours. Six-hour updates explain shorter-term developments. Secondary reports provide focused analysis of unusual volume, liquidity changes, market movers, emerging tokens and other significant activity.

The intelligence engine discovers and monitors eligible pools, calculates measurable changes, identifies significant events and preserves their evidence. The reporting engine synthesises this information into readable research. The publication layer stores and presents the reports through a permanent, searchable archive and editorial homepage.

The existing market dashboard remains available as an analytical tool, but it is no longer the primary product experience.

The future subscriber workspace adds personalised monitoring, custom research and user-controlled social publishing without interfering with the automated public editorial workflow.

**The defining outcome of V2 is simple: when someone visits SMIP, they should be able to understand what is happening across the Solana ecosystem by reading the research—not by having to interpret a dashboard themselves.**