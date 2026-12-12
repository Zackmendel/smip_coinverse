"use client";

import * as React from "react";
import Link from "next/link";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Clock,
  Database,
  ExternalLink,
  RefreshCw,
} from "lucide-react";
import { useAuth } from "@/components/auth/auth-provider";
import { DistributionPrep } from "@/components/reports/distribution-prep";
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
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { ApiError, fetchReportDetail } from "@/lib/api";
import { formatUtcTimestamp, isSafeHttpUrl } from "@/lib/format";
import {
  getConfidenceMeta,
  getDecisionMeta,
  getEvidenceTag,
  getFreshnessMeta,
  getPublicationLifecycleMeta,
  getReportTypeMeta,
  getStatusMeta,
  isEvidenceCited,
} from "@/lib/report-helpers";
import type { AiReportDetail, ReportEvidence, ReportObservation } from "@/types/api";

function ObservationSection({
  title,
  description,
  items,
}: {
  title: string;
  description: string;
  items: ReportObservation[];
}) {
  if (items.length === 0) return null;

  return (
    <Card>
      <CardHeader className="border-b border-stone-100">
        <CardTitle>{title}</CardTitle>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent className="divide-y divide-stone-100 pt-4">
        {items.map((obs, idx) => {
          const isFact = obs.classification === "fact";
          return (
            <div key={idx} className="space-y-2 py-3.5 first:pt-0 last:pb-0">
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant={isFact ? "positive" : "secondary"} className="text-[10px]">
                  {isFact ? "Measured Fact" : "Model Interpretation"}
                </Badge>
                {obs.evidence_ids.map((evId) => (
                  <a
                    key={evId}
                    href={`#evidence-${evId}`}
                    className="rounded border border-stone-200 bg-stone-50 px-1.5 py-0.5 font-mono text-[10px] font-medium text-stone-700 transition-colors hover:border-stone-400 hover:bg-stone-100"
                  >
                    {evId}
                  </a>
                ))}
              </div>
              <p className="text-sm leading-relaxed text-stone-800">{obs.statement}</p>
              {obs.numeric_claims && obs.numeric_claims.length > 0 && (
                <div className="flex flex-wrap gap-1.5 pt-0.5">
                  {obs.numeric_claims.map((claim, cIdx) => (
                    <span
                      key={cIdx}
                      className="rounded bg-stone-100 px-2 py-0.5 font-mono text-[10px] text-stone-700"
                    >
                      {claim.metric}: {claim.value} ({claim.unit}) ← {claim.evidence_id}.
                      {claim.evidence_field}
                    </span>
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}

function EvidenceCard({ item }: { item: ReportEvidence }) {
  const tag = getEvidenceTag(item);
  const cited = isEvidenceCited(item);
  const rawRespId = item.evidence_snapshot?.raw_api_response_id;
  const snapshotEntries = Object.entries(item.evidence_snapshot ?? {}).filter(
    ([k]) => k !== "evidence_id" && k !== "cited_in_report" && k !== "raw_api_response_id"
  );

  return (
    <div
      id={`evidence-${tag}`}
      className="scroll-mt-20 rounded-md border border-stone-200/90 bg-white"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stone-100 bg-stone-50/60 px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded bg-stone-900 px-2 py-0.5 font-mono text-[11px] font-semibold text-stone-50">
            {tag}
          </span>
          <Badge variant="outline" className="font-mono text-[10px]">
            {item.evidence_type}
          </Badge>
          <span className="font-mono text-[11px] text-stone-600">source: {item.source}</span>
          {cited === true && (
            <Badge variant="positive" className="text-[10px]">
              Cited in Report
            </Badge>
          )}
          {cited === false && (
            <Badge variant="muted" className="text-[10px]">
              Context Only
            </Badge>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-3 font-mono text-[11px] text-stone-500">
          {item.record_id && <span>record #{item.record_id}</span>}
          {rawRespId !== undefined && rawRespId !== null && (
            <span>raw_resp #{String(rawRespId)}</span>
          )}
          <span>observed: {item.observed_at ? formatUtcTimestamp(item.observed_at) : "—"}</span>
        </div>
      </div>

      <div className="p-4">
        {item.source_url && isSafeHttpUrl(item.source_url) && (
          <div className="mb-3">
            <a
              href={item.source_url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 text-xs font-medium text-stone-800 underline-offset-4 hover:underline"
            >
              External source reference
              <ExternalLink className="h-3 w-3" aria-hidden="true" />
            </a>
          </div>
        )}

        {snapshotEntries.length === 0 ? (
          <UnavailableValue reason="No snapshot fields recorded" />
        ) : (
          <div className="grid gap-x-6 gap-y-1.5 sm:grid-cols-2 lg:grid-cols-3">
            {snapshotEntries.map(([k, v]) => (
              <div key={k} className="flex items-baseline justify-between gap-2 border-b border-stone-100 py-1 text-xs">
                <span className="truncate font-mono text-[11px] text-stone-500">{k}</span>
                <span className="truncate font-mono text-[11px] font-medium text-stone-900">
                  {v === null || v === undefined
                    ? "—"
                    : typeof v === "object"
                      ? JSON.stringify(v)
                      : String(v)}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export function ReportDetail({ reportId }: { reportId: string }) {
  const { isAdmin } = useAuth();
  const [report, setReport] = React.useState<AiReportDetail | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [refreshing, setRefreshing] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [refreshTick, setRefreshTick] = React.useState(0);

  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function load() {
      try {
        const res = await fetchReportDetail(reportId, { signal: controller.signal });
        if (!active) return;
        setReport(res);
        setError(null);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setError(
          err instanceof ApiError
            ? err.status === 404
              ? `Research report ${reportId} was not found.`
              : err.message
            : "An unexpected error occurred while loading the report."
        );
      } finally {
        if (active) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    }

    void load();
    return () => {
      active = false;
      controller.abort();
    };
  }, [reportId, refreshTick]);

  if (loading) {
    return (
      <div className="space-y-6" aria-busy="true" aria-label="Loading research report">
        <Skeleton className="h-5 w-36" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-44 w-full" />
        <Skeleton className="h-64 w-full" />
      </div>
    );
  }

  if (error || !report) {
    return (
      <div className="space-y-4">
        <Link
          href="/reports"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-stone-600 hover:text-stone-900"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Back to Research Reports
        </Link>
        <ErrorState
          title="Report Unavailable"
          message={error ?? "Report could not be loaded."}
          onRetry={() => {
            setLoading(true);
            setError(null);
            setRefreshTick((t) => t + 1);
          }}
        />
      </div>
    );
  }

  const content = report.report_json;
  const typeMeta = getReportTypeMeta(report.report_type);
  const pubMeta = getPublicationLifecycleMeta(report.publication_status, report.visibility);
  const statusMeta = getStatusMeta(report.status);
  const freshnessMeta = getFreshnessMeta(content.report_freshness);
  const confidenceMeta = getConfidenceMeta(content.confidence);
  const isStale = content.report_freshness === "historical_stale";
  const synthesisedReports = (report.relations ?? []).filter(
    (rel) => rel.relation_type === "synthesises_report" && rel.related_report_slug
  );

  return (
    <div className="space-y-6">
      {/* Top Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Link
          href="/reports"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-stone-600 hover:text-stone-900"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Research Reports
        </Link>
        <div className="flex items-center gap-2">
          {isAdmin && (
            <Link
              href={`/review?report=${report.id}`}
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-stone-300 bg-white px-3 text-xs font-medium text-stone-800 hover:bg-stone-50"
            >
              Review Desk
              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
            </Link>
          )}
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              setRefreshing(true);
              setRefreshTick((t) => t + 1);
            }}
            disabled={refreshing}
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
            Refresh
          </Button>
        </div>
      </div>

      {/* Report Masthead */}
      <div className="space-y-3 border-b border-stone-200/90 pb-5">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant={typeMeta.variant}>{typeMeta.label}</Badge>
          <Badge variant={pubMeta.variant}>{pubMeta.label}</Badge>
          {report.visibility !== "public" && (
            <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>
          )}
          <Badge variant="outline" className="capitalize">
            {report.scope_type} scope
          </Badge>
          <Badge variant={freshnessMeta.variant}>{freshnessMeta.label}</Badge>
          <Badge variant={confidenceMeta.variant}>{confidenceMeta.label}</Badge>
        </div>

        <h1 className="font-serif text-2xl font-medium tracking-tight text-stone-900 sm:text-3xl">
          {report.title}
        </h1>

        <div className="flex flex-wrap items-center gap-x-5 gap-y-1 font-mono text-[11px] text-stone-500">
          {report.published_at && (
            <span>Published: {formatUtcTimestamp(report.published_at)}</span>
          )}
          {report.coverage_start_at && report.coverage_end_at && (
            <span>
              Window: {formatUtcTimestamp(report.coverage_start_at)} →{" "}
              {formatUtcTimestamp(report.coverage_end_at)}
            </span>
          )}
          {report.slug && <span>Slug: /reports/{report.slug}</span>}
          <span className="inline-flex items-center gap-1">
            <Clock className="h-3 w-3" aria-hidden="true" />
            As of: {content.as_of ? formatUtcTimestamp(content.as_of) : "—"}
          </span>
          <span>Generated: {formatUtcTimestamp(report.generated_at)}</span>
          <span>Model: {report.model_name}</span>
          {report.prompt_version && <span>Prompt: {report.prompt_version}</span>}
          <span>Evidence rows: {report.evidence.length}</span>
        </div>
      </div>

      {/* Historical / Stale Freshness Caveat */}
      {isStale && (
        <div className="flex items-start gap-2.5 rounded-lg border border-amber-200/90 bg-amber-50/75 px-4 py-3 text-xs text-amber-950">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" aria-hidden="true" />
          <div className="space-y-0.5">
            <p className="font-medium">
              Historical Snapshot Report — Evidence exceeded freshness SLA at generation time.
            </p>
            <p className="text-[11px] opacity-85">
              Evidence window:{" "}
              {content.earliest_evidence_at ? formatUtcTimestamp(content.earliest_evidence_at) : "—"}{" "}
              to {content.latest_evidence_at ? formatUtcTimestamp(content.latest_evidence_at) : "—"}.
              Do not interpret these observations as live market conditions.
            </p>
          </div>
        </div>
      )}

      {/* Synthesised Supporting Reports (V2.3/V2.4) */}
      {synthesisedReports.length > 0 && (
        <Card>
          <CardHeader className="border-b border-stone-100">
            <CardTitle>Synthesised Supporting Reports</CardTitle>
            <CardDescription>
              Validated secondary reports persisted in PostgreSQL and synthesised into this
              edition.
            </CardDescription>
          </CardHeader>
          <CardContent className="pt-4">
            <div className="grid gap-2.5 sm:grid-cols-2">
              {synthesisedReports.map((rel) => {
                const relType = getReportTypeMeta(rel.related_report_type ?? undefined);
                return (
                  <Link
                    key={rel.id}
                    href={`/reports/${encodeURIComponent(rel.related_report_slug!)}`}
                    className="group flex items-center justify-between gap-2 rounded-md border border-stone-200 bg-stone-50/70 px-3.5 py-2.5 transition-colors hover:border-stone-400 hover:bg-stone-100/70"
                  >
                    <div className="min-w-0 space-y-0.5">
                      <Badge variant={relType.variant} className="text-[10px]">
                        {relType.label}
                      </Badge>
                      <p className="truncate font-serif text-sm font-medium text-stone-900 group-hover:underline">
                        {rel.related_report_title ?? rel.related_report_slug}
                      </p>
                    </div>
                    <ArrowRight
                      className="h-3.5 w-3.5 shrink-0 text-stone-400 group-hover:text-stone-700"
                      aria-hidden="true"
                    />
                  </Link>
                );
              })}
            </div>
          </CardContent>
        </Card>
      )}

      {/* Executive Summary & Market Conditions */}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader className="border-b border-stone-100">
            <CardTitle>Executive Summary</CardTitle>
            <CardDescription>AI synthesis grounded in the immutable evidence below.</CardDescription>
          </CardHeader>
          <CardContent className="pt-4">
            <p className="text-sm leading-relaxed text-stone-800">
              {content.executive_summary ?? "No executive summary recorded."}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="border-b border-stone-100">
            <CardTitle>Market Conditions</CardTitle>
            <CardDescription>Context across observed token and pool snapshots.</CardDescription>
          </CardHeader>
          <CardContent className="pt-4">
            <p className="text-sm leading-relaxed text-stone-800">
              {content.market_conditions ?? "No market conditions section recorded."}
            </p>
          </CardContent>
        </Card>
      </div>

      {/* Structured Observations (Fact vs Interpretation) */}
      <ObservationSection
        title="Key Observations"
        description="Distinguishes measured source facts from model-generated interpretations. Click any evidence tag to inspect the underlying snapshot."
        items={content.key_observations ?? []}
      />

      <ObservationSection
        title="Positive Developments"
        description="Constructive observations grounded in the cited evidence."
        items={content.positive_developments ?? []}
      />

      <ObservationSection
        title="Risk Factors"
        description="Identified liquidity, concentration, or data-coverage risks."
        items={content.risk_factors ?? []}
      />

      <ObservationSection
        title="Intelligence Events Cited"
        description="Deterministic anomaly signals referenced by this report."
        items={content.intelligence_events ?? []}
      />

      {/* Limitations & Data Gaps */}
      <Card>
        <CardHeader className="border-b border-stone-100">
          <CardTitle>Limitations &amp; Data Gaps</CardTitle>
          <CardDescription>
            Deterministic caveats and coverage boundaries preserved at generation time.
          </CardDescription>
        </CardHeader>
        <CardContent className="pt-4">
          {!content.limitations || content.limitations.length === 0 ? (
            <p className="text-xs text-stone-500">No explicit limitations listed.</p>
          ) : (
            <ul className="list-disc space-y-1.5 pl-5 text-xs leading-relaxed text-stone-700">
              {content.limitations.map((lim, idx) => (
                <li key={idx}>{lim}</li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      {/* Immutable Evidence Package */}
      <section aria-label="Supporting immutable evidence" className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Database className="h-4 w-4 text-stone-500" aria-hidden="true" />
            <h2 className="font-serif text-lg font-medium text-stone-900">
              Immutable Supporting Evidence ({report.evidence.length})
            </h2>
          </div>
          <Badge variant="outline" className="font-mono text-[10px]">
            APPEND-ONLY · POSTGRESQL VERIFIED
          </Badge>
        </div>

        {report.evidence.length === 0 ? (
          <EmptyState
            title="No evidence snapshots attached"
            description="No immutable evidence rows were found for this report."
          />
        ) : (
          <div className="space-y-3">
            {report.evidence.map((ev) => (
              <EvidenceCard key={ev.id} item={ev} />
            ))}
          </div>
        )}
      </section>

      {/* Approval Audit Trail & Distribution Prep (Administrator Only) */}
      {isAdmin && (
        <>
          <Card>
            <CardHeader className="border-b border-stone-100">
              <CardTitle>Human Approval History</CardTitle>
              <CardDescription>
                Append-only audit trail recorded in `report_approvals`. Historical decisions are never
                overwritten.
              </CardDescription>
            </CardHeader>
            <CardContent className="p-0">
              {report.approvals.length === 0 ? (
                <div className="p-5 text-xs text-stone-500">
                  No human review decisions recorded yet.
                </div>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow className="hover:bg-transparent">
                      <TableHead>Decision</TableHead>
                      <TableHead>Reviewer (Local ID)</TableHead>
                      <TableHead>Notes</TableHead>
                      <TableHead className="text-right">Decided (UTC)</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {report.approvals.map((ap) => {
                      const dec = getDecisionMeta(ap.decision);
                      return (
                        <TableRow key={ap.id}>
                          <TableCell>
                            <Badge variant={dec.variant}>{dec.label}</Badge>
                          </TableCell>
                          <TableCell className="font-mono text-xs text-stone-800">
                            {ap.reviewer}
                          </TableCell>
                          <TableCell className="text-xs text-stone-700">
                            {ap.notes ?? <UnavailableValue reason="No reviewer notes provided" />}
                          </TableCell>
                          <TableCell className="text-right font-mono text-xs text-stone-500">
                            {formatUtcTimestamp(ap.decided_at)}
                          </TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </Table>
              )}
            </CardContent>
          </Card>

          <DistributionPrep report={report} onReportUpdated={(updated) => setReport(updated)} />
        </>
      )}
    </div>
  );
}
