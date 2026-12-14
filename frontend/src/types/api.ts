/**
 * Strict TypeScript interfaces mirroring SMIP FastAPI Pydantic v2 schemas
 * (`backend/api/schemas.py`).
 *
 * Financial quantities are serialized by FastAPI/Pydantic v2 as exact decimal
 * strings (never floats) and may be `null` when a provider does not supply them.
 * Timestamps are ISO-8601 UTC strings.
 */

export interface HealthResponse {
  status: string;
  database: string;
  latency_ms: number;
  timestamp: string;
}

export interface TokenMarketSnapshot {
  id: number;
  asset_id: string;
  ingestion_run_id: string | null;
  raw_api_response_id: number | null;
  aggregated_price_usd: string | null;
  aggregated_market_cap_usd: string | null;
  aggregated_fdv_usd: string | null;
  aggregated_volume_24h_usd: string | null;
  price_change_24h_pct: string | null;
  source: string;
  observed_at: string;
  ingested_at: string;
}

export interface PoolSnapshot {
  id: number;
  pool_id: string;
  ingestion_run_id: string | null;
  raw_api_response_id: number | null;
  pool_base_price_usd: string | null;
  pool_quote_price_usd: string | null;
  pool_liquidity_usd: string | null;
  pool_volume_24h_usd: string | null;
  pool_volume_1h_usd: string | null;
  pool_fdv_usd: string | null;
  pool_market_cap_usd: string | null;
  buys_24h: number | null;
  sells_24h: number | null;
  unique_traders_24h: number | null;
  price_change_24h_pct: string | null;
  locked_liquidity_pct: string | null;
  source: string;
  observed_at: string;
  ingested_at: string;
}

export interface DexSummary {
  id: string;
  slug: string;
  name: string;
}

export interface AssetSummary {
  id: string;
  mint_address: string;
  coingecko_id: string | null;
  symbol: string | null;
  name: string | null;
  decimals: number | null;
  total_supply: string | null;
  is_active: boolean;
  latest_market_snapshot: TokenMarketSnapshot | null;
}

export interface PoolSummary {
  id: string;
  pool_address: string;
  network: string;
  name: string | null;
  pool_fee_pct: string | null;
  pool_created_at: string | null;
  dex: DexSummary | null;
  latest_snapshot: PoolSnapshot | null;
}

export type IntelligenceSeverity = "info" | "warning" | "critical";

export interface IntelligenceEvent {
  id: string;
  asset_id: string | null;
  pool_id: string | null;
  event_type: string;
  severity: IntelligenceSeverity | string;
  title: string;
  summary: string | null;
  metrics_json: Record<string, unknown>;
  source: string;
  dedupe_key: string;
  significance_tier?: string | null;
  significance_score?: string | null;
  detected_at: string;
  created_at: string;
}

export interface MarketOverviewResponse {
  /** Response generation timestamp from FastAPI (not necessarily the latest snapshot observation time). */
  as_of: string;
  assets: AssetSummary[];
  pools: PoolSummary[];
  recent_events: IntelligenceEvent[];
}

export interface PaginationMeta {
  total: number;
  limit: number;
  offset: number;
}

export interface PaginatedResponse<T> {
  items: T[];
  pagination: PaginationMeta;
}

export interface AssetPoolLink {
  pool_id: string;
  pool_address: string;
  name: string | null;
  network: string;
  dex: DexSummary | null;
  /** 0 = base token, 1 = quote token, null = unspecified */
  token_position: number | null;
  latest_snapshot: PoolSnapshot | null;
}

export interface PoolAssetLink {
  asset_id: string;
  mint_address: string;
  symbol: string | null;
  name: string | null;
  decimals: number | null;
  /** 0 = base token, 1 = quote token, null = unspecified */
  token_position: number | null;
}

export interface PoolDetailResponse extends PoolSummary {
  assets: PoolAssetLink[];
}

export type OhlcvTimeframe = "minute" | "hour" | "day";

export interface OhlcvCandle {
  id: number;
  pool_id: string;
  raw_api_response_id: number | null;
  timeframe: OhlcvTimeframe | string;
  open_time: string;
  open: string;
  high: string;
  low: string;
  close: string;
  pool_volume_usd: string;
  source: string;
  ingested_at: string;
}

export interface PoolTrade {
  id: number;
  pool_id: string;
  raw_api_response_id: number | null;
  external_trade_id: string;
  tx_hash: string;
  block_number: number | null;
  tx_from_address: string | null;
  kind: "buy" | "sell" | string;
  from_token_address: string | null;
  to_token_address: string | null;
  from_token_amount: string | null;
  to_token_amount: string | null;
  price_from_usd: string | null;
  price_to_usd: string | null;
  pool_volume_usd: string | null;
  is_anomalous: boolean;
  traded_at: string;
  source: string;
  ingested_at: string;
}

export interface NewsItem {
  id: number;
  raw_api_response_id: number | null;
  url: string;
  title: string;
  source_name: string | null;
  author: string | null;
  image_url: string | null;
  item_type: string | null;
  related_coin_ids: string[];
  published_at: string | null;
  source: string;
  ingested_at: string;
}

export interface AssetDetailResponse extends AssetSummary {
  pools: AssetPoolLink[];
  recent_events: IntelligenceEvent[];
  recent_news: NewsItem[];
}

export type ReportScope = "ecosystem" | "market" | "asset" | "pool";
export type ReportStatus = "draft" | "in_review" | "approved" | "rejected" | "published";
export type ReportType =
  | "daily_brief"
  | "market_update_6h"
  | "weekly_review"
  | "volume_anomalies"
  | "liquidity_watch"
  | "market_movers"
  | "emerging_tokens"
  | "price_movement"
  | "onchain_activity"
  | "token_research"
  | "legacy_v1";
export type ReportVisibility = "public" | "internal" | "private";
export type PublicationStatus = "unpublished" | "published" | "withheld";
export type ValidationStatus = "pending" | "passed" | "failed" | "legacy_unverified";
export type ReportFreshness = "current" | "historical_stale";
export type ReportConfidence = "low" | "medium" | "high";
export type ReviewDecision = "approved" | "changes_requested" | "rejected";

export interface ReportNumericClaim {
  metric: string;
  value: string;
  unit: string;
  evidence_id: string;
  evidence_field: string;
  display_precision?: number | null;
}

export interface ReportObservation {
  statement: string;
  classification: "fact" | "interpretation" | string;
  evidence_ids: string[];
  numeric_claims?: ReportNumericClaim[];
}

export interface ReportJsonContent {
  title?: string;
  scope?: ReportScope | string;
  report_freshness?: ReportFreshness | string;
  generated_at?: string;
  as_of?: string;
  earliest_evidence_at?: string | null;
  latest_evidence_at?: string | null;
  executive_summary?: string;
  market_conditions?: string;
  key_observations?: ReportObservation[];
  positive_developments?: ReportObservation[];
  risk_factors?: ReportObservation[];
  intelligence_events?: ReportObservation[];
  limitations?: string[];
  confidence?: ReportConfidence | string;
  evidence_references?: string[];
  [key: string]: unknown;
}

export interface ReportEvidence {
  id: number;
  report_id: string;
  evidence_type: string;
  source: string;
  record_id: string | null;
  observed_at: string | null;
  ingested_at: string | null;
  ingestion_run_id: string | null;
  evidence_snapshot: Record<string, unknown>;
  source_url: string | null;
  created_at: string;
}

export interface ReportApproval {
  id: string;
  report_id: string;
  reviewer: string;
  decision: ReviewDecision | string;
  notes: string | null;
  decided_at: string;
}

export interface AiReportSummary {
  id: string;
  scope_type: ReportScope | string;
  asset_id: string | null;
  pool_id: string | null;
  status: ReportStatus | string;
  report_type?: ReportType | string;
  visibility?: ReportVisibility | string;
  publication_status?: PublicationStatus | string;
  validation_status?: ValidationStatus | string;
  slug?: string | null;
  version?: number;
  coverage_start_at?: string | null;
  coverage_end_at?: string | null;
  published_at?: string | null;
  title: string;
  model_name: string;
  prompt_version: string | null;
  generated_at: string;
  updated_at: string;
}

export interface ReportRelation {
  id: number;
  report_id: string;
  relation_type:
    | "synthesises_report"
    | "references_event"
    | "covers_asset"
    | "covers_pool"
    | "references_news"
    | string;
  related_report_id: string | null;
  related_report_slug: string | null;
  related_report_title: string | null;
  related_report_type: string | null;
  intelligence_event_id: string | null;
  asset_id: string | null;
  pool_id: string | null;
  news_item_id: number | null;
  created_at: string;
}

export type TelegramDestination = "channel" | "private_chat";

export interface ReportPublication {
  id: string;
  report_id: string;
  channel: string;
  destination: TelegramDestination | string;
  status: "pending" | "published" | "failed" | string;
  external_ref: string | null;
  published_at: string | null;
  error_message: string | null;
  created_at: string;
}

export interface AiReportDetail extends AiReportSummary {
  report_json: ReportJsonContent;
  validation_errors_json?: unknown[];
  evidence: ReportEvidence[];
  approvals: ReportApproval[];
  publications?: ReportPublication[];
  relations?: ReportRelation[];
}

export interface ReportReviewActionResponse {
  report: AiReportDetail;
  approval: ReportApproval | null;
}

export interface TelegramStatusResponse {
  channel: string;
  configured: boolean;
  bot_token_configured: boolean;
  destination_configured: boolean;
  channel_configured: boolean;
  private_chat_configured: boolean;
}

export interface ReportPublishResponse {
  report: AiReportDetail;
  publication: ReportPublication;
}

// --- V2.4 Editorial Homepage & Readiness Envelope Types ---

export type EditorialSectionStatus =
  | "available"
  | "empty"
  | "stale"
  | "unavailable"
  | "not_implemented";

export interface EditorialSectionEnvelope<T> {
  section_status: EditorialSectionStatus;
  data: T | null;
  as_of: string | null;
  freshness_sla_minutes: number | null;
  status_reason: string | null;
  coverage_note: string | null;
}

export interface EditorialRelatedReportLink {
  report_id: string | null;
  slug: string | null;
  title: string | null;
  report_type: string | null;
}

export interface EditorialReportCard {
  id: string;
  slug: string | null;
  report_type: ReportType | string;
  scope_type: ReportScope | string;
  title: string;
  executive_summary: string | null;
  key_highlights?: string[];
  confidence: string | null;
  report_freshness: string | null;
  limitations: string[];
  coverage_start_at: string | null;
  coverage_end_at: string | null;
  published_at: string | null;
  generated_at: string;
  version: number;
  related_reports: EditorialRelatedReportLink[];
}

export interface EditorialMarketMoverItem {
  asset_id: string;
  mint_address: string;
  symbol: string | null;
  name: string | null;
  aggregated_price_usd: string | null;
  price_change_24h_pct: string | null;
  aggregated_volume_24h_usd: string | null;
  observed_at: string;
  source: string;
}

export interface EditorialMarketMoversData {
  items: EditorialMarketMoverItem[];
  latest_report_slug: string | null;
  latest_report_title: string | null;
}

export interface EditorialEventItem {
  id: string;
  event_type: string;
  severity: string;
  significance_tier: string | null;
  significance_score: string | null;
  title: string;
  summary: string | null;
  detected_at: string;
}

export interface EditorialEventSectionData {
  events: EditorialEventItem[];
  latest_report_slug: string | null;
  latest_report_title: string | null;
}

export interface EditorialEmergingPoolItem {
  pool_id: string;
  pool_address: string;
  name: string | null;
  dex_name: string | null;
  monitoring_status: string;
  monitoring_tier: number | null;
  discovery_source: string;
  discovered_at: string;
  pool_liquidity_usd: string | null;
  pool_volume_24h_usd: string | null;
}

export interface EditorialEmergingTokensData {
  pools: EditorialEmergingPoolItem[];
  latest_report_slug: string | null;
  latest_report_title: string | null;
}

export interface EditorialNewsItem {
  id: number;
  url: string;
  title: string;
  source_name: string | null;
  published_at: string | null;
  source: string;
  ingested_at: string;
}

export interface EditorialCompactMarketSnapshotData {
  sol_price_usd: string | null;
  sol_price_change_24h_pct: string | null;
  sol_market_cap_usd: string | null;
  sol_volume_24h_usd: string | null;
  tracked_assets_count: number;
  breadth_advancing: number;
  breadth_declining: number;
  breadth_unchanged: number;
  monitored_pools_count: number;
  eligible_pools_count: number;
  probation_pools_count: number;
  discovered_pools_count: number;
  is_exhaustive_coverage: boolean;
}

export type LeadEditionSelectionMode = "primary" | "secondary_fallback" | "empty";

export interface EditorialLeadEditionData {
  selection_mode: LeadEditionSelectionMode;
  lead_edition: EditorialReportCard | null;
  previous_edition: EditorialReportCard | null;
  primary_unavailable_note: string | null;
}

export interface EditorialHomepageResponse {
  as_of: string;
  coverage_note: string;
  lead_edition: EditorialSectionEnvelope<EditorialLeadEditionData>;
  lead_daily_brief: EditorialSectionEnvelope<EditorialReportCard>;
  latest_research: EditorialSectionEnvelope<EditorialReportCard[]>;
  market_movers: EditorialSectionEnvelope<EditorialMarketMoversData>;
  volume_anomalies: EditorialSectionEnvelope<EditorialEventSectionData>;
  liquidity_watch: EditorialSectionEnvelope<EditorialEventSectionData>;
  emerging_tokens: EditorialSectionEnvelope<EditorialEmergingTokensData>;
  ecosystem_news: EditorialSectionEnvelope<EditorialNewsItem[]>;
  market_sentiment: EditorialSectionEnvelope<Record<string, unknown>>;
  onchain_activity: EditorialSectionEnvelope<Record<string, unknown>>;
  compact_market_snapshot: EditorialSectionEnvelope<EditorialCompactMarketSnapshotData>;
}

// --- V2.4 Administrator Solana Wallet Authentication Types ---

export interface AuthChallengeResponse {
  challenge_id: string;
  wallet_address: string;
  nonce: string;
  domain: string;
  origin: string;
  message: string;
  issued_at: string;
  expires_at: string;
}

export type AuthRole = "admin" | "subscriber" | "public";

export interface AuthSessionResponse {
  authenticated: boolean;
  role: AuthRole;
  user_id?: string | null;
  wallet_address: string | null;
  display_label?: string | null;
  expires_at: string | null;
  csrf_token: string | null;
  auth_configured: boolean;
}

// --- V2.5 Market Sentiment & On-Chain Activity Types ---

export type SentimentStatus = "computed" | "insufficient_data";

export type SentimentClassification =
  | "bearish"
  | "moderately_bearish"
  | "neutral"
  | "moderately_bullish"
  | "bullish";

export type SentimentConfidence = "low" | "medium" | "high";

export type OnchainActivityScope = "dex_aggregate" | "network";

export interface SentimentCoverageMetadata {
  tracked_assets_total?: number;
  eligible_breadth_assets_count?: number;
  breadth_coverage_ratio?: string;
  monitored_eligible_pools_total?: number;
  fresh_pools_observed_count?: number;
  dex_pool_coverage_ratio?: string;
  matched_liquidity_cohort_pools_count?: number;
  matched_cohort_ratio?: string;
  deep_detail_pools_observed_count?: number;
  is_exhaustive?: boolean;
  coverage_disclosure?: string;
  [key: string]: unknown;
}

export interface MarketSentimentSnapshot {
  id: number;
  computed_at: string;
  window_start: string;
  window_end: string;
  methodology_version: string;
  status: SentimentStatus;
  composite_score: string | null;
  classification: SentimentClassification | null;
  pillar_completeness: string;
  confidence: SentimentConfidence;
  contributing_indicators: Record<string, unknown>;
  coverage_metadata: SentimentCoverageMetadata;
  limitations: string[];
  created_at: string;
}

export interface MarketSentimentLatestResponse {
  section_status: EditorialSectionStatus;
  as_of: string | null;
  freshness_sla_minutes: number;
  is_stale: boolean;
  status_reason: string | null;
  coverage_note: string | null;
  snapshot: MarketSentimentSnapshot | null;
}

export interface DexAggregateMetricsPayload {
  active_monitored_eligible_pools_total?: number;
  fresh_pools_observed_count?: number;
  total_volume_24h_usd?: string | null;
  total_volume_1h_usd?: string | null;
  buys_24h_count?: number;
  sells_24h_count?: number;
  total_txns_24h_count?: number;
  buy_transaction_share?: string | null;
  buy_transaction_share_semantics?: string;
  total_two_sided_liquidity_usd?: string | null;
  matched_cohort_pool_count?: number;
  matched_liquidity_change_pct?: string | null;
}

export interface ObservedTradesWindowPayload {
  observed_trade_count?: number;
  observed_pool_count?: number;
  buy_volume_usd?: string;
  sell_volume_usd?: string;
  total_observed_trade_volume_usd?: string;
  provider_flagged_anomalous_trade_count?: number;
  smip_anomalous_trade_count?: number;
  smip_anomalous_volume_usd?: string;
  distinct_observed_tx_signers?: number;
  tx_signer_semantics?: string;
}

export interface NetworkThroughputPayload {
  total_tps?: string | null;
  slots_per_second?: string | null;
  sample_count?: number;
  expected_sample_count?: number;
  discarded_invalid_sample_count?: number;
  total_sample_period_secs?: number;
  total_transactions?: number;
  latest_sample_slot?: number | null;
  includes_consensus_vote_transactions?: boolean;
}

export interface NetworkEpochPayload {
  epoch?: number | null;
  slot_index?: number | null;
  slots_in_epoch?: number | null;
  epoch_progress_pct?: string | null;
  absolute_slot?: number | null;
  block_height?: number | null;
  transaction_count?: number | null;
}

export interface OnchainActivitySnapshot {
  id: number;
  computed_at: string;
  window_start: string;
  window_end: string;
  activity_scope: OnchainActivityScope;
  source_provider: string;
  is_exhaustive: boolean;
  is_stale: boolean;
  metrics_json: {
    dex_aggregate?: DexAggregateMetricsPayload;
    observed_pool_trades?: {
      window_24h?: ObservedTradesWindowPayload;
      window_6h?: ObservedTradesWindowPayload;
    };
    throughput?: NetworkThroughputPayload;
    epoch_telemetry?: NetworkEpochPayload;
    [key: string]: unknown;
  };
  coverage_metadata: Record<string, unknown>;
  limitations: string[];
  created_at: string;
}

export interface OnchainActivityScopeLatest {
  section_status: EditorialSectionStatus;
  activity_scope: OnchainActivityScope;
  as_of: string | null;
  freshness_sla_minutes: number;
  is_stale: boolean;
  status_reason: string | null;
  coverage_note: string | null;
  snapshot: OnchainActivitySnapshot | null;
}

export interface OnchainActivityLatestResponse {
  as_of: string;
  freshness_sla_minutes: number;
  dex_aggregate: OnchainActivityScopeLatest;
  network: OnchainActivityScopeLatest;
  deferred_metrics_note: string;
}

// --- V2.6-C2 Subscriber Workspace Types ---

export const SUPPORTED_INTELLIGENCE_EVENT_TYPES = [
  "aggregated_price_move_1h",
  "aggregated_price_move_24h",
  "aggregated_price_move_7d",
  "aggregated_volatility_spike",
  "anomalous_trade",
  "emerging_pool_activity",
  "liquidity_shift",
  "orderflow_imbalance",
  "pool_snapshot_volume_spike",
  "pool_volume_spike",
  "price_dislocation",
  "token_multi_pool_activity",
  "tracked_pool_liquidity_comparison",
  "tracked_pool_price_divergence",
  "unclassified_holder_concentration",
  "wallet_owner_concentration",
] as const;

export type SupportedIntelligenceEventType =
  (typeof SUPPORTED_INTELLIGENCE_EVENT_TYPES)[number];

export interface WatchlistItem {
  id: string;
  target_type: "asset" | "pool";
  asset_id: string | null;
  pool_id: string | null;
  asset_symbol: string | null;
  asset_name: string | null;
  asset_mint_address: string | null;
  pool_name: string | null;
  pool_address: string | null;
  pool_monitoring_status: string | null;
  notes: string | null;
  created_at: string;
}

export interface WorkspaceFeedResponse {
  watched_targets_count: number;
  items: IntelligenceEvent[];
  pagination: PaginationMeta;
}

export interface AlertRule {
  id: string;
  asset_id: string | null;
  pool_id: string | null;
  event_types: string[];
  min_severity: IntelligenceSeverity;
  min_significance_score: string | null;
  is_enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface AlertRuleDeleteResponse {
  rule_id: string;
  outcome: "deleted" | "disabled";
}

export interface AlertDelivery {
  id: number;
  rule_id: string;
  intelligence_event_id: string;
  event_type: string;
  severity: string;
  significance_tier: string | null;
  significance_score: string | null;
  title: string;
  summary: string | null;
  detected_at: string;
  triggered_at: string;
  acknowledged: boolean;
  acknowledged_at: string | null;
  matched_snapshot: Record<string, unknown>;
}

export interface AlertAcknowledgementResponse {
  delivery_id: number;
  acknowledged_at: string;
  created: boolean;
}

// --- V2.6-C3 Private Research Requests & Subscriber Review Desk Types ---

export type ResearchRequestReportType =
  | "token_research"
  | "price_movement"
  | "onchain_activity";

export type ResearchRequestScopeType = "asset" | "pool" | "ecosystem";

export type ResearchRequestStatus = "pending" | "claimed" | "completed" | "failed";

export interface ResearchRequest {
  id: string;
  quota_date_utc: string;
  client_idempotency_key: string;
  report_type: ResearchRequestReportType;
  scope_type: ResearchRequestScopeType;
  asset_id: string | null;
  asset_symbol: string | null;
  asset_name: string | null;
  asset_mint_address: string | null;
  pool_id: string | null;
  pool_name: string | null;
  pool_address: string | null;
  custom_instructions: string | null;
  status: ResearchRequestStatus;
  attempts: number;
  max_attempts: number;
  next_retry_after: string | null;
  resulting_report_id: string | null;
  resulting_report_title: string | null;
  resulting_report_status: string | null;
  resulting_report_validation_status: string | null;
  failure_kind: "transient" | "permanent" | null;
  error_message: string | null;
  created_at: string;
  completed_at: string | null;
}

export interface ResearchRequestSubmitResponse {
  created: boolean;
  daily_quota: number;
  used_today_utc: number;
  remaining_today_utc: number;
  request: ResearchRequest;
}

export interface ResearchRequestListResponse {
  daily_quota: number;
  used_today_utc: number;
  remaining_today_utc: number;
  items: ResearchRequest[];
  pagination: PaginationMeta;
}

export interface SubscriberTelegramPreview {
  report_id: string;
  preview_html: string;
  uses_custom_draft: boolean;
  character_count: number;
  max_length: number;
  publishing_available: boolean;
  publishing_status_reason: string;
}

export interface SubscriberTelegramStatus {
  verified_destinations_supported: boolean;
  status: "verification_workflow_pending_approval";
  destinations: Array<Record<string, unknown>>;
  note: string;
}

// --- V2.6 Admin Subscriber Allowlist Management Types ---

export interface AdminUserRecord {
  id: string;
  wallet_address: string;
  role: "admin" | "subscriber";
  display_label: string | null;
  is_active: boolean;
  is_bootstrap_admin: boolean;
  deactivated_at: string | null;
  created_at: string;
  updated_at: string;
}
