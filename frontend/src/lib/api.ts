/**
 * Environment-configured client for the SMIP FastAPI backend.
 *
 * Architectural invariant: the frontend NEVER calls CoinGecko, GeckoTerminal,
 * or Solana RPC directly. All market data flows exclusively through SMIP's
 * PostgreSQL-backed FastAPI endpoints.
 */

import type {
  AdminUserRecord,
  AiReportDetail,
  AiReportSummary,
  AlertAcknowledgementResponse,
  AlertDelivery,
  AlertRule,
  AlertRuleDeleteResponse,
  AssetDetailResponse,
  AssetPoolLink,
  AssetSummary,
  AuthChallengeResponse,
  AuthSessionResponse,
  EditorialHomepageResponse,
  EditorialSectionEnvelope,
  HealthResponse,
  IntelligenceEvent,
  IntelligenceSeverity,
  MarketOverviewResponse,
  MarketSentimentLatestResponse,
  NewsItem,
  OhlcvCandle,
  OhlcvTimeframe,
  OnchainActivityLatestResponse,
  PaginatedResponse,
  PoolDetailResponse,
  PoolSummary,
  PoolTrade,
  PublicationStatus,
  ReportPublishResponse,
  ReportReviewActionResponse,
  ReportScope,
  ReportStatus,
  ReportType,
  ReportVisibility,
  ResearchRequestListResponse,
  ResearchRequestReportType,
  ResearchRequestScopeType,
  ResearchRequestStatus,
  ResearchRequestSubmitResponse,
  SubscriberTelegramPreview,
  SubscriberTelegramStatus,
  TelegramDestination,
  TelegramStatusResponse,
  TokenMarketSnapshot,
  WatchlistItem,
  WorkspaceFeedResponse,
} from "@/types/api";

const DEFAULT_API_BASE_URL = "http://127.0.0.1:8000";

// Strictly in-memory CSRF token populated by authoritative backend auth responses.
// Never stored in localStorage or sessionStorage.
let memoryCsrfToken: string | null = null;

export function setMemoryCsrfToken(token: string | null): void {
  memoryCsrfToken = token && token.trim().length > 0 ? token.trim() : null;
}

export function getApiBaseUrl(): string {
  const configured = process.env.NEXT_PUBLIC_API_BASE_URL?.trim();
  const base = configured && configured.length > 0 ? configured : DEFAULT_API_BASE_URL;
  return base.replace(/\/+$/, "");
}

export class ApiError extends Error {
  readonly status: number | null;
  readonly endpoint: string;

  constructor(message: string, { status, endpoint }: { status: number | null; endpoint: string }) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.endpoint = endpoint;
  }
}

function buildQuery(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    const str = String(value).trim();
    if (str.length === 0) continue;
    search.set(key, str);
  }
  const qs = search.toString();
  return qs.length > 0 ? `?${qs}` : "";
}

async function requestJson<T>(
  path: string,
  arg:
    | AbortSignal
    | { method?: "GET" | "POST" | "PATCH" | "DELETE"; body?: unknown; signal?: AbortSignal } = {}
): Promise<T> {
  const options =
    arg instanceof AbortSignal ? { signal: arg } : arg;
  const url = `${getApiBaseUrl()}${path}`;
  const method = options.method ?? "GET";
  let response: Response;
  try {
    const headers: Record<string, string> = {
      Accept: "application/json",
      ...(options.body !== undefined ? { "Content-Type": "application/json" } : {}),
    };
    if (method !== "GET" && memoryCsrfToken) {
      headers["X-CSRF-Token"] = memoryCsrfToken;
    }
    response = await fetch(url, {
      method,
      headers,
      credentials: "include",
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      cache: "no-store",
      signal: options.signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    throw new ApiError(
      `Unable to reach the SMIP API at ${getApiBaseUrl()}. Verify the FastAPI server is running.`,
      { status: null, endpoint: path }
    );
  }

  if (!response.ok) {
    let detail = `Request failed with HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body?.detail === "string" && body.detail.trim().length > 0) {
        detail = body.detail;
      } else if (Array.isArray(body?.detail) && body.detail.length > 0) {
        const first = body.detail[0] as { msg?: unknown };
        if (typeof first?.msg === "string") {
          detail = first.msg;
        }
      }
    } catch {
      // Fall back to generic status message when response body is not JSON.
    }
    throw new ApiError(detail, { status: response.status, endpoint: path });
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export async function fetchApiHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/health", signal);
}

export async function fetchMarketOverview(
  options: { eventsLimit?: number; signal?: AbortSignal } = {}
): Promise<MarketOverviewResponse> {
  const qs = buildQuery({ events_limit: options.eventsLimit ?? 10 });
  return requestJson<MarketOverviewResponse>(`/api/v1/market/overview${qs}`, options.signal);
}

export async function fetchAssets(
  options: {
    q?: string;
    activeOnly?: boolean;
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  } = {}
): Promise<PaginatedResponse<AssetSummary>> {
  const qs = buildQuery({
    q: options.q,
    active_only: options.activeOnly ?? true,
    limit: options.limit ?? 50,
    offset: options.offset ?? 0,
  });
  return requestJson<PaginatedResponse<AssetSummary>>(`/api/v1/assets${qs}`, options.signal);
}

export async function fetchAssetDetail(
  mint: string,
  options: { eventsLimit?: number; newsLimit?: number; signal?: AbortSignal } = {}
): Promise<AssetDetailResponse> {
  const qs = buildQuery({
    events_limit: options.eventsLimit ?? 10,
    news_limit: options.newsLimit ?? 10,
  });
  return requestJson<AssetDetailResponse>(
    `/api/v1/assets/${encodeURIComponent(mint)}${qs}`,
    options.signal
  );
}

export async function fetchAssetMarketHistory(
  mint: string,
  options: {
    source?: string;
    start?: string;
    end?: string;
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  } = {}
): Promise<PaginatedResponse<TokenMarketSnapshot>> {
  const qs = buildQuery({
    source: options.source,
    start: options.start,
    end: options.end,
    limit: options.limit ?? 100,
    offset: options.offset ?? 0,
  });
  return requestJson<PaginatedResponse<TokenMarketSnapshot>>(
    `/api/v1/assets/${encodeURIComponent(mint)}/market${qs}`,
    options.signal
  );
}

export async function fetchAssetPools(
  mint: string,
  options: { signal?: AbortSignal } = {}
): Promise<AssetPoolLink[]> {
  return requestJson<AssetPoolLink[]>(
    `/api/v1/assets/${encodeURIComponent(mint)}/pools`,
    options.signal
  );
}

export async function fetchPools(
  options: { dexSlug?: string; limit?: number; offset?: number; signal?: AbortSignal } = {}
): Promise<PaginatedResponse<PoolSummary>> {
  const qs = buildQuery({
    dex_slug: options.dexSlug,
    limit: options.limit ?? 50,
    offset: options.offset ?? 0,
  });
  return requestJson<PaginatedResponse<PoolSummary>>(`/api/v1/pools${qs}`, options.signal);
}

export async function fetchPoolDetail(
  address: string,
  options: { signal?: AbortSignal } = {}
): Promise<PoolDetailResponse> {
  return requestJson<PoolDetailResponse>(
    `/api/v1/pools/${encodeURIComponent(address)}`,
    options.signal
  );
}

export async function fetchPoolOhlcv(
  address: string,
  options: {
    timeframe?: OhlcvTimeframe;
    start?: string;
    end?: string;
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  } = {}
): Promise<PaginatedResponse<OhlcvCandle>> {
  const qs = buildQuery({
    timeframe: options.timeframe ?? "hour",
    start: options.start,
    end: options.end,
    limit: options.limit ?? 200,
    offset: options.offset ?? 0,
  });
  return requestJson<PaginatedResponse<OhlcvCandle>>(
    `/api/v1/pools/${encodeURIComponent(address)}/ohlcv${qs}`,
    options.signal
  );
}

export async function fetchPoolTrades(
  address: string,
  options: {
    kind?: "buy" | "sell";
    anomalousOnly?: boolean;
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  } = {}
): Promise<PaginatedResponse<PoolTrade>> {
  const qs = buildQuery({
    kind: options.kind,
    anomalous_only: options.anomalousOnly ? true : undefined,
    limit: options.limit ?? 25,
    offset: options.offset ?? 0,
  });
  return requestJson<PaginatedResponse<PoolTrade>>(
    `/api/v1/pools/${encodeURIComponent(address)}/trades${qs}`,
    options.signal
  );
}

export async function fetchIntelligenceEvents(
  options: {
    eventType?: string;
    severity?: IntelligenceSeverity;
    mint?: string;
    poolAddress?: string;
    start?: string;
    end?: string;
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  } = {}
): Promise<PaginatedResponse<IntelligenceEvent>> {
  const qs = buildQuery({
    event_type: options.eventType,
    severity: options.severity,
    mint: options.mint,
    pool_address: options.poolAddress,
    start: options.start,
    end: options.end,
    limit: options.limit ?? 25,
    offset: options.offset ?? 0,
  });
  return requestJson<PaginatedResponse<IntelligenceEvent>>(
    `/api/v1/intelligence/events${qs}`,
    options.signal
  );
}

export async function fetchIntelligenceEventDetail(
  eventId: string,
  options: { signal?: AbortSignal } = {}
): Promise<IntelligenceEvent> {
  return requestJson<IntelligenceEvent>(
    `/api/v1/intelligence/events/${encodeURIComponent(eventId)}`,
    options.signal
  );
}

export async function fetchNews(
  options: {
    mint?: string;
    coingeckoId?: string;
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  } = {}
): Promise<PaginatedResponse<NewsItem>> {
  const qs = buildQuery({
    mint: options.mint,
    coingecko_id: options.coingeckoId,
    limit: options.limit ?? 20,
    offset: options.offset ?? 0,
  });
  return requestJson<PaginatedResponse<NewsItem>>(`/api/v1/news${qs}`, options.signal);
}

export async function fetchReports(
  options: {
    scope?: ReportScope;
    status?: ReportStatus;
    reportType?: ReportType;
    visibility?: ReportVisibility;
    publicationStatus?: PublicationStatus;
    publicOnly?: boolean;
    mint?: string;
    poolAddress?: string;
    start?: string;
    end?: string;
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  } = {}
): Promise<PaginatedResponse<AiReportSummary>> {
  const qs = buildQuery({
    scope: options.scope,
    status: options.status,
    report_type: options.reportType,
    visibility: options.visibility,
    publication_status: options.publicationStatus,
    public_only: options.publicOnly ? true : undefined,
    mint: options.mint,
    pool_address: options.poolAddress,
    start: options.start,
    end: options.end,
    limit: options.limit ?? 20,
    offset: options.offset ?? 0,
  });
  return requestJson<PaginatedResponse<AiReportSummary>>(`/api/v1/reports${qs}`, options.signal);
}

export async function fetchEditorialHomepage(
  options: { signal?: AbortSignal } = {}
): Promise<EditorialHomepageResponse> {
  return requestJson<EditorialHomepageResponse>("/api/v1/editorial/homepage", options.signal);
}

export async function fetchEditorialSection<T = unknown>(
  sectionName: string,
  options: { signal?: AbortSignal } = {}
): Promise<EditorialSectionEnvelope<T>> {
  return requestJson<EditorialSectionEnvelope<T>>(
    `/api/v1/editorial/sections/${encodeURIComponent(sectionName)}`,
    options.signal
  );
}

export async function fetchReportDetail(
  reportId: string,
  options: { signal?: AbortSignal } = {}
): Promise<AiReportDetail> {
  return requestJson<AiReportDetail>(
    `/api/v1/reports/${encodeURIComponent(reportId)}`,
    options.signal
  );
}

export async function submitReportForReview(
  reportId: string
): Promise<ReportReviewActionResponse> {
  return requestJson<ReportReviewActionResponse>(
    `/api/v1/reports/${encodeURIComponent(reportId)}/submit-for-review`,
    { method: "POST" }
  );
}

export async function approveReport(
  reportId: string,
  payload: { reviewer: string; notes?: string | null }
): Promise<ReportReviewActionResponse> {
  return requestJson<ReportReviewActionResponse>(
    `/api/v1/reports/${encodeURIComponent(reportId)}/approve`,
    {
      method: "POST",
      body: {
        reviewer: payload.reviewer,
        ...(payload.notes && payload.notes.trim().length > 0
          ? { notes: payload.notes.trim() }
          : {}),
      },
    }
  );
}

export async function requestReportChanges(
  reportId: string,
  payload: { reviewer: string; notes: string }
): Promise<ReportReviewActionResponse> {
  return requestJson<ReportReviewActionResponse>(
    `/api/v1/reports/${encodeURIComponent(reportId)}/request-changes`,
    {
      method: "POST",
      body: {
        reviewer: payload.reviewer,
        notes: payload.notes,
      },
    }
  );
}

export async function rejectReport(
  reportId: string,
  payload: { reviewer: string; notes: string }
): Promise<ReportReviewActionResponse> {
  return requestJson<ReportReviewActionResponse>(
    `/api/v1/reports/${encodeURIComponent(reportId)}/reject`,
    {
      method: "POST",
      body: {
        reviewer: payload.reviewer,
        notes: payload.notes,
      },
    }
  );
}

export async function fetchTelegramPublishingStatus(
  signal?: AbortSignal
): Promise<TelegramStatusResponse> {
  return requestJson<TelegramStatusResponse>("/api/v1/reports/publishing/telegram/status", signal);
}

export async function publishReportToTelegram(
  reportId: string,
  destination: TelegramDestination
): Promise<ReportPublishResponse> {
  return requestJson<ReportPublishResponse>(
    `/api/v1/reports/${encodeURIComponent(reportId)}/publish/telegram`,
    { method: "POST", body: { destination } }
  );
}

// --- V2.4 Administrator Solana Wallet Authentication Endpoints ---

export async function fetchAuthSession(signal?: AbortSignal): Promise<AuthSessionResponse> {
  return requestJson<AuthSessionResponse>("/api/v1/auth/session", signal);
}

export async function requestAuthChallenge(
  walletAddress: string
): Promise<AuthChallengeResponse> {
  return requestJson<AuthChallengeResponse>("/api/v1/auth/challenge", {
    method: "POST",
    body: { wallet_address: walletAddress },
  });
}

export async function verifyAuthChallenge(payload: {
  challengeId: string;
  walletAddress: string;
  signature: string;
}): Promise<AuthSessionResponse> {
  return requestJson<AuthSessionResponse>("/api/v1/auth/verify", {
    method: "POST",
    body: {
      challenge_id: payload.challengeId,
      wallet_address: payload.walletAddress,
      signature: payload.signature,
    },
  });
}

export async function logoutAdminSession(): Promise<AuthSessionResponse> {
  return requestJson<AuthSessionResponse>("/api/v1/auth/logout", {
    method: "POST",
  });
}

// --- V2.5 Market Sentiment & On-Chain Activity Endpoints ---

export async function fetchLatestSentiment(
  options: { methodologyVersion?: string; signal?: AbortSignal } = {}
): Promise<MarketSentimentLatestResponse> {
  const qs = buildQuery({ methodology_version: options.methodologyVersion });
  return requestJson<MarketSentimentLatestResponse>(`/api/v1/sentiment/latest${qs}`, options.signal);
}

export async function fetchLatestOnchainActivity(
  signal?: AbortSignal
): Promise<OnchainActivityLatestResponse> {
  return requestJson<OnchainActivityLatestResponse>("/api/v1/onchain/activity/latest", signal);
}

// --- V2.6-C2 Subscriber Workspace Endpoints ---

export async function fetchWorkspaceWatchlist(
  options: { limit?: number; offset?: number; signal?: AbortSignal } = {}
): Promise<PaginatedResponse<WatchlistItem>> {
  const qs = buildQuery({
    limit: options.limit ?? 100,
    offset: options.offset ?? 0,
  });
  return requestJson<PaginatedResponse<WatchlistItem>>(
    `/api/v1/workspace/watchlist${qs}`,
    options.signal
  );
}

export async function addWorkspaceWatchlistItem(payload: {
  assetId?: string;
  poolId?: string;
  notes?: string;
}): Promise<WatchlistItem> {
  return requestJson<WatchlistItem>("/api/v1/workspace/watchlist", {
    method: "POST",
    body: {
      asset_id: payload.assetId ?? null,
      pool_id: payload.poolId ?? null,
      notes: payload.notes?.trim() ? payload.notes.trim() : null,
    },
  });
}

export async function deleteWorkspaceWatchlistItem(watchlistId: string): Promise<void> {
  return requestJson<void>(`/api/v1/workspace/watchlist/${encodeURIComponent(watchlistId)}`, {
    method: "DELETE",
  });
}

export async function fetchWorkspaceFeed(
  options: {
    minSeverity?: IntelligenceSeverity | "";
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  } = {}
): Promise<WorkspaceFeedResponse> {
  const qs = buildQuery({
    min_severity: options.minSeverity || undefined,
    limit: options.limit ?? 50,
    offset: options.offset ?? 0,
  });
  return requestJson<WorkspaceFeedResponse>(`/api/v1/workspace/feed${qs}`, options.signal);
}

export async function fetchWorkspaceAlertRules(
  options: { limit?: number; offset?: number; signal?: AbortSignal } = {}
): Promise<PaginatedResponse<AlertRule>> {
  const qs = buildQuery({
    limit: options.limit ?? 100,
    offset: options.offset ?? 0,
  });
  return requestJson<PaginatedResponse<AlertRule>>(
    `/api/v1/workspace/alerts/rules${qs}`,
    options.signal
  );
}

export async function createWorkspaceAlertRule(payload: {
  assetId?: string | null;
  poolId?: string | null;
  eventTypes: string[];
  minSeverity: IntelligenceSeverity;
  minSignificanceScore?: string | null;
  isEnabled?: boolean;
}): Promise<AlertRule> {
  return requestJson<AlertRule>("/api/v1/workspace/alerts/rules", {
    method: "POST",
    body: {
      asset_id: payload.assetId || null,
      pool_id: payload.poolId || null,
      event_types: payload.eventTypes,
      min_severity: payload.minSeverity,
      min_significance_score:
        payload.minSignificanceScore && payload.minSignificanceScore.trim().length > 0
          ? payload.minSignificanceScore.trim()
          : null,
      is_enabled: payload.isEnabled ?? true,
    },
  });
}

export async function updateWorkspaceAlertRule(
  ruleId: string,
  payload: {
    eventTypes?: string[];
    minSeverity?: IntelligenceSeverity;
    minSignificanceScore?: string | null;
    isEnabled?: boolean;
  }
): Promise<AlertRule> {
  const body: Record<string, unknown> = {};
  if (payload.eventTypes !== undefined) body.event_types = payload.eventTypes;
  if (payload.minSeverity !== undefined) body.min_severity = payload.minSeverity;
  if (payload.minSignificanceScore !== undefined) {
    body.min_significance_score = payload.minSignificanceScore;
  }
  if (payload.isEnabled !== undefined) body.is_enabled = payload.isEnabled;
  return requestJson<AlertRule>(
    `/api/v1/workspace/alerts/rules/${encodeURIComponent(ruleId)}`,
    {
      method: "PATCH",
      body,
    }
  );
}

export async function deleteWorkspaceAlertRule(
  ruleId: string
): Promise<AlertRuleDeleteResponse> {
  return requestJson<AlertRuleDeleteResponse>(
    `/api/v1/workspace/alerts/rules/${encodeURIComponent(ruleId)}`,
    {
      method: "DELETE",
    }
  );
}

export async function fetchWorkspaceAlertDeliveries(
  options: {
    unacknowledgedOnly?: boolean;
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  } = {}
): Promise<PaginatedResponse<AlertDelivery>> {
  const qs = buildQuery({
    unacknowledged_only: options.unacknowledgedOnly ? true : undefined,
    limit: options.limit ?? 50,
    offset: options.offset ?? 0,
  });
  return requestJson<PaginatedResponse<AlertDelivery>>(
    `/api/v1/workspace/alerts/deliveries${qs}`,
    options.signal
  );
}

export async function acknowledgeWorkspaceAlertDelivery(
  deliveryId: number
): Promise<AlertAcknowledgementResponse> {
  return requestJson<AlertAcknowledgementResponse>(
    `/api/v1/workspace/alerts/deliveries/${deliveryId}/acknowledge`,
    {
      method: "POST",
    }
  );
}

// --- V2.6-C3 Private Research Requests & Subscriber Review Desk Endpoints ---

export async function fetchWorkspaceResearchRequests(
  options: {
    status?: ResearchRequestStatus | "";
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  } = {}
): Promise<ResearchRequestListResponse> {
  const qs = buildQuery({
    status: options.status || undefined,
    limit: options.limit ?? 50,
    offset: options.offset ?? 0,
  });
  return requestJson<ResearchRequestListResponse>(
    `/api/v1/workspace/research-requests${qs}`,
    options.signal
  );
}

export async function submitWorkspaceResearchRequest(payload: {
  clientIdempotencyKey: string;
  reportType: ResearchRequestReportType;
  scopeType: ResearchRequestScopeType;
  assetId?: string | null;
  poolId?: string | null;
  customInstructions?: string | null;
}): Promise<ResearchRequestSubmitResponse> {
  return requestJson<ResearchRequestSubmitResponse>("/api/v1/workspace/research-requests", {
    method: "POST",
    body: {
      client_idempotency_key: payload.clientIdempotencyKey,
      report_type: payload.reportType,
      scope_type: payload.scopeType,
      asset_id: payload.assetId || null,
      pool_id: payload.poolId || null,
      custom_instructions:
        payload.customInstructions && payload.customInstructions.trim().length > 0
          ? payload.customInstructions.trim()
          : null,
    },
  });
}

export async function fetchWorkspacePrivateReports(
  options: {
    status?: ReportStatus | "";
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  } = {}
): Promise<PaginatedResponse<AiReportSummary>> {
  const qs = buildQuery({
    status: options.status || undefined,
    limit: options.limit ?? 50,
    offset: options.offset ?? 0,
  });
  return requestJson<PaginatedResponse<AiReportSummary>>(
    `/api/v1/workspace/reports${qs}`,
    options.signal
  );
}

export async function fetchWorkspacePrivateReportDetail(
  reportId: string,
  signal?: AbortSignal
): Promise<AiReportDetail> {
  return requestJson<AiReportDetail>(
    `/api/v1/workspace/reports/${encodeURIComponent(reportId)}`,
    signal
  );
}

export async function updateWorkspacePrivateReportSocialDraft(
  reportId: string,
  socialDraftText: string | null
): Promise<AiReportDetail> {
  return requestJson<AiReportDetail>(
    `/api/v1/workspace/reports/${encodeURIComponent(reportId)}/social-draft`,
    {
      method: "PATCH",
      body: { social_draft_text: socialDraftText },
    }
  );
}

export async function fetchWorkspacePrivateReportTelegramPreview(
  reportId: string,
  signal?: AbortSignal
): Promise<SubscriberTelegramPreview> {
  return requestJson<SubscriberTelegramPreview>(
    `/api/v1/workspace/reports/${encodeURIComponent(reportId)}/telegram-preview`,
    signal
  );
}

export async function submitWorkspacePrivateReportForReview(
  reportId: string
): Promise<ReportReviewActionResponse> {
  return requestJson<ReportReviewActionResponse>(
    `/api/v1/workspace/reports/${encodeURIComponent(reportId)}/submit-for-review`,
    { method: "POST" }
  );
}

export async function approveWorkspacePrivateReport(
  reportId: string,
  notes?: string
): Promise<ReportReviewActionResponse> {
  return requestJson<ReportReviewActionResponse>(
    `/api/v1/workspace/reports/${encodeURIComponent(reportId)}/approve`,
    {
      method: "POST",
      body: { notes: notes?.trim() ? notes.trim() : null },
    }
  );
}

export async function requestChangesWorkspacePrivateReport(
  reportId: string,
  notes: string
): Promise<ReportReviewActionResponse> {
  return requestJson<ReportReviewActionResponse>(
    `/api/v1/workspace/reports/${encodeURIComponent(reportId)}/request-changes`,
    {
      method: "POST",
      body: { notes: notes.trim() },
    }
  );
}

export async function rejectWorkspacePrivateReport(
  reportId: string,
  notes: string
): Promise<ReportReviewActionResponse> {
  return requestJson<ReportReviewActionResponse>(
    `/api/v1/workspace/reports/${encodeURIComponent(reportId)}/reject`,
    {
      method: "POST",
      body: { notes: notes.trim() },
    }
  );
}

export async function fetchWorkspaceTelegramStatus(
  signal?: AbortSignal
): Promise<SubscriberTelegramStatus> {
  return requestJson<SubscriberTelegramStatus>("/api/v1/workspace/telegram/status", signal);
}

// --- V2.6 Admin Subscriber Allowlist Management Endpoints ---

export async function fetchAdminUsers(
  options: { limit?: number; offset?: number; signal?: AbortSignal } = {}
): Promise<PaginatedResponse<AdminUserRecord>> {
  const qs = buildQuery({
    limit: options.limit ?? 100,
    offset: options.offset ?? 0,
  });
  return requestJson<PaginatedResponse<AdminUserRecord>>(
    `/api/v1/admin/users${qs}`,
    options.signal
  );
}

export async function createAdminUser(payload: {
  walletAddress: string;
  displayLabel?: string;
  role?: "admin" | "subscriber";
}): Promise<AdminUserRecord> {
  return requestJson<AdminUserRecord>("/api/v1/admin/users", {
    method: "POST",
    body: {
      wallet_address: payload.walletAddress.trim(),
      display_label: payload.displayLabel?.trim() ? payload.displayLabel.trim() : null,
      role: payload.role ?? "subscriber",
    },
  });
}

export async function deactivateAdminUser(userId: string): Promise<AdminUserRecord> {
  return requestJson<AdminUserRecord>(
    `/api/v1/admin/users/${encodeURIComponent(userId)}/deactivate`,
    { method: "POST" }
  );
}

export async function reactivateAdminUser(userId: string): Promise<AdminUserRecord> {
  return requestJson<AdminUserRecord>(
    `/api/v1/admin/users/${encodeURIComponent(userId)}/reactivate`,
    { method: "POST" }
  );
}
