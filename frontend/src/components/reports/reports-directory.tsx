"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowRight, FileText, Filter, RefreshCw, RotateCcw } from "lucide-react";
import { useAuth } from "@/components/auth/auth-provider";
import { PaginationBar } from "@/components/shared/pagination-bar";
import { EmptyState, ErrorState } from "@/components/shared/state-views";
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
import { ApiError, fetchReportDetail, fetchReports } from "@/lib/api";
import { formatUtcTimestamp } from "@/lib/format";
import {
  getConfidenceMeta,
  getFreshnessMeta,
  getPublicationLifecycleMeta,
  getReportHref,
  getReportTypeMeta,
  getStatusMeta,
} from "@/lib/report-helpers";
import type {
  AiReportSummary,
  PaginatedResponse,
  ReportScope,
  ReportStatus,
  ReportType,
} from "@/types/api";

const PAGE_SIZE = 15;

interface HydratedMeta {
  freshness?: string;
  confidence?: string;
}

export function ReportsDirectory() {
  const { isAdmin } = useAuth();
  const [publicOnly, setPublicOnly] = React.useState(true);
  const [reportType, setReportType] = React.useState<"" | ReportType>("");
  const [scope, setScope] = React.useState<"" | ReportScope>("");
  const [status, setStatus] = React.useState<"" | ReportStatus>("");
  const [mintInput, setMintInput] = React.useState("");
  const [mintFilter, setMintFilter] = React.useState("");
  const [offset, setOffset] = React.useState(0);
  const [refreshTick, setRefreshTick] = React.useState(0);

  // If administrator logs out, immediately revert archive view to public-only.
  React.useEffect(() => {
    if (!isAdmin) {
      setPublicOnly(true);
      setStatus("");
    }
  }, [isAdmin]);

  const effectivePublicOnly = isAdmin ? publicOnly : true;

  const [page, setPage] = React.useState<PaginatedResponse<AiReportSummary> | null>(null);
  const [metaById, setMetaById] = React.useState<Record<string, HydratedMeta>>({});
  const [loading, setLoading] = React.useState(true);
  const [refreshing, setRefreshing] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function load() {
      try {
        const res = await fetchReports({
          publicOnly: effectivePublicOnly,
          reportType: reportType || undefined,
          scope: scope || undefined,
          status: !effectivePublicOnly && status ? status : undefined,
          mint: mintFilter.length >= 32 ? mintFilter : undefined,
          limit: PAGE_SIZE,
          offset,
          signal: controller.signal,
        });
        if (!active) return;
        setPage(res);
        setError(null);

        const details = await Promise.allSettled(
          res.items.map((item) => fetchReportDetail(item.slug || item.id, { signal: controller.signal }))
        );
        if (!active) return;
        const nextMeta: Record<string, HydratedMeta> = {};
        details.forEach((result, idx) => {
          const id = res.items[idx]?.id;
          if (!id || result.status !== "fulfilled") return;
          nextMeta[id] = {
            freshness: result.value.report_json?.report_freshness,
            confidence: result.value.report_json?.confidence,
          };
        });
        setMetaById(nextMeta);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setError(
          err instanceof ApiError
            ? err.message
            : "An unexpected error occurred while loading research reports."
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
  }, [effectivePublicOnly, reportType, scope, status, mintFilter, offset, refreshTick]);

  const hasFilters = Boolean(reportType || scope || (!effectivePublicOnly && status) || mintFilter);

  return (
    <div className="space-y-6">
      {/* Editorial Header */}
      <div className="flex flex-col justify-between gap-4 border-b border-stone-200/90 pb-5 sm:flex-row sm:items-end">
        <div className="space-y-1.5">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-stone-500">
            Historical Research Archive
          </p>
          <h1 className="font-serif text-2xl font-medium tracking-tight text-stone-900 sm:text-3xl">
            Reports Archive
          </h1>
          <p className="max-w-2xl text-xs leading-relaxed text-stone-600 sm:text-sm">
            Permanent archive of evidence-backed Solana Daily Briefs, 6-hour updates, weekly
            reviews, and secondary intelligence reports with immutable provenance.
          </p>
        </div>

        <div className="flex items-center gap-2">
          {isAdmin && (
            <Link
              href="/review"
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-stone-300 bg-white px-3 text-xs font-medium text-stone-800 hover:bg-stone-50"
            >
              Open Review Desk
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
            disabled={loading || refreshing}
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
            Refresh
          </Button>
        </div>
      </div>

      {error && !loading && (
        <ErrorState
          title="Unable to load research reports"
          message={error}
          onRetry={() => {
            setLoading(true);
            setError(null);
            setRefreshTick((t) => t + 1);
          }}
        />
      )}

      <Card>
        <CardHeader className="space-y-3 border-b border-stone-100">
          <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <CardTitle>Report Directory</CardTitle>
              <CardDescription>
                Filter persisted reports by scope and workflow status. Ordered newest-first.
              </CardDescription>
            </div>
            {page && (
              <span className="font-mono text-[11px] text-stone-500">
                {page.pagination.total} persisted {page.pagination.total === 1 ? "report" : "reports"}
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {isAdmin && (
              <div className="inline-flex rounded-md border border-stone-300 bg-stone-50 p-0.5 text-xs">
                <button
                  type="button"
                  onClick={() => {
                    setPublicOnly(true);
                    setOffset(0);
                  }}
                  className={`rounded px-2.5 py-1 font-medium transition-colors ${
                    publicOnly ? "bg-stone-900 text-stone-50" : "text-stone-700 hover:text-stone-950"
                  }`}
                >
                  Published Public
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setPublicOnly(false);
                    setOffset(0);
                  }}
                  className={`rounded px-2.5 py-1 font-medium transition-colors ${
                    !publicOnly ? "bg-stone-900 text-stone-50" : "text-stone-700 hover:text-stone-950"
                  }`}
                >
                  All (incl. Internal)
                </button>
              </div>
            )}

            <span className="inline-flex items-center gap-1 text-[11px] font-medium text-stone-500">
              <Filter className="h-3 w-3" aria-hidden="true" />
              Filters:
            </span>

            <select
              aria-label="Filter reports by type"
              value={reportType}
              onChange={(e) => {
                setReportType(e.target.value as "" | ReportType);
                setOffset(0);
              }}
              className="h-8 rounded-md border border-stone-300 bg-white px-2.5 text-xs text-stone-800"
            >
              <option value="">All report types</option>
              <option value="daily_brief">Daily Brief</option>
              <option value="market_update_6h">6h Market Update</option>
              <option value="weekly_review">Weekly Review</option>
              <option value="volume_anomalies">Volume Anomalies</option>
              <option value="liquidity_watch">Liquidity Watch</option>
              <option value="market_movers">Market Movers</option>
              <option value="emerging_tokens">Emerging Tokens</option>
              <option value="price_movement">Price Movement</option>
              <option value="onchain_activity">On-chain Activity</option>
              <option value="token_research">Token Research</option>
              <option value="legacy_v1">Legacy V1</option>
            </select>

            <select
              aria-label="Filter reports by scope"
              value={scope}
              onChange={(e) => {
                setScope(e.target.value as "" | ReportScope);
                setOffset(0);
              }}
              className="h-8 rounded-md border border-stone-300 bg-white px-2.5 text-xs text-stone-800"
            >
              <option value="">All scopes</option>
              <option value="ecosystem">Ecosystem</option>
              <option value="market">Market</option>
              <option value="asset">Asset</option>
              <option value="pool">Pool</option>
            </select>

            {isAdmin && !effectivePublicOnly && (
              <select
                aria-label="Filter reports by review status"
                value={status}
                onChange={(e) => {
                  setStatus(e.target.value as "" | ReportStatus);
                  setOffset(0);
                }}
                className="h-8 rounded-md border border-stone-300 bg-white px-2.5 text-xs text-stone-800"
              >
                <option value="">All review statuses</option>
                <option value="draft">Draft</option>
                <option value="in_review">In Review</option>
                <option value="approved">Approved</option>
                <option value="rejected">Rejected</option>
                <option value="published">Published (Telegram)</option>
              </select>
            )}

            <form
              onSubmit={(e) => {
                e.preventDefault();
                setMintFilter(mintInput.trim());
                setOffset(0);
              }}
              className="flex items-center gap-1"
            >
              <input
                type="text"
                aria-label="Filter reports by asset mint address"
                placeholder="Filter by mint address…"
                value={mintInput}
                onChange={(e) => setMintInput(e.target.value)}
                className="h-8 w-44 rounded-md border border-stone-300 bg-white px-2.5 font-mono text-[11px] text-stone-800 placeholder:font-sans placeholder:text-stone-400"
              />
              <Button type="submit" variant="outline" size="sm">
                Apply
              </Button>
            </form>

            {hasFilters && (
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  setReportType("");
                  setScope("");
                  setStatus("");
                  setMintInput("");
                  setMintFilter("");
                  setOffset(0);
                }}
              >
                <RotateCcw className="h-3 w-3" aria-hidden="true" />
                Reset
              </Button>
            )}
          </div>
        </CardHeader>

        <CardContent className="p-0">
          {loading ? (
            <div className="space-y-3 p-5">
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
            </div>
          ) : !page || page.items.length === 0 ? (
            <div className="p-5">
              <EmptyState
                icon={<FileText className="h-4 w-4" aria-hidden="true" />}
                title={
                  hasFilters
                    ? "No reports match the active filters"
                    : "No research reports generated yet"
                }
                description={
                  hasFilters
                    ? "Try clearing the scope or status filter to inspect all persisted reports."
                    : "Generate a draft report via the backend CLI (`backend.scripts.generate_report`) to populate this directory."
                }
              />
            </div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Report</TableHead>
                  <TableHead>Type &amp; Scope</TableHead>
                  <TableHead>Lifecycle</TableHead>
                  <TableHead>Freshness &amp; Confidence</TableHead>
                  <TableHead className="text-right">Published / Generated (UTC)</TableHead>
                  <TableHead className="text-right">Read</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {page.items.map((item) => {
                  const typeMeta = getReportTypeMeta(item.report_type);
                  const pubMeta = getPublicationLifecycleMeta(
                    item.publication_status,
                    item.visibility
                  );
                  const statusMeta = getStatusMeta(item.status);
                  const hydrated = metaById[item.id];
                  const freshnessMeta = getFreshnessMeta(hydrated?.freshness);
                  const confidenceMeta = getConfidenceMeta(hydrated?.confidence);
                  const href = getReportHref(item);

                  return (
                    <TableRow key={item.id}>
                      <TableCell>
                        <div className="space-y-0.5">
                          <Link
                            href={href}
                            className="font-serif text-sm font-medium text-stone-900 underline-offset-4 hover:underline"
                          >
                            {item.title}
                          </Link>
                          <div className="font-mono text-[11px] text-stone-400">
                            {item.slug ? `/reports/${item.slug}` : item.model_name}
                            {item.prompt_version ? ` · ${item.prompt_version}` : ""}
                          </div>
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge variant={typeMeta.variant} className="text-[10px]">
                            {typeMeta.label}
                          </Badge>
                          <Badge variant="outline" className="text-[10px] capitalize">
                            {item.scope_type}
                          </Badge>
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge variant={pubMeta.variant} className="text-[10px]">
                            {pubMeta.label}
                          </Badge>
                          {!publicOnly && item.visibility !== "public" && (
                            <Badge variant={statusMeta.variant} className="text-[10px]">
                              {statusMeta.label}
                            </Badge>
                          )}
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge variant={freshnessMeta.variant} className="text-[10px]">
                            {freshnessMeta.label}
                          </Badge>
                          <Badge variant={confidenceMeta.variant} className="text-[10px]">
                            {confidenceMeta.label}
                          </Badge>
                        </div>
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs text-stone-600">
                        {formatUtcTimestamp(item.published_at ?? item.generated_at)}
                      </TableCell>
                      <TableCell className="text-right">
                        <Link
                          href={href}
                          className="inline-flex items-center gap-1 text-xs font-medium text-stone-800 hover:text-stone-950"
                        >
                          Open
                          <ArrowRight className="h-3 w-3" aria-hidden="true" />
                        </Link>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </CardContent>

        {page && (
          <PaginationBar
            pagination={page.pagination}
            onPageChange={(nextOffset) => setOffset(nextOffset)}
            disabled={loading || refreshing}
          />
        )}
      </Card>
    </div>
  );
}
