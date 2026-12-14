"use client";

import * as React from "react";
import Link from "next/link";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  FileText,
  Send,
  ShieldAlert,
  Sparkles,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ApiError,
  approveWorkspacePrivateReport,
  fetchWorkspacePrivateReportDetail,
  fetchWorkspacePrivateReportTelegramPreview,
  fetchWorkspaceTelegramStatus,
  rejectWorkspacePrivateReport,
  requestChangesWorkspacePrivateReport,
  submitWorkspacePrivateReportForReview,
  submitWorkspaceResearchRequest,
  updateWorkspacePrivateReportSocialDraft,
} from "@/lib/api";
import {
  formatDecimalFixed,
  formatRatioPercent,
  formatTokenQuantity,
  formatUsdCompact,
  formatUtcTimestamp,
  truncateAddress,
} from "@/lib/format";
import type {
  AiReportDetail,
  AiReportSummary,
  AssetSummary,
  PoolSummary,
  ResearchRequest,
  ResearchRequestReportType,
  ResearchRequestScopeType,
  SubscriberTelegramPreview,
  SubscriberTelegramStatus,
} from "@/types/api";

function generateIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `smip-req-${crypto.randomUUID()}`;
  }
  return `smip-req-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function requestStatusVariant(
  status: string
): "positive" | "warning" | "negative" | "secondary" {
  if (status === "completed") return "positive";
  if (status === "failed") return "negative";
  if (status === "claimed") return "warning";
  return "secondary";
}

function reportStatusVariant(
  status: string
): "positive" | "warning" | "negative" | "secondary" {
  if (status === "approved") return "positive";
  if (status === "rejected") return "negative";
  if (status === "in_review" || status === "changes_requested") return "warning";
  return "secondary";
}

function formatClaimValue(value: string, unit: string): string {
  if (unit === "usd") return formatUsdCompact(value);
  if (unit === "percent") return `${formatDecimalFixed(value, 2)}%`;
  if (unit === "ratio") return formatRatioPercent(value, 2);
  if (unit === "tokens") return formatTokenQuantity(value);
  return formatDecimalFixed(value, 0);
}

interface ParsedObservation {
  statement: string;
  classification: string;
  numericClaims: Array<{ metric: string; value: string; unit: string }>;
}

function parseObservations(raw: unknown): ParsedObservation[] {
  if (!Array.isArray(raw)) return [];
  const out: ParsedObservation[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const rec = item as Record<string, unknown>;
    if (typeof rec.statement !== "string" || !rec.statement.trim()) continue;
    const rawClaims = Array.isArray(rec.numeric_claims) ? rec.numeric_claims : [];
    const claims: Array<{ metric: string; value: string; unit: string }> = [];
    for (const c of rawClaims) {
      if (c && typeof c === "object") {
        const cr = c as Record<string, unknown>;
        if (
          typeof cr.metric === "string" &&
          typeof cr.value === "string" &&
          typeof cr.unit === "string"
        ) {
          claims.push({ metric: cr.metric, value: cr.value, unit: cr.unit });
        }
      }
    }
    out.push({
      statement: rec.statement.trim(),
      classification:
        typeof rec.classification === "string" ? rec.classification : "fact",
      numericClaims: claims,
    });
  }
  return out;
}

function formatReportTypeLabel(reportType: string): string {
  return reportType
    .split("_")
    .map((p) => p.charAt(0).toUpperCase() + p.slice(1))
    .join(" ");
}

interface ResearchRequestsPanelProps {
  requests: ResearchRequest[];
  dailyQuota: number;
  usedTodayUtc: number;
  remainingTodayUtc: number;
  assetsCatalog: AssetSummary[];
  poolsCatalog: PoolSummary[];
  onSubmitted: () => Promise<void>;
  onOpenPrivateReport: (reportId: string) => void;
}

export function ResearchRequestsPanel({
  requests,
  dailyQuota,
  usedTodayUtc,
  remainingTodayUtc,
  assetsCatalog,
  poolsCatalog,
  onSubmitted,
  onOpenPrivateReport,
}: ResearchRequestsPanelProps) {
  const [reportType, setReportType] =
    React.useState<ResearchRequestReportType>("token_research");
  const [scopeType, setScopeType] =
    React.useState<ResearchRequestScopeType>("asset");
  const [assetId, setAssetId] = React.useState("");
  const [poolId, setPoolId] = React.useState("");
  const [customInstructions, setCustomInstructions] = React.useState("");
  const [idempotencyKey, setIdempotencyKey] = React.useState(() =>
    generateIdempotencyKey()
  );
  const [submitting, setSubmitting] = React.useState(false);
  const [formError, setFormError] = React.useState<string | null>(null);
  const [formNotice, setFormNotice] = React.useState<string | null>(null);

  const handleReportTypeChange = (nextType: ResearchRequestReportType) => {
    setReportType(nextType);
    if (nextType === "token_research" || nextType === "price_movement") {
      setScopeType("asset");
      setPoolId("");
    } else {
      setScopeType("ecosystem");
      setAssetId("");
      setPoolId("");
    }
    setIdempotencyKey(generateIdempotencyKey());
  };

  const handleScopeChange = (nextScope: ResearchRequestScopeType) => {
    setScopeType(nextScope);
    if (nextScope !== "asset") setAssetId("");
    if (nextScope !== "pool") setPoolId("");
    setIdempotencyKey(generateIdempotencyKey());
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError(null);
    setFormNotice(null);

    if (scopeType === "asset" && !assetId) {
      setFormError("Select a tracked Solana asset for this research request.");
      return;
    }
    if (scopeType === "pool" && !poolId) {
      setFormError("Select a tracked Solana DEX pool for this research request.");
      return;
    }

    setSubmitting(true);
    try {
      const res = await submitWorkspaceResearchRequest({
        clientIdempotencyKey: idempotencyKey,
        reportType,
        scopeType,
        assetId: scopeType === "asset" ? assetId : null,
        poolId: scopeType === "pool" ? poolId : null,
        customInstructions: customInstructions || null,
      });
      setFormNotice(
        res.created
          ? `Queued private ${formatReportTypeLabel(reportType)} request for asynchronous pipeline processing.`
          : "Returned existing research request for this idempotency key without consuming additional quota."
      );
      setCustomInstructions("");
      setIdempotencyKey(generateIdempotencyKey());
      await onSubmitted();
    } catch (err) {
      setFormError(
        err instanceof ApiError
          ? err.message
          : "Unable to submit research request."
      );
    } finally {
      setSubmitting(false);
    }
  };

  const quotaExhausted = remainingTodayUtc <= 0;

  return (
    <section className="grid gap-6 lg:grid-cols-3">
      <Card className="border-stone-200 bg-white lg:col-span-1">
        <CardHeader>
          <CardTitle className="font-serif text-lg">
            Request Private Research
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="rounded border border-stone-200 bg-stone-50 px-3 py-2.5">
            <div className="flex items-center justify-between font-mono text-xs">
              <span className="text-stone-600">UTC Daily Quota</span>
              <span className="font-semibold text-stone-950">
                {usedTodayUtc} / {dailyQuota} used
              </span>
            </div>
            <p className="mt-1 text-[11px] text-stone-500">
              {remainingTodayUtc} request{remainingTodayUtc === 1 ? "" : "s"}{" "}
              remaining today (UTC). Processed asynchronously by the SMIP
              pipeline using verified evidence snapshots.
            </p>
          </div>

          {formError && (
            <div
              role="alert"
              className="rounded border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-900"
            >
              {formError}
            </div>
          )}
          {formNotice && (
            <div
              role="status"
              className="flex items-start gap-2 rounded border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-900"
            >
              <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span>{formNotice}</span>
            </div>
          )}

          <form onSubmit={(e) => void handleSubmit(e)} className="space-y-3.5">
            <div className="space-y-1">
              <label
                htmlFor="req-report-type"
                className="block font-mono text-xs text-stone-600"
              >
                Report Type
              </label>
              <select
                id="req-report-type"
                value={reportType}
                onChange={(e) =>
                  handleReportTypeChange(
                    e.target.value as ResearchRequestReportType
                  )
                }
                className="w-full rounded border border-stone-300 bg-white px-2.5 py-2 text-xs text-stone-900"
              >
                <option value="token_research">Token Research (Asset)</option>
                <option value="price_movement">Price Movement Analysis (Asset)</option>
                <option value="onchain_activity">On-Chain Activity (Ecosystem / Pool)</option>
              </select>
            </div>

            {reportType === "onchain_activity" && (
              <div className="space-y-1">
                <label
                  htmlFor="req-scope-type"
                  className="block font-mono text-xs text-stone-600"
                >
                  Scope
                </label>
                <select
                  id="req-scope-type"
                  value={scopeType}
                  onChange={(e) =>
                    handleScopeChange(e.target.value as ResearchRequestScopeType)
                  }
                  className="w-full rounded border border-stone-300 bg-white px-2.5 py-2 text-xs text-stone-900"
                >
                  <option value="ecosystem">Solana Ecosystem</option>
                  <option value="pool">Specific DEX Pool</option>
                </select>
              </div>
            )}

            {scopeType === "asset" && (
              <div className="space-y-1">
                <label
                  htmlFor="req-asset-select"
                  className="block font-mono text-xs text-stone-600"
                >
                  Tracked Asset
                </label>
                <select
                  id="req-asset-select"
                  value={assetId}
                  onChange={(e) => {
                    setAssetId(e.target.value);
                    setIdempotencyKey(generateIdempotencyKey());
                  }}
                  className="w-full rounded border border-stone-300 bg-white px-2.5 py-2 text-xs text-stone-900"
                >
                  <option value="">Select a Solana asset…</option>
                  {assetsCatalog.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.symbol} — {a.name}
                    </option>
                  ))}
                </select>
              </div>
            )}

            {scopeType === "pool" && (
              <div className="space-y-1">
                <label
                  htmlFor="req-pool-select"
                  className="block font-mono text-xs text-stone-600"
                >
                  Tracked DEX Pool
                </label>
                <select
                  id="req-pool-select"
                  value={poolId}
                  onChange={(e) => {
                    setPoolId(e.target.value);
                    setIdempotencyKey(generateIdempotencyKey());
                  }}
                  className="w-full rounded border border-stone-300 bg-white px-2.5 py-2 text-xs text-stone-900"
                >
                  <option value="">Select a DEX pool…</option>
                  {poolsCatalog.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name ?? truncateAddress(p.pool_address, 6, 4)}
                      {p.dex ? ` (${p.dex.name})` : ""}
                    </option>
                  ))}
                </select>
              </div>
            )}

            <div className="space-y-1">
              <label
                htmlFor="req-instructions"
                className="block font-mono text-xs text-stone-600"
              >
                Focus Instructions (optional, max 1000 chars)
              </label>
              <textarea
                id="req-instructions"
                rows={3}
                maxLength={1000}
                value={customInstructions}
                onChange={(e) => setCustomInstructions(e.target.value)}
                placeholder="e.g. Highlight 24h liquidity depth changes and holder concentration risks."
                className="w-full rounded border border-stone-300 bg-white px-2.5 py-2 text-xs text-stone-900"
              />
            </div>

            <Button
              type="submit"
              size="sm"
              disabled={submitting || quotaExhausted}
              className="w-full"
            >
              <Sparkles className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
              {submitting
                ? "Submitting…"
                : quotaExhausted
                  ? "Daily Quota Reached"
                  : "Queue Research Request"}
            </Button>
          </form>
        </CardContent>
      </Card>

      <Card className="border-stone-200 bg-white lg:col-span-2">
        <CardHeader>
          <CardTitle className="font-serif text-lg">
            Request History ({requests.length})
          </CardTitle>
        </CardHeader>
        <CardContent>
          {requests.length === 0 ? (
            <p className="py-8 text-center text-sm text-stone-500">
              No private research requests submitted yet. Queued requests are
              processed on the next scheduled SMIP pipeline cycle.
            </p>
          ) : (
            <ul className="divide-y divide-stone-200">
              {requests.map((req) => (
                <li key={req.id} className="space-y-2 py-3.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant={requestStatusVariant(req.status)}>
                        {req.status}
                      </Badge>
                      <Badge variant="outline" className="font-mono text-[11px]">
                        {formatReportTypeLabel(req.report_type)}
                      </Badge>
                      <span className="font-mono text-[11px] text-stone-500">
                        Scope: {req.scope_type}
                      </span>
                      <span className="font-mono text-[11px] text-stone-500">
                        Attempts: {req.attempts}/{req.max_attempts}
                      </span>
                    </div>
                    <span className="font-mono text-[11px] text-stone-400">
                      {formatUtcTimestamp(req.created_at)}
                    </span>
                  </div>

                  <div className="text-sm font-medium text-stone-900">
                    {req.asset_symbol && req.asset_mint_address ? (
                      <Link
                        href={`/markets/${encodeURIComponent(req.asset_mint_address)}`}
                        className="underline-offset-2 hover:underline"
                      >
                        {req.asset_symbol} — {req.asset_name}
                      </Link>
                    ) : req.pool_address ? (
                      <Link
                        href={`/markets/pools/${encodeURIComponent(req.pool_address)}`}
                        className="underline-offset-2 hover:underline"
                      >
                        {req.pool_name ?? truncateAddress(req.pool_address, 6, 4)}
                      </Link>
                    ) : (
                      <span>Solana Ecosystem</span>
                    )}
                  </div>

                  {req.custom_instructions && (
                    <p className="text-xs italic text-stone-600">
                      “{req.custom_instructions}”
                    </p>
                  )}

                  {req.status === "failed" && req.error_message && (
                    <p className="rounded border border-red-200 bg-red-50 px-2.5 py-1.5 font-mono text-[11px] text-red-800">
                      {req.failure_kind ? `[${req.failure_kind}] ` : ""}
                      {req.error_message}
                    </p>
                  )}

                  {req.status === "pending" && req.next_retry_after && (
                    <p className="flex items-center gap-1 font-mono text-[11px] text-amber-700">
                      <Clock className="h-3 w-3" aria-hidden="true" />
                      Retry scheduled after {formatUtcTimestamp(req.next_retry_after)}
                    </p>
                  )}

                  {req.resulting_report_id && (
                    <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                      <span className="text-xs text-stone-700">
                        Report:{" "}
                        <strong>
                          {req.resulting_report_title ?? "Private Report"}
                        </strong>{" "}
                        ({req.resulting_report_status ?? "draft"}
                        {req.resulting_report_validation_status
                          ? ` · validation: ${req.resulting_report_validation_status}`
                          : ""}
                        )
                      </span>
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() =>
                          onOpenPrivateReport(req.resulting_report_id!)
                        }
                      >
                        <FileText className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                        Open in Review Desk
                      </Button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </section>
  );
}

interface PrivateReportsReviewPanelProps {
  reports: AiReportSummary[];
  selectedReportId: string | null;
  onSelectReportId: (reportId: string) => void;
  onRefreshReports: () => Promise<void>;
}

export function PrivateReportsReviewPanel({
  reports,
  selectedReportId,
  onSelectReportId,
  onRefreshReports,
}: PrivateReportsReviewPanelProps) {
  const [detail, setDetail] = React.useState<AiReportDetail | null>(null);
  const [preview, setPreview] = React.useState<SubscriberTelegramPreview | null>(
    null
  );
  const [telegramStatus, setTelegramStatus] =
    React.useState<SubscriberTelegramStatus | null>(null);
  const [detailError, setDetailError] = React.useState<string | null>(null);
  const [draftText, setDraftText] = React.useState("");
  const [reviewNotes, setReviewNotes] = React.useState("");
  const [busyAction, setBusyAction] = React.useState<string | null>(null);
  const [feedback, setFeedback] = React.useState<string | null>(null);
  const [actionError, setActionError] = React.useState<string | null>(null);

  const effectiveId = selectedReportId ?? reports[0]?.id ?? null;

  const loadDetail = React.useCallback(
    async (reportId: string, signal?: AbortSignal) => {
      try {
        const [rep, prev, tgStat] = await Promise.all([
          fetchWorkspacePrivateReportDetail(reportId, signal),
          fetchWorkspacePrivateReportTelegramPreview(reportId, signal),
          fetchWorkspaceTelegramStatus(signal),
        ]);
        setDetail(rep);
        setPreview(prev);
        setTelegramStatus(tgStat);
        const savedDraft = rep.report_json?.subscriber_social_draft;
        setDraftText(typeof savedDraft === "string" ? savedDraft : "");
        setDetailError(null);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        setDetailError(
          err instanceof ApiError
            ? err.message
            : "Unable to load private report detail."
        );
      }
    },
    []
  );

  React.useEffect(() => {
    if (!effectiveId) return;
    const controller = new AbortController();
    let active = true;
    const run = async () => {
      await loadDetail(effectiveId, controller.signal);
      if (!active) return;
    };
    void run();
    return () => {
      active = false;
      controller.abort();
    };
  }, [effectiveId, loadDetail]);

  const handleSaveDraft = async () => {
    if (!detail) return;
    setActionError(null);
    setFeedback(null);
    setBusyAction("save-draft");
    try {
      const updated = await updateWorkspacePrivateReportSocialDraft(
        detail.id,
        draftText.trim() ? draftText.trim() : null
      );
      setDetail(updated);
      const prev = await fetchWorkspacePrivateReportTelegramPreview(detail.id);
      setPreview(prev);
      setFeedback("Saved social publication draft and refreshed Telegram preview.");
    } catch (err) {
      setActionError(
        err instanceof ApiError ? err.message : "Failed to save social draft."
      );
    } finally {
      setBusyAction(null);
    }
  };

  const handleSubmitForReview = async () => {
    if (!detail) return;
    setActionError(null);
    setFeedback(null);
    setBusyAction("submit-review");
    try {
      const res = await submitWorkspacePrivateReportForReview(detail.id);
      setDetail(res.report);
      setFeedback("Submitted private report into your Review Desk (in_review).");
      await onRefreshReports();
    } catch (err) {
      setActionError(
        err instanceof ApiError ? err.message : "Failed to submit for review."
      );
    } finally {
      setBusyAction(null);
    }
  };

  const handleDecision = async (
    kind: "approve" | "request-changes" | "reject"
  ) => {
    if (!detail) return;
    if ((kind === "request-changes" || kind === "reject") && !reviewNotes.trim()) {
      setActionError("Review notes are required when requesting changes or rejecting.");
      return;
    }
    setActionError(null);
    setFeedback(null);
    setBusyAction(kind);
    try {
      const res =
        kind === "approve"
          ? await approveWorkspacePrivateReport(detail.id, reviewNotes)
          : kind === "request-changes"
            ? await requestChangesWorkspacePrivateReport(detail.id, reviewNotes)
            : await rejectWorkspacePrivateReport(detail.id, reviewNotes);
      setDetail(res.report);
      setReviewNotes("");
      setFeedback(
        kind === "approve"
          ? "Recorded explicit approval in append-only audit history. External publishing never triggers automatically."
          : kind === "request-changes"
            ? "Recorded changes_requested decision in append-only audit history."
            : "Recorded rejection in append-only audit history."
      );
      await onRefreshReports();
    } catch (err) {
      setActionError(
        err instanceof ApiError ? err.message : "Failed to record review decision."
      );
    } finally {
      setBusyAction(null);
    }
  };

  if (reports.length === 0) {
    return (
      <Card className="border-stone-200 bg-white">
        <CardContent className="py-10 text-center text-sm text-stone-600">
          No private research reports have been generated for your account yet.
          Submit a request in the <strong>Research Requests</strong> tab to
          generate an evidence-backed private report.
        </CardContent>
      </Card>
    );
  }

  const content =
    detail && typeof detail.report_json === "object" && detail.report_json !== null
      ? (detail.report_json as Record<string, unknown>)
      : {};
  const executiveSummary =
    typeof content.executive_summary === "string"
      ? content.executive_summary
      : null;
  const marketConditions =
    typeof content.market_conditions === "string"
      ? content.market_conditions
      : null;
  const keyObservations = parseObservations(content.key_observations);
  const riskFactors = parseObservations(content.risk_factors);
  const positiveDevelopments = parseObservations(content.positive_developments);
  const limitations = Array.isArray(content.limitations)
    ? content.limitations.filter((x): x is string => typeof x === "string")
    : [];

  return (
    <section className="grid gap-6 lg:grid-cols-3">
      {/* Private Reports List */}
      <Card className="border-stone-200 bg-white lg:col-span-1">
        <CardHeader>
          <CardTitle className="font-serif text-lg">
            Private Reports ({reports.length})
          </CardTitle>
        </CardHeader>
        <CardContent>
          <ul className="divide-y divide-stone-200">
            {reports.map((rep) => {
              const active = rep.id === effectiveId;
              return (
                <li key={rep.id} className="py-2.5">
                  <button
                    type="button"
                    onClick={() => {
                      onSelectReportId(rep.id);
                      setFeedback(null);
                      setActionError(null);
                    }}
                    className={`w-full rounded px-2.5 py-2 text-left transition ${
                      active
                        ? "border border-stone-900 bg-stone-50"
                        : "hover:bg-stone-50"
                    }`}
                  >
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant={reportStatusVariant(rep.status)}>
                        {rep.status}
                      </Badge>
                      <Badge variant="outline" className="font-mono text-[10px]">
                        {formatReportTypeLabel(rep.report_type ?? "private")}
                      </Badge>
                    </div>
                    <p className="mt-1.5 font-serif text-sm font-semibold text-stone-950">
                      {rep.title}
                    </p>
                    <p className="mt-0.5 font-mono text-[11px] text-stone-500">
                      {formatUtcTimestamp(rep.generated_at)}
                    </p>
                  </button>
                </li>
              );
            })}
          </ul>
        </CardContent>
      </Card>

      {/* Selected Report Reader + Subscriber Review Desk */}
      <div className="space-y-4 lg:col-span-2">
        {detailError && (
          <div
            role="alert"
            className="flex items-start gap-2 rounded border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-900"
          >
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>{detailError}</span>
          </div>
        )}
        {actionError && (
          <div
            role="alert"
            className="rounded border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-900"
          >
            {actionError}
          </div>
        )}
        {feedback && (
          <div
            role="status"
            className="flex items-center gap-2 rounded border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-900"
          >
            <CheckCircle2 className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>{feedback}</span>
          </div>
        )}

        {detail && (
          <>
            {/* Report Reader */}
            <Card className="border-stone-200 bg-white">
              <CardHeader className="space-y-2 border-b border-stone-200">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={reportStatusVariant(detail.status)}>
                    {detail.status}
                  </Badge>
                  <Badge variant="outline" className="font-mono text-[10px] uppercase">
                    Private
                  </Badge>
                  <Badge
                    variant={
                      detail.validation_status === "passed"
                        ? "positive"
                        : "negative"
                    }
                    className="font-mono text-[10px]"
                  >
                    Validation: {detail.validation_status}
                  </Badge>
                  <span className="font-mono text-[11px] text-stone-500">
                    {detail.model_name} · {formatUtcTimestamp(detail.generated_at)}
                  </span>
                </div>
                <CardTitle className="font-serif text-xl text-stone-950">
                  {detail.title}
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-4 pt-4">
                {(detail.validation_errors_json ?? []).length > 0 && (
                  <div className="rounded border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-950">
                    <p className="font-semibold">Validation Errors:</p>
                    <ul className="mt-1 list-disc pl-4">
                      {(detail.validation_errors_json ?? []).map((err, i) => (
                        <li key={i}>{String(err)}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {executiveSummary && (
                  <div className="space-y-1">
                    <h3 className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
                      Executive Summary
                    </h3>
                    <p className="text-sm leading-relaxed text-stone-800">
                      {executiveSummary}
                    </p>
                  </div>
                )}

                {marketConditions && (
                  <div className="space-y-1">
                    <h3 className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
                      Market Conditions
                    </h3>
                    <p className="text-sm leading-relaxed text-stone-700">
                      {marketConditions}
                    </p>
                  </div>
                )}

                {keyObservations.length > 0 && (
                  <div className="space-y-2">
                    <h3 className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
                      Key Observations ({keyObservations.length})
                    </h3>
                    <ul className="space-y-2">
                      {keyObservations.map((obs, idx) => (
                        <li
                          key={idx}
                          className="rounded border border-stone-200 bg-stone-50/70 px-3 py-2 text-xs text-stone-800"
                        >
                          <div className="flex items-start justify-between gap-2">
                            <p className="leading-relaxed">{obs.statement}</p>
                            <Badge variant="outline" className="shrink-0 font-mono text-[10px]">
                              {obs.classification}
                            </Badge>
                          </div>
                          {obs.numericClaims.length > 0 && (
                            <div className="mt-1.5 flex flex-wrap gap-1.5">
                              {obs.numericClaims.map((c, ci) => (
                                <span
                                  key={ci}
                                  title={`Exact value: ${c.value} (${c.unit})`}
                                  className="rounded bg-white px-1.5 py-0.5 font-mono text-[10px] text-stone-700 ring-1 ring-stone-200"
                                >
                                  {c.metric}: {formatClaimValue(c.value, c.unit)}
                                </span>
                              ))}
                            </div>
                          )}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {positiveDevelopments.length > 0 && (
                  <div className="space-y-1.5">
                    <h3 className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
                      Constructive Signals
                    </h3>
                    <ul className="list-disc space-y-1 pl-5 text-xs text-stone-700">
                      {positiveDevelopments.map((obs, idx) => (
                        <li key={idx}>{obs.statement}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {riskFactors.length > 0 && (
                  <div className="space-y-1.5">
                    <h3 className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
                      Risk Factors
                    </h3>
                    <ul className="list-disc space-y-1 pl-5 text-xs text-stone-700">
                      {riskFactors.map((obs, idx) => (
                        <li key={idx}>{obs.statement}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {limitations.length > 0 && (
                  <div className="space-y-1">
                    <h3 className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
                      Limitations & Coverage Caveats
                    </h3>
                    <ul className="list-disc space-y-1 pl-5 text-xs text-stone-600">
                      {limitations.map((lim, idx) => (
                        <li key={idx}>{lim}</li>
                      ))}
                    </ul>
                  </div>
                )}

                <div className="space-y-1.5 border-t border-stone-200 pt-3">
                  <h3 className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
                    Immutable Evidence Records ({detail.evidence.length})
                  </h3>
                  {detail.evidence.length === 0 ? (
                    <p className="text-xs text-stone-500">
                      No evidence rows attached.
                    </p>
                  ) : (
                    <ul className="max-h-44 space-y-1 overflow-y-auto rounded border border-stone-200 bg-stone-50 p-2 font-mono text-[11px] text-stone-700">
                      {detail.evidence.map((ev) => (
                        <li
                          key={ev.id}
                          className="flex flex-wrap items-center justify-between gap-2"
                        >
                          <span>
                            {ev.evidence_type} · {ev.source} ·{" "}
                            {ev.record_id ? truncateAddress(ev.record_id, 8, 6) : "—"}
                          </span>
                          <span className="text-stone-500">
                            {formatUtcTimestamp(ev.observed_at)}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </CardContent>
            </Card>

            {/* Subscriber Review Desk: Social Draft, Telegram Preview & Explicit Approval */}
            <Card className="border-stone-200 bg-white">
              <CardHeader>
                <CardTitle className="font-serif text-lg">
                  Subscriber Review Desk
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-5">
                {/* Social Draft Editor */}
                <div className="space-y-2">
                  <label
                    htmlFor="subscriber-social-draft"
                    className="block font-mono text-xs text-stone-600"
                  >
                    Social / Telegram Publication Draft (optional override, max 3800 chars)
                  </label>
                  <textarea
                    id="subscriber-social-draft"
                    rows={4}
                    maxLength={3800}
                    value={draftText}
                    onChange={(e) => setDraftText(e.target.value)}
                    disabled={
                      detail.validation_status !== "passed" ||
                      detail.status === "rejected"
                    }
                    placeholder="Leave blank to use the standard formatted report summary."
                    className="w-full rounded border border-stone-300 bg-white px-3 py-2 text-xs text-stone-900 disabled:bg-stone-100"
                  />
                  <div className="flex items-center justify-between">
                    <span className="font-mono text-[11px] text-stone-400">
                      {draftText.length} / 3800 chars
                    </span>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={
                        busyAction === "save-draft" ||
                        detail.validation_status !== "passed" ||
                        detail.status === "rejected"
                      }
                      onClick={() => void handleSaveDraft()}
                    >
                      {busyAction === "save-draft" ? "Saving…" : "Save Draft"}
                    </Button>
                  </div>
                </div>

                {/* Telegram Preview */}
                {preview && (
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between font-mono text-xs text-stone-600">
                      <span>
                        Telegram Preview (
                        {preview.uses_custom_draft
                          ? "custom draft"
                          : "standard report formatter"}
                        )
                      </span>
                      <span className="text-[11px] text-stone-400">
                        {preview.character_count} / {preview.max_length} chars
                      </span>
                    </div>
                    <pre className="max-h-56 overflow-y-auto whitespace-pre-wrap rounded border border-stone-200 bg-stone-50 p-3 font-mono text-[11px] leading-relaxed text-stone-800">
                      {preview.preview_html}
                    </pre>
                  </div>
                )}

                {/* Explicit Approval Controls */}
                <div className="space-y-3 border-t border-stone-200 pt-4">
                  <div className="space-y-1">
                    <label
                      htmlFor="subscriber-review-notes"
                      className="block font-mono text-xs text-stone-600"
                    >
                      Review Notes (required for Request Changes / Reject)
                    </label>
                    <input
                      id="subscriber-review-notes"
                      type="text"
                      maxLength={1000}
                      value={reviewNotes}
                      onChange={(e) => setReviewNotes(e.target.value)}
                      placeholder="Add optional approval note or required feedback…"
                      className="w-full rounded border border-stone-300 bg-white px-2.5 py-2 text-xs text-stone-900"
                    />
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    {(detail.status === "draft" ||
                      detail.status === "changes_requested") && (
                      <Button
                        size="sm"
                        disabled={
                          busyAction === "submit-review" ||
                          detail.validation_status !== "passed"
                        }
                        onClick={() => void handleSubmitForReview()}
                      >
                        <Send className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                        {busyAction === "submit-review"
                          ? "Submitting…"
                          : "Submit for Review"}
                      </Button>
                    )}

                    {detail.status === "in_review" && (
                      <>
                        <Button
                          size="sm"
                          disabled={busyAction !== null}
                          onClick={() => void handleDecision("approve")}
                        >
                          {busyAction === "approve" ? "Approving…" : "Approve"}
                        </Button>
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={busyAction !== null}
                          onClick={() => void handleDecision("request-changes")}
                        >
                          Request Changes
                        </Button>
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={busyAction !== null}
                          onClick={() => void handleDecision("reject")}
                        >
                          Reject
                        </Button>
                      </>
                    )}
                  </div>
                </div>

                {/* Telegram Verification Boundary Disclosure */}
                {telegramStatus && (
                  <div className="flex items-start gap-2 rounded border border-stone-200 bg-stone-50 px-3 py-2.5 text-xs text-stone-700">
                    <ShieldAlert
                      className="mt-0.5 h-4 w-4 shrink-0 text-stone-500"
                      aria-hidden="true"
                    />
                    <div>
                      <p className="font-medium text-stone-900">
                        External Subscriber Telegram Publishing: Not Yet Enabled
                      </p>
                      <p className="mt-0.5 leading-relaxed text-stone-600">
                        {telegramStatus.note}
                      </p>
                    </div>
                  </div>
                )}

                {/* Append-Only Approval & Publication History */}
                <div className="grid gap-4 border-t border-stone-200 pt-4 sm:grid-cols-2">
                  <div>
                    <h4 className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
                      Approval History ({detail.approvals.length})
                    </h4>
                    {detail.approvals.length === 0 ? (
                      <p className="mt-1.5 text-xs text-stone-500">
                        No review decisions recorded yet.
                      </p>
                    ) : (
                      <ul className="mt-1.5 space-y-2">
                        {detail.approvals.map((ap) => (
                          <li
                            key={ap.id}
                            className="rounded border border-stone-200 bg-stone-50 px-2.5 py-2 text-xs"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <Badge variant={reportStatusVariant(ap.decision)}>
                                {ap.decision}
                              </Badge>
                              <span className="font-mono text-[10px] text-stone-500">
                                {formatUtcTimestamp(ap.decided_at)}
                              </span>
                            </div>
                            <p className="mt-1 font-mono text-[11px] text-stone-700">
                              {ap.reviewer}
                            </p>
                            {ap.notes && (
                              <p className="mt-0.5 text-stone-600">{ap.notes}</p>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>

                  <div>
                    <h4 className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
                      Publication History ({(detail.publications ?? []).length})
                    </h4>
                    {(detail.publications ?? []).length === 0 ? (
                      <p className="mt-1.5 text-xs text-stone-500">
                        No external publications recorded.
                      </p>
                    ) : (
                      <ul className="mt-1.5 space-y-2">
                        {(detail.publications ?? []).map((pub) => (
                          <li
                            key={pub.id}
                            className="rounded border border-stone-200 bg-stone-50 px-2.5 py-2 text-xs"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <Badge variant="outline">{pub.channel}</Badge>
                              <span className="font-mono text-[10px] text-stone-500">
                                {formatUtcTimestamp(pub.published_at)}
                              </span>
                            </div>
                            {pub.external_ref && (
                              <p className="mt-1 font-mono text-[11px] text-stone-600">
                                {pub.external_ref}
                              </p>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </div>
              </CardContent>
            </Card>
          </>
        )}
      </div>
    </section>
  );
}
