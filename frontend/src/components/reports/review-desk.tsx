"use client";

import * as React from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ClipboardCheck,
  Lock,
  RefreshCw,
  RotateCcw,
  SendHorizontal,
  ShieldAlert,
  Wallet,
  XCircle,
} from "lucide-react";
import { useAuth } from "@/components/auth/auth-provider";
import { DistributionPrep } from "@/components/reports/distribution-prep";
import { PaginationBar } from "@/components/shared/pagination-bar";
import { EmptyState, ErrorState, UnavailableValue } from "@/components/shared/state-views";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  ApiError,
  approveReport,
  fetchReportDetail,
  fetchReports,
  rejectReport,
  requestReportChanges,
  submitReportForReview,
} from "@/lib/api";
import { formatUtcTimestamp } from "@/lib/format";
import {
  getConfidenceMeta,
  getDecisionMeta,
  getEvidenceTag,
  getFreshnessMeta,
  getStatusMeta,
} from "@/lib/report-helpers";
import type {
  AiReportDetail,
  AiReportSummary,
  PaginatedResponse,
  ReportStatus,
} from "@/types/api";

const QUEUE_TABS: ReadonlyArray<{ value: "" | ReportStatus; label: string }> = [
  { value: "in_review", label: "In Review" },
  { value: "draft", label: "Drafts" },
  { value: "approved", label: "Approved" },
  { value: "rejected", label: "Rejected" },
  { value: "", label: "All" },
];

const QUEUE_PAGE_SIZE = 15;

export function ReviewDesk() {
  const {
    isAdmin,
    loading: authLoading,
    authenticating,
    error: authError,
    loginWithPhantom,
  } = useAuth();

  if (authLoading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-10 w-64" />
        <Skeleton className="h-56 w-full" />
      </div>
    );
  }

  if (!isAdmin) {
    return (
      <div className="mx-auto max-w-xl py-8">
        <Card className="border-stone-300 bg-white">
          <CardHeader className="space-y-2 border-b border-stone-100">
            <div className="flex items-center gap-2 text-stone-700">
              <Lock className="h-4 w-4" aria-hidden="true" />
              <span className="text-[11px] font-semibold uppercase tracking-[0.14em]">
                Administrator Access Required
              </span>
            </div>
            <CardTitle className="font-serif text-2xl font-medium text-stone-950">
              Review Desk &amp; Distribution Controls
            </CardTitle>
            <CardDescription className="text-xs leading-relaxed text-stone-600">
              Internal reports, draft review queues, approval decisions, and Telegram distribution
              controls are restricted to the authorised SMIP Solana administrator wallet.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4 pt-5">
            {authError && (
              <div
                role="alert"
                className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-900"
              >
                {authError}
              </div>
            )}
            <div className="flex flex-wrap items-center gap-3">
              <Button
                onClick={() => void loginWithPhantom()}
                disabled={authenticating}
              >
                <Wallet className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                {authenticating ? "Waiting for Phantom signature…" : "Connect Phantom Admin Wallet"}
              </Button>
              <Link
                href="/"
                className="text-xs font-medium text-stone-700 underline-offset-4 hover:underline"
              >
                Return to Public Research Edition
              </Link>
            </div>
            <p className="text-[11px] leading-relaxed text-stone-500">
              Signature-only authentication (SIWS). No blockchain transaction is sent and no gas
              fees are incurred.
            </p>
          </CardContent>
        </Card>
      </div>
    );
  }

  return <AuthenticatedReviewDesk />;
}

function AuthenticatedReviewDesk() {
  const searchParams = useSearchParams();
  const initialReportId = searchParams.get("report");

  const [statusTab, setStatusTab] = React.useState<"" | ReportStatus>(
    initialReportId ? "" : "in_review"
  );
  const [offset, setOffset] = React.useState(0);
  const [queuePage, setQueuePage] = React.useState<PaginatedResponse<AiReportSummary> | null>(null);
  const [queueLoading, setQueueLoading] = React.useState(true);
  const [queueError, setQueueError] = React.useState<string | null>(null);

  const [selectedId, setSelectedId] = React.useState<string | null>(initialReportId);
  const [selectedReport, setSelectedReport] = React.useState<AiReportDetail | null>(null);
  const [detailLoading, setDetailLoading] = React.useState(false);
  const [detailError, setDetailError] = React.useState<string | null>(null);

  // Temporary local/trusted-network reviewer identity (never fabricated/prefilled)
  const [reviewer, setReviewer] = React.useState("");
  const [notes, setNotes] = React.useState("");
  const [submitting, setSubmitting] = React.useState(false);
  const [actionError, setActionError] = React.useState<string | null>(null);
  const [actionSuccess, setActionSuccess] = React.useState<string | null>(null);

  const [refreshTick, setRefreshTick] = React.useState(0);

  // Load report queue
  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function loadQueue() {
      setQueueLoading(true);
      try {
        const res = await fetchReports({
          status: statusTab || undefined,
          limit: QUEUE_PAGE_SIZE,
          offset,
          signal: controller.signal,
        });
        if (!active) return;
        setQueuePage(res);
        setQueueError(null);
        setSelectedId((prev) => {
          if (prev && res.items.some((r) => r.id === prev)) return prev;
          if (initialReportId && prev === initialReportId) return prev;
          return res.items[0]?.id ?? null;
        });
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setQueueError(
          err instanceof ApiError
            ? err.message
            : "An unexpected error occurred while loading the review queue."
        );
      } finally {
        if (active) setQueueLoading(false);
      }
    }

    void loadQueue();
    return () => {
      active = false;
      controller.abort();
    };
  }, [statusTab, offset, refreshTick, initialReportId]);

  // Load selected report detail
  React.useEffect(() => {
    if (!selectedId) return;
    const controller = new AbortController();
    let active = true;
    const targetId = selectedId;

    async function loadDetail() {
      setDetailLoading(true);
      try {
        const res = await fetchReportDetail(targetId, { signal: controller.signal });
        if (!active) return;
        setSelectedReport(res);
        setDetailError(null);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setDetailError(
          err instanceof ApiError
            ? err.message
            : "An unexpected error occurred while loading report details."
        );
      } finally {
        if (active) setDetailLoading(false);
      }
    }

    void loadDetail();
    return () => {
      active = false;
      controller.abort();
    };
  }, [selectedId, refreshTick]);

  const activeReport = selectedId && selectedReport?.id === selectedId ? selectedReport : null;

  const runAction = async (
    kind: "submit" | "approve" | "request_changes" | "reject"
  ) => {
    if (!activeReport) return;
    setActionError(null);
    setActionSuccess(null);

    const cleanReviewer = reviewer.trim();
    const cleanNotes = notes.trim();

    if (kind !== "submit" && !cleanReviewer) {
      setActionError("Enter a reviewer identifier before recording a review decision.");
      return;
    }
    if ((kind === "request_changes" || kind === "reject") && !cleanNotes) {
      setActionError(
        kind === "request_changes"
          ? "Review notes are required when requesting changes."
          : "Review notes are required when rejecting a report."
      );
      return;
    }

    setSubmitting(true);
    try {
      let result;
      if (kind === "submit") {
        result = await submitReportForReview(activeReport.id);
        setActionSuccess("Report submitted to the review queue (draft → in_review).");
      } else if (kind === "approve") {
        result = await approveReport(activeReport.id, {
          reviewer: cleanReviewer,
          notes: cleanNotes || null,
        });
        setActionSuccess("Report approved (in_review → approved). Approval recorded in audit trail.");
        setNotes("");
      } else if (kind === "request_changes") {
        result = await requestReportChanges(activeReport.id, {
          reviewer: cleanReviewer,
          notes: cleanNotes,
        });
        setActionSuccess("Changes requested (in_review → draft). Decision preserved in audit trail.");
        setNotes("");
      } else {
        result = await rejectReport(activeReport.id, {
          reviewer: cleanReviewer,
          notes: cleanNotes,
        });
        setActionSuccess("Report rejected (in_review → rejected). Report cannot be published.");
        setNotes("");
      }

      setSelectedReport(result.report);
      setRefreshTick((t) => t + 1);
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 409) {
          setActionError(
            `Status conflict (HTTP 409): ${err.message}. Refreshing latest report state.`
          );
          setRefreshTick((t) => t + 1);
        } else {
          setActionError(err.message);
        }
      } else {
        setActionError("An unexpected error occurred while submitting the review action.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col justify-between gap-4 border-b border-stone-200/90 pb-5 sm:flex-row sm:items-end">
        <div className="space-y-1.5">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-stone-500">
            Human Governance
          </p>
          <h1 className="font-serif text-2xl font-medium tracking-tight text-stone-900 sm:text-3xl">
            Review Desk
          </h1>
          <p className="max-w-2xl text-xs leading-relaxed text-stone-600 sm:text-sm">
            Review AI-generated research reports against immutable evidence, record append-only
            approval decisions, and prepare approved briefs for distribution.
          </p>
        </div>

        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            setActionError(null);
            setActionSuccess(null);
            setRefreshTick((t) => t + 1);
          }}
          disabled={queueLoading}
        >
          <RefreshCw
            className={`h-3.5 w-3.5 ${queueLoading ? "animate-spin" : ""}`}
            aria-hidden="true"
          />
          Refresh Queue
        </Button>
      </div>

      {/* Explicit Security Limitation Banner */}
      <div
        role="note"
        className="flex items-start gap-2.5 rounded-lg border border-amber-200/90 bg-amber-50/75 px-4 py-3 text-xs text-amber-950"
      >
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" aria-hidden="true" />
        <div className="space-y-0.5">
          <p className="font-medium">
            Local / Trusted-Network Review Mode — Authentication Not Yet Enabled
          </p>
          <p className="text-[11px] leading-relaxed opacity-90">
            The backend approval endpoints currently accept a client-supplied reviewer identifier
            without user authentication or RBAC. Do not expose this Review Desk publicly until
            server-verified authentication, authorization, and server-derived reviewer identity are
            implemented.
          </p>
        </div>
      </div>

      {/* Queue Status Tabs */}
      <div className="flex flex-wrap items-center gap-1.5">
        {QUEUE_TABS.map((tab) => (
          <button
            key={tab.label}
            type="button"
            onClick={() => {
              setStatusTab(tab.value);
              setOffset(0);
              setActionError(null);
              setActionSuccess(null);
            }}
            className={`rounded-md border px-3 py-1.5 text-xs font-medium transition-colors ${
              statusTab === tab.value
                ? "border-stone-900 bg-stone-900 text-stone-50"
                : "border-stone-200 bg-white text-stone-700 hover:bg-stone-50"
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {/* Main Split Workspace */}
      <div className="grid gap-6 lg:grid-cols-12">
        {/* Left Column: Report Queue */}
        <div className="lg:col-span-5">
          <Card>
            <CardHeader className="border-b border-stone-100">
              <CardTitle>
                {QUEUE_TABS.find((t) => t.value === statusTab)?.label ?? "Reports"} Queue
              </CardTitle>
              <CardDescription>
                {queuePage
                  ? `${queuePage.pagination.total} ${
                      queuePage.pagination.total === 1 ? "report" : "reports"
                    } in this view`
                  : "Loading reports…"}
              </CardDescription>
            </CardHeader>

            <CardContent className="p-0">
              {queueError && !queueLoading ? (
                <div className="p-4">
                  <ErrorState
                    title="Queue unavailable"
                    message={queueError}
                    onRetry={() => setRefreshTick((t) => t + 1)}
                  />
                </div>
              ) : queueLoading ? (
                <div className="space-y-2.5 p-4">
                  <Skeleton className="h-16 w-full" />
                  <Skeleton className="h-16 w-full" />
                </div>
              ) : !queuePage || queuePage.items.length === 0 ? (
                <div className="p-4">
                  <EmptyState
                    icon={<ClipboardCheck className="h-4 w-4" aria-hidden="true" />}
                    title="No reports in this queue"
                    description={
                      statusTab === "in_review"
                        ? "No reports are currently awaiting review. Switch to Drafts to submit an eligible draft for review."
                        : "No persisted reports currently match this status filter."
                    }
                  />
                </div>
              ) : (
                <div className="divide-y divide-stone-100">
                  {queuePage.items.map((item) => {
                    const isSelected = item.id === selectedId;
                    const sMeta = getStatusMeta(item.status);
                    return (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() => {
                          setSelectedId(item.id);
                          setActionError(null);
                          setActionSuccess(null);
                        }}
                        className={`block w-full px-4 py-3.5 text-left transition-colors ${
                          isSelected ? "bg-stone-100/90" : "hover:bg-stone-50"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <Badge variant={sMeta.variant} className="text-[10px]">
                            {sMeta.label}
                          </Badge>
                          <span className="font-mono text-[10px] text-stone-400">
                            {formatUtcTimestamp(item.generated_at)}
                          </span>
                        </div>
                        <p className="mt-1.5 line-clamp-2 text-xs font-semibold text-stone-900">
                          {item.title}
                        </p>
                        <p className="mt-1 font-mono text-[10px] uppercase text-stone-500">
                          {item.scope_type} · {item.model_name}
                        </p>
                      </button>
                    );
                  })}
                </div>
              )}
            </CardContent>

            {queuePage && (
              <PaginationBar
                pagination={queuePage.pagination}
                onPageChange={(nextOffset) => setOffset(nextOffset)}
                disabled={queueLoading}
              />
            )}
          </Card>
        </div>

        {/* Right Column: Report Review Inspector */}
        <div className="space-y-6 lg:col-span-7">
          {!selectedId ? (
            <Card>
              <CardContent className="p-6">
                <EmptyState
                  icon={<ClipboardCheck className="h-4 w-4" aria-hidden="true" />}
                  title="Select a report to review"
                  description="Choose a report from the queue on the left to inspect its findings, evidence, and approval history."
                />
              </CardContent>
            </Card>
          ) : detailLoading && !activeReport ? (
            <Card>
              <CardContent className="space-y-3 p-6">
                <Skeleton className="h-6 w-2/3" />
                <Skeleton className="h-20 w-full" />
                <Skeleton className="h-32 w-full" />
              </CardContent>
            </Card>
          ) : detailError && !activeReport ? (
            <ErrorState
              title="Unable to load selected report"
              message={detailError}
              onRetry={() => setRefreshTick((t) => t + 1)}
            />
          ) : activeReport ? (
            <>
              {/* Report Summary Card */}
              <Card>
                <CardHeader className="space-y-2 border-b border-stone-100">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant={getStatusMeta(activeReport.status).variant}>
                        {getStatusMeta(activeReport.status).label}
                      </Badge>
                      <Badge variant="outline" className="capitalize">
                        {activeReport.scope_type}
                      </Badge>
                      <Badge
                        variant={getFreshnessMeta(activeReport.report_json.report_freshness).variant}
                        className="text-[10px]"
                      >
                        {getFreshnessMeta(activeReport.report_json.report_freshness).label}
                      </Badge>
                      <Badge
                        variant={getConfidenceMeta(activeReport.report_json.confidence).variant}
                        className="text-[10px]"
                      >
                        {getConfidenceMeta(activeReport.report_json.confidence).label}
                      </Badge>
                    </div>
                    <Link
                      href={`/reports/${activeReport.id}`}
                      className="inline-flex items-center gap-1 text-xs font-medium text-stone-800 hover:underline"
                    >
                      Full Report
                      <ArrowRight className="h-3 w-3" aria-hidden="true" />
                    </Link>
                  </div>

                  <CardTitle className="font-serif text-lg font-medium">
                    {activeReport.title}
                  </CardTitle>
                  <CardDescription className="font-mono text-[11px]">
                    As of:{" "}
                    {activeReport.report_json.as_of
                      ? formatUtcTimestamp(activeReport.report_json.as_of)
                      : "—"}{" "}
                    · Evidence: {activeReport.evidence.length} snapshots · Decisions:{" "}
                    {activeReport.approvals.length}
                  </CardDescription>
                </CardHeader>

                <CardContent className="space-y-4 pt-4">
                  <div>
                    <p className="text-[11px] font-semibold uppercase tracking-wider text-stone-500">
                      Executive Summary
                    </p>
                    <p className="mt-1 text-xs leading-relaxed text-stone-800">
                      {activeReport.report_json.executive_summary ?? "No executive summary."}
                    </p>
                  </div>

                  {activeReport.report_json.limitations &&
                    activeReport.report_json.limitations.length > 0 && (
                      <div>
                        <p className="text-[11px] font-semibold uppercase tracking-wider text-stone-500">
                          Key Limitations
                        </p>
                        <ul className="mt-1 list-disc space-y-1 pl-4 text-xs text-stone-600">
                          {activeReport.report_json.limitations.slice(0, 3).map((lim, i) => (
                            <li key={i}>{lim}</li>
                          ))}
                        </ul>
                      </div>
                    )}

                  {/* Evidence Quick Links */}
                  <div>
                    <p className="text-[11px] font-semibold uppercase tracking-wider text-stone-500">
                      Attached Evidence ({activeReport.evidence.length})
                    </p>
                    <div className="mt-1.5 flex flex-wrap gap-1.5">
                      {activeReport.evidence.map((ev) => {
                        const tag = getEvidenceTag(ev);
                        return (
                          <Link
                            key={ev.id}
                            href={`/reports/${activeReport.id}#evidence-${tag}`}
                            className="rounded border border-stone-200 bg-stone-50 px-2 py-0.5 font-mono text-[10px] text-stone-700 hover:border-stone-400"
                          >
                            {tag} · {ev.evidence_type}
                          </Link>
                        );
                      })}
                    </div>
                  </div>
                </CardContent>
              </Card>

              {/* Review Action Controls */}
              <Card>
                <CardHeader className="border-b border-stone-100">
                  <CardTitle>Workflow Actions</CardTitle>
                  <CardDescription>
                    Enforced transitions: draft → in_review → approved | rejected | draft (changes
                    requested).
                  </CardDescription>
                </CardHeader>
                <CardContent className="space-y-4 pt-4">
                  {actionError && (
                    <div
                      role="alert"
                      className="flex items-start gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-900"
                    >
                      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red-700" aria-hidden="true" />
                      <span>{actionError}</span>
                    </div>
                  )}

                  {actionSuccess && (
                    <div
                      role="status"
                      className="flex items-start gap-2 rounded-md border border-teal-200 bg-teal-50 px-3 py-2.5 text-xs text-teal-900"
                    >
                      <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-teal-700" aria-hidden="true" />
                      <span>{actionSuccess}</span>
                    </div>
                  )}

                  {activeReport.status === "draft" && (
                    <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                      <p className="text-xs text-stone-600">
                        This draft is eligible to enter the human review queue. Submitting moves
                        status to <span className="font-mono font-medium">in_review</span>.
                      </p>
                      <Button
                        onClick={() => void runAction("submit")}
                        disabled={submitting}
                        className="shrink-0"
                      >
                        <SendHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
                        Submit for Review
                      </Button>
                    </div>
                  )}

                  {activeReport.status === "in_review" && (
                    <div className="space-y-4">
                      <div className="space-y-1.5">
                        <label
                          htmlFor="smip-reviewer-input"
                          className="block text-xs font-medium text-stone-800"
                        >
                          Reviewer Identifier (local unauthenticated ID){" "}
                          <span className="text-red-700">*</span>
                        </label>
                        <input
                          id="smip-reviewer-input"
                          type="text"
                          value={reviewer}
                          onChange={(e) => setReviewer(e.target.value)}
                          placeholder="e.g. analyst_name"
                          maxLength={128}
                          className="h-9 w-full rounded-md border border-stone-300 bg-white px-3 text-xs text-stone-900 placeholder:text-stone-400 focus:border-stone-500 focus:outline-none focus:ring-1 focus:ring-stone-400"
                        />
                      </div>

                      <div className="space-y-1.5">
                        <label
                          htmlFor="smip-review-notes"
                          className="block text-xs font-medium text-stone-800"
                        >
                          Review Notes{" "}
                          <span className="font-normal text-stone-500">
                            (optional for Approve; required for Request Changes and Reject)
                          </span>
                        </label>
                        <textarea
                          id="smip-review-notes"
                          rows={3}
                          value={notes}
                          onChange={(e) => setNotes(e.target.value)}
                          placeholder="Document verification findings, required revisions, or rejection rationale…"
                          maxLength={2000}
                          className="w-full rounded-md border border-stone-300 bg-white p-3 text-xs text-stone-900 placeholder:text-stone-400 focus:border-stone-500 focus:outline-none focus:ring-1 focus:ring-stone-400"
                        />
                      </div>

                      <div className="flex flex-wrap items-center gap-2 pt-1">
                        <Button
                          onClick={() => void runAction("approve")}
                          disabled={submitting}
                          className="bg-teal-800 text-white hover:bg-teal-900"
                        >
                          <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                          Approve Report
                        </Button>
                        <Button
                          variant="outline"
                          onClick={() => void runAction("request_changes")}
                          disabled={submitting}
                        >
                          <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                          Request Changes
                        </Button>
                        <Button
                          variant="outline"
                          onClick={() => void runAction("reject")}
                          disabled={submitting}
                          className="border-red-200 text-red-800 hover:bg-red-50 hover:text-red-900"
                        >
                          <XCircle className="h-3.5 w-3.5" aria-hidden="true" />
                          Reject Report
                        </Button>
                      </div>
                    </div>
                  )}

                  {activeReport.status === "approved" && (
                    <p className="text-xs text-teal-900">
                      This report has been approved. Approval does not automatically publish; use
                      the Distribution Preparation panel below to copy formatted drafts.
                    </p>
                  )}

                  {activeReport.status === "rejected" && (
                    <p className="text-xs text-red-900">
                      This report has been rejected and cannot be approved or published. Generate a
                      new draft report if revised analysis is needed.
                    </p>
                  )}

                  {activeReport.status === "published" && (
                    <p className="text-xs text-stone-700">
                      This report is marked as published. Historical evidence and approval records
                      remain immutable.
                    </p>
                  )}
                </CardContent>
              </Card>

              {/* Approval Audit Trail */}
              <Card>
                <CardHeader className="border-b border-stone-100">
                  <CardTitle>Approval History ({activeReport.approvals.length})</CardTitle>
                  <CardDescription>
                    Append-only review decisions preserved in PostgreSQL.
                  </CardDescription>
                </CardHeader>
                <CardContent className="pt-4">
                  {activeReport.approvals.length === 0 ? (
                    <p className="text-xs text-stone-500">
                      No review decisions recorded for this report yet.
                    </p>
                  ) : (
                    <div className="divide-y divide-stone-100">
                      {activeReport.approvals.map((ap) => {
                        const dec = getDecisionMeta(ap.decision);
                        return (
                          <div key={ap.id} className="space-y-1 py-3 first:pt-0 last:pb-0">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex items-center gap-2">
                                <Badge variant={dec.variant} className="text-[10px]">
                                  {dec.label}
                                </Badge>
                                <span className="font-mono text-xs font-medium text-stone-800">
                                  {ap.reviewer}
                                </span>
                              </div>
                              <span className="font-mono text-[11px] text-stone-400">
                                {formatUtcTimestamp(ap.decided_at)}
                              </span>
                            </div>
                            <p className="text-xs text-stone-600">
                              {ap.notes ?? <UnavailableValue reason="No notes recorded" />}
                            </p>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </CardContent>
              </Card>

              {/* Distribution Prep (unlocked only when approved/published) */}
              <DistributionPrep
                report={activeReport}
                onReportUpdated={(updated) => {
                  setSelectedReport(updated);
                  setRefreshTick((t) => t + 1);
                }}
              />
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}
