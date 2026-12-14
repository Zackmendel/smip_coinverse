"use client";

import * as React from "react";
import Link from "next/link";
import { AlertTriangle, ArrowRight, Clock, ExternalLink } from "lucide-react";
import { EditorialMasthead } from "@/components/editorial/editorial-masthead";
import { MarketSentimentCard } from "@/components/editorial/market-sentiment-card";
import { OnchainActivityCard } from "@/components/editorial/onchain-activity-card";
import { ErrorState } from "@/components/shared/state-views";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError, fetchEditorialHomepage } from "@/lib/api";
import {
  formatPercentChange,
  formatUsdCompact,
  formatUsdPrice,
  formatUtcTimestamp,
  isSafeHttpUrl,
} from "@/lib/format";
import {
  getConfidenceMeta,
  getReportHref,
  getReportTypeMeta,
  type BadgeVariant,
} from "@/lib/report-helpers";
import type {
  EditorialHomepageResponse,
  EditorialSectionEnvelope,
  EditorialSectionStatus,
} from "@/types/api";

function getSectionStatusBadge(status: EditorialSectionStatus): {
  label: string;
  variant: BadgeVariant;
} {
  switch (status) {
    case "available":
      return { label: "Live", variant: "positive" };
    case "stale":
      return { label: "Stale", variant: "warning" };
    case "empty":
      return { label: "No Entries", variant: "muted" };
    case "unavailable":
      return { label: "Unavailable", variant: "negative" };
    case "not_implemented":
      return { label: "Scheduled", variant: "outline" };
  }
}

function BroadsheetColumnHeader({
  kicker,
  title,
  envelope,
  actionHref,
  actionLabel,
}: {
  kicker: string;
  title: string;
  envelope: EditorialSectionEnvelope<unknown>;
  actionHref?: string;
  actionLabel?: string;
}) {
  const statusMeta = getSectionStatusBadge(envelope.section_status);
  return (
    <div className="space-y-1 border-b border-stone-900 pb-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-mono text-[10px] font-semibold uppercase tracking-[0.16em] text-[#9B1C1C]">
          {kicker}
        </span>
        {actionHref && actionLabel && (
          <Link
            href={actionHref}
            className="inline-flex items-center gap-1 font-mono text-[10px] font-medium uppercase tracking-wider text-stone-700 hover:text-[#9B1C1C] hover:underline underline-offset-4"
          >
            {actionLabel}
            <ArrowRight className="h-3 w-3" aria-hidden="true" />
          </Link>
        )}
      </div>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="font-serif text-xl font-semibold tracking-tight text-stone-950">
            {title}
          </h2>
          {envelope.section_status !== "available" && (
            <Badge variant={statusMeta.variant} className="text-[10px]">
              {statusMeta.label}
            </Badge>
          )}
        </div>
        {envelope.as_of && (
          <span className="font-mono text-[10px] text-stone-500">
            {formatUtcTimestamp(envelope.as_of)}
          </span>
        )}
      </div>
    </div>
  );
}

function EditorialNotice({ envelope }: { envelope: EditorialSectionEnvelope<unknown> }) {
  if (!envelope.status_reason && envelope.section_status === "available") return null;
  const isStale = envelope.section_status === "stale";
  return (
    <div
      className={
        isStale
          ? "flex items-start gap-2 border-l-2 border-amber-700 bg-amber-50/80 px-3 py-2 text-xs text-amber-950"
          : "border-l-2 border-stone-300 bg-[#F3F0E8]/60 px-3 py-2 text-xs leading-relaxed text-stone-600"
      }
    >
      {isStale && <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />}
      <p>{envelope.status_reason ?? "No persisted records are currently available for this section."}</p>
    </div>
  );
}

function HomepageSkeleton() {
  return (
    <div className="space-y-6">
      <div className="space-y-3 border-b-2 border-stone-900 pb-6 text-center">
        <Skeleton className="mx-auto h-3 w-48" />
        <Skeleton className="mx-auto h-12 w-80" />
        <Skeleton className="mx-auto h-4 w-full max-w-xl" />
      </div>
      <div className="grid gap-8 lg:grid-cols-12">
        <div className="space-y-4 lg:col-span-8">
          <Skeleton className="h-80 w-full" />
          <div className="grid gap-4 sm:grid-cols-2">
            <Skeleton className="h-40 w-full" />
            <Skeleton className="h-40 w-full" />
          </div>
        </div>
        <div className="space-y-4 lg:col-span-4">
          <Skeleton className="h-56 w-full" />
          <Skeleton className="h-56 w-full" />
        </div>
      </div>
    </div>
  );
}

export function EditorialHomepage() {
  const [data, setData] = React.useState<EditorialHomepageResponse | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [refreshing, setRefreshing] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [refreshTick, setRefreshTick] = React.useState(0);

  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function load() {
      try {
        const res = await fetchEditorialHomepage({ signal: controller.signal });
        if (!active) return;
        setData(res);
        setError(null);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setError(
          err instanceof ApiError
            ? err.message
            : "An unexpected error occurred while loading the SMIP research edition."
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
  }, [refreshTick]);

  if (loading) {
    return <HomepageSkeleton />;
  }

  if (error || !data) {
    return (
      <ErrorState
        title="Unable to Load Research Edition"
        message={error ?? "No editorial payload was returned by the backend API."}
        onRetry={() => {
          setLoading(true);
          setRefreshTick((t) => t + 1);
        }}
      />
    );
  }

  const leadEnvelope = data.lead_edition;
  const leadPayload = leadEnvelope?.data ?? null;
  const selectionMode =
    leadPayload?.selection_mode ?? (data.lead_daily_brief.data ? "primary" : "empty");
  const leadReport = leadPayload?.lead_edition ?? data.lead_daily_brief.data ?? null;
  const previousReport = leadPayload?.previous_edition ?? null;
  const leadTypeMeta = leadReport ? getReportTypeMeta(leadReport.report_type) : null;
  const previousTypeMeta = previousReport ? getReportTypeMeta(previousReport.report_type) : null;
  const isLeadStale =
    leadEnvelope.section_status === "stale" || leadReport?.report_freshness === "historical_stale";

  const latestResearch = data.latest_research;
  const movers = data.market_movers;
  const volSection = data.volume_anomalies;
  const liqSection = data.liquidity_watch;
  const emerging = data.emerging_tokens;
  const news = data.ecosystem_news;
  const snapshot = data.compact_market_snapshot;

  return (
    <div className="space-y-10 pb-8">
      {/* A. Newspaper Broadsheet Masthead */}
      <EditorialMasthead
        asOf={data.as_of}
        coverageNote={data.coverage_note}
        snapshot={snapshot}
        refreshing={refreshing}
        onRefresh={() => {
          setRefreshing(true);
          setRefreshTick((t) => t + 1);
        }}
      />

      {/* B + C (Main Broadsheet 8 cols) & D (Editorial Side Rail 4 cols) */}
      <div className="grid gap-8 lg:grid-cols-12">
        {/* Left + Center Main Broadsheet Columns */}
        <div className="space-y-10 lg:col-span-8 lg:border-r lg:border-stone-300/90 lg:pr-8">
          {/* B. Dominant Lead Edition */}
          <article id="lead-edition" className="scroll-mt-20 space-y-5">
            {leadReport ? (
              <>
                <div className="space-y-3">
                  {/* Category Kicker & Publication Metadata */}
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stone-200 pb-2.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-[11px] font-semibold uppercase tracking-[0.18em] text-[#9B1C1C]">
                        {selectionMode === "primary"
                          ? isLeadStale
                            ? "Older Primary Edition"
                            : "Lead Edition"
                          : "Featured Research"}
                      </span>
                      {leadTypeMeta && (
                        <>
                          <span className="text-stone-300" aria-hidden="true">
                            ·
                          </span>
                          <Badge variant={leadTypeMeta.variant} className="text-[10px]">
                            {leadTypeMeta.label}
                          </Badge>
                        </>
                      )}
                      {selectionMode === "secondary_fallback" && (
                        <Badge variant="outline" className="text-[10px]">
                          Primary Edition Pending
                        </Badge>
                      )}
                      {isLeadStale && (
                        <Badge variant="warning" className="text-[10px]">
                          Stale · Historical Window
                        </Badge>
                      )}
                      {leadReport.confidence && (
                        <Badge
                          variant={getConfidenceMeta(leadReport.confidence).variant}
                          className="text-[10px]"
                        >
                          {getConfidenceMeta(leadReport.confidence).label}
                        </Badge>
                      )}
                    </div>
                    {leadReport.published_at && (
                      <span className="inline-flex items-center gap-1 font-mono text-[11px] text-stone-500">
                        <Clock className="h-3 w-3" aria-hidden="true" />
                        Published {formatUtcTimestamp(leadReport.published_at)}
                      </span>
                    )}
                  </div>

                  {/* Dominant Broadsheet Serif Headline */}
                  <Link href={getReportHref(leadReport)} className="group block">
                    <h2 className="font-serif text-3xl font-semibold leading-[1.14] tracking-tight text-stone-950 group-hover:text-[#9B1C1C] sm:text-[2.35rem]">
                      {leadReport.title}
                    </h2>
                  </Link>

                  {/* Reporting Window Dateline */}
                  {leadReport.coverage_start_at && leadReport.coverage_end_at && (
                    <p className="font-mono text-[11px] text-stone-500">
                      Reporting window: {formatUtcTimestamp(leadReport.coverage_start_at)} →{" "}
                      {formatUtcTimestamp(leadReport.coverage_end_at)}
                    </p>
                  )}
                </div>

                {/* Fallback Notice when Primary Edition is Absent */}
                {selectionMode === "secondary_fallback" && leadPayload?.primary_unavailable_note && (
                  <div className="border-l-2 border-stone-500 bg-[#F3F0E8]/80 px-3.5 py-2.5 text-xs leading-relaxed text-stone-700">
                    {leadPayload.primary_unavailable_note}
                  </div>
                )}

                {/* Preserved Stale Primary Edition Warning */}
                {isLeadStale && (
                  <div
                    role="status"
                    className="flex items-start gap-2.5 border-l-2 border-amber-700 bg-amber-50/90 px-3.5 py-2.5 text-xs leading-relaxed text-amber-950"
                  >
                    <AlertTriangle
                      className="mt-0.5 h-4 w-4 shrink-0 text-amber-700"
                      aria-hidden="true"
                    />
                    <div className="space-y-0.5">
                      <p className="font-semibold">
                        Older Primary Edition — Outside Live Freshness Window
                      </p>
                      <p className="text-amber-900">
                        {leadEnvelope.status_reason ? `${leadEnvelope.status_reason} ` : ""}
                        This report reflects historical observations from its published reporting
                        window rather than current market conditions.
                      </p>
                    </div>
                  </div>
                )}

                {/* Executive Introduction */}
                <p className="font-serif text-base leading-[1.78] text-stone-800 sm:text-[17px]">
                  {leadReport.executive_summary ||
                    "Validated research synthesis available in the full report reader."}
                </p>

                {/* Key Measured Observations */}
                {leadReport.key_highlights && leadReport.key_highlights.length > 0 && (
                  <div className="space-y-2.5 border-t border-stone-200/90 pt-4">
                    <h3 className="font-mono text-[10px] font-semibold uppercase tracking-[0.16em] text-stone-500">
                      Key Measured Observations
                    </h3>
                    <ul className="space-y-2 text-[13px] leading-relaxed text-stone-700 sm:text-sm">
                      {leadReport.key_highlights.map((highlight, idx) => (
                        <li key={idx} className="flex items-start gap-2.5">
                          <span
                            className="mt-2 h-1.5 w-1.5 shrink-0 bg-[#9B1C1C]"
                            aria-hidden="true"
                          />
                          <span>{highlight}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {/* Synthesised Supporting Reports */}
                {leadReport.related_reports.length > 0 && (
                  <div className="space-y-2 border-t border-stone-200/90 pt-4">
                    <h3 className="font-mono text-[10px] font-semibold uppercase tracking-[0.16em] text-stone-500">
                      Synthesised Supporting Briefs
                    </h3>
                    <div className="flex flex-wrap gap-2">
                      {leadReport.related_reports.map((rel, idx) =>
                        rel.slug ? (
                          <Link
                            key={`${rel.slug}-${idx}`}
                            href={`/reports/${encodeURIComponent(rel.slug)}`}
                            className="inline-flex items-center gap-1.5 border border-stone-300 bg-[#F3F0E8]/60 px-2.5 py-1 text-xs font-medium text-stone-800 transition-colors hover:border-stone-900 hover:text-[#9B1C1C]"
                          >
                            <span className="font-mono text-[10px] uppercase tracking-wide text-stone-500">
                              {getReportTypeMeta(rel.report_type ?? undefined).label}
                            </span>
                            <span className="max-w-[220px] truncate">{rel.title ?? rel.slug}</span>
                          </Link>
                        ) : null
                      )}
                    </div>
                  </div>
                )}

                {/* Scope & Limitations Colophon Note */}
                {leadReport.limitations.length > 0 && (
                  <div className="border-t border-stone-200/80 pt-3 text-[11px] leading-relaxed text-stone-600">
                    <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-stone-700">
                      Scope &amp; Limitations:{" "}
                    </span>
                    {leadReport.limitations[0]}
                  </div>
                )}

                {/* Full Report Reader Action Row */}
                <div className="flex flex-wrap items-center justify-between gap-3 border-t border-stone-200 pt-4">
                  <div className="flex flex-wrap items-center gap-3">
                    <Link
                      href={getReportHref(leadReport)}
                      className="inline-flex items-center gap-1.5 bg-stone-950 px-4 py-2 font-mono text-[11px] font-medium uppercase tracking-wider text-stone-50 transition-colors hover:bg-[#9B1C1C]"
                    >
                      Read Full {leadTypeMeta?.label ?? "Edition"}
                      <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                    </Link>
                    <Link
                      href="/reports"
                      className="font-mono text-[11px] uppercase tracking-wider text-stone-700 underline-offset-4 hover:text-[#9B1C1C] hover:underline"
                    >
                      Reports Archive
                    </Link>
                  </div>
                  {leadReport.slug && (
                    <span className="font-mono text-[10px] text-stone-500">
                      /reports/{leadReport.slug}
                    </span>
                  )}
                </div>
              </>
            ) : (
              <div className="space-y-4 border-y border-stone-300 bg-[#F3F0E8]/60 p-6">
                <p className="font-mono text-[10px] font-semibold uppercase tracking-[0.18em] text-[#9B1C1C]">
                  Primary Editions
                </p>
                <h2 className="font-serif text-2xl font-semibold text-stone-950">
                  No Validated Edition Published Yet
                </h2>
                <EditorialNotice envelope={leadEnvelope} />
                <div>
                  <Link
                    href="/reports"
                    className="inline-flex items-center gap-1.5 border border-stone-900 px-3.5 py-2 font-mono text-[11px] font-medium uppercase tracking-wider text-stone-900 hover:bg-stone-900 hover:text-stone-50"
                  >
                    Browse Reports Archive
                    <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                  </Link>
                </div>
              </div>
            )}
          </article>

          {/* C. Supporting Research (Previous Primary Edition + Secondary Briefs Grid) */}
          <section id="supporting-research" className="scroll-mt-20 space-y-6">
            <div className="broadsheet-section-rule" aria-hidden="true" />

            {/* Previous Primary Edition Highlight (only rendered when available) */}
            {previousReport && previousTypeMeta && (
              <div className="space-y-2 border-b border-stone-300 pb-6">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-[10px] font-semibold uppercase tracking-[0.16em] text-[#9B1C1C]">
                      Previous Primary Edition
                    </span>
                    <Badge variant={previousTypeMeta.variant} className="text-[10px]">
                      {previousTypeMeta.label}
                    </Badge>
                    {previousReport.confidence && (
                      <Badge
                        variant={getConfidenceMeta(previousReport.confidence).variant}
                        className="text-[10px]"
                      >
                        {getConfidenceMeta(previousReport.confidence).label}
                      </Badge>
                    )}
                  </div>
                  {previousReport.published_at && (
                    <span className="font-mono text-[10px] text-stone-500">
                      Published {formatUtcTimestamp(previousReport.published_at)}
                    </span>
                  )}
                </div>

                <Link href={getReportHref(previousReport)} className="group block space-y-1.5">
                  <h3 className="font-serif text-xl font-semibold leading-snug text-stone-950 group-hover:text-[#9B1C1C]">
                    {previousReport.title}
                  </h3>
                  {previousReport.coverage_start_at && previousReport.coverage_end_at && (
                    <p className="font-mono text-[10px] text-stone-500">
                      Reporting window: {formatUtcTimestamp(previousReport.coverage_start_at)} →{" "}
                      {formatUtcTimestamp(previousReport.coverage_end_at)}
                    </p>
                  )}
                  {previousReport.executive_summary && (
                    <p className="line-clamp-2 text-sm leading-relaxed text-stone-700">
                      {previousReport.executive_summary}
                    </p>
                  )}
                </Link>

                <Link
                  href={getReportHref(previousReport)}
                  className="inline-flex items-center gap-1 font-mono text-[11px] font-medium uppercase tracking-wider text-stone-800 hover:text-[#9B1C1C] hover:underline underline-offset-4"
                >
                  Read Previous {previousTypeMeta.label}
                  <ArrowRight className="h-3 w-3" aria-hidden="true" />
                </Link>
              </div>
            )}

            {/* Supporting Secondary Research Briefs (2-column newspaper grid) */}
            <div className="space-y-4">
              <BroadsheetColumnHeader
                kicker="Research Wire"
                title="Supporting Research Briefs"
                envelope={latestResearch}
                actionHref="/reports"
                actionLabel="Full Archive"
              />

              {latestResearch.section_status === "stale" && (
                <EditorialNotice envelope={latestResearch} />
              )}

              {latestResearch.data && latestResearch.data.length > 0 ? (
                <div className="grid gap-x-6 gap-y-5 sm:grid-cols-2">
                  {latestResearch.data.map((item) => {
                    const typeMeta = getReportTypeMeta(item.report_type);
                    return (
                      <article
                        key={item.id}
                        className="border-b border-stone-200/90 pb-4 last:border-b-0"
                      >
                        <Link href={getReportHref(item)} className="group block space-y-1.5">
                          <div className="flex flex-wrap items-center justify-between gap-1.5">
                            <span className="font-mono text-[10px] font-semibold uppercase tracking-[0.14em] text-[#9B1C1C]">
                              {typeMeta.label}
                            </span>
                            <span className="font-mono text-[10px] text-stone-500">
                              {formatUtcTimestamp(item.published_at ?? item.generated_at)}
                            </span>
                          </div>
                          <h3 className="font-serif text-base font-semibold leading-snug text-stone-950 group-hover:text-[#9B1C1C]">
                            {item.title}
                          </h3>
                          {item.executive_summary && (
                            <p className="line-clamp-3 text-xs leading-relaxed text-stone-600">
                              {item.executive_summary}
                            </p>
                          )}
                        </Link>
                      </article>
                    );
                  })}
                </div>
              ) : (
                <EditorialNotice envelope={latestResearch} />
              )}
            </div>
          </section>
        </div>

        {/* D. Editorial Side Rail (4 cols) */}
        <aside aria-label="Editorial side rail" className="space-y-8 lg:col-span-4">
          {/* Market Movers Ledger */}
          <section className="space-y-3">
            <BroadsheetColumnHeader
              kicker="Markets Desk"
              title="Market Movers"
              envelope={movers}
              actionHref={
                movers.data?.latest_report_slug
                  ? `/reports/${encodeURIComponent(movers.data.latest_report_slug)}`
                  : "/markets"
              }
              actionLabel={movers.data?.latest_report_slug ? "Read Brief" : "Markets"}
            />
            {movers.section_status !== "available" && <EditorialNotice envelope={movers} />}
            {movers.data && movers.data.items.length > 0 && (
              <ul className="divide-y divide-stone-200/90">
                {movers.data.items.map((m) => {
                  const pct = formatPercentChange(m.price_change_24h_pct);
                  return (
                    <li
                      key={m.asset_id}
                      className="flex items-center justify-between gap-3 py-2.5 first:pt-0 last:pb-0"
                    >
                      <Link
                        href={`/markets/${encodeURIComponent(m.mint_address)}`}
                        className="min-w-0 flex-1 hover:underline"
                      >
                        <p className="truncate text-xs font-semibold text-stone-950">
                          {m.symbol ?? "UNKNOWN"}{" "}
                          <span className="font-normal text-stone-500">{m.name ?? ""}</span>
                        </p>
                        <p className="font-mono text-[10px] text-stone-500">
                          Vol 24h {formatUsdCompact(m.aggregated_volume_24h_usd)}
                        </p>
                      </Link>
                      <div className="shrink-0 text-right font-mono tabular-nums">
                        <p className="text-xs font-medium text-stone-950">
                          {formatUsdPrice(m.aggregated_price_usd)}
                        </p>
                        <p
                          className={
                            pct.direction === "up"
                              ? "text-[11px] font-semibold text-emerald-800"
                              : pct.direction === "down"
                                ? "text-[11px] font-semibold text-[#9B1C1C]"
                                : "text-[11px] text-stone-500"
                          }
                        >
                          {pct.text}
                        </p>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>

          {/* V2.5 Live Deterministic Sentiment & On-Chain Telemetry (reused existing components) */}
          <div className="space-y-6">
            <MarketSentimentCard refreshKey={refreshTick} />
            <OnchainActivityCard refreshKey={refreshTick} />
          </div>

          {/* Editorial & Evidence Standard Box */}
          <section className="space-y-2.5 border-y-2 border-stone-900 bg-[#F3F0E8]/70 px-4 py-4">
            <p className="font-mono text-[10px] font-semibold uppercase tracking-[0.16em] text-[#9B1C1C]">
              Editorial &amp; Evidence Standard
            </p>
            <h3 className="font-serif text-base font-semibold text-stone-950">
              Deterministic Proof Before Publication
            </h3>
            <p className="text-xs leading-relaxed text-stone-700">
              Every SMIP edition is synthesised strictly from persisted PostgreSQL observations.
              Numerical claims are verified deterministically against exact Decimal evidence records
              before public release; unverified or incomplete drafts are withheld.
            </p>
            <div className="flex flex-wrap gap-x-4 gap-y-1 pt-1 font-mono text-[10px] uppercase tracking-wider">
              <Link href="/markets" className="text-stone-800 hover:text-[#9B1C1C] hover:underline">
                Markets Explorer →
              </Link>
              <Link
                href="/intelligence"
                className="text-stone-800 hover:text-[#9B1C1C] hover:underline"
              >
                Intelligence Signals →
              </Link>
            </div>
          </section>
        </aside>
      </div>

      {/* Below-the-Fold 3-Column Market Dispatches Wire */}
      <section id="market-dispatches" className="scroll-mt-20 space-y-6">
        <div className="broadsheet-double-rule" aria-hidden="true" />
        <div className="grid gap-8 lg:grid-cols-3">
          {/* Column 1: Unusual Volume Activity */}
          <div className="space-y-3 lg:border-r lg:border-stone-300/90 lg:pr-6">
            <BroadsheetColumnHeader
              kicker="DEX Surveillance"
              title="Unusual Volume"
              envelope={volSection}
              actionHref={
                volSection.data?.latest_report_slug
                  ? `/reports/${encodeURIComponent(volSection.data.latest_report_slug)}`
                  : "/intelligence"
              }
              actionLabel={volSection.data?.latest_report_slug ? "Read Brief" : "Signals"}
            />
            {volSection.section_status !== "available" && <EditorialNotice envelope={volSection} />}
            {volSection.data && volSection.data.events.length > 0 && (
              <ul className="divide-y divide-stone-200/80">
                {volSection.data.events.map((ev) => (
                  <li key={ev.id} className="py-2.5 first:pt-0 last:pb-0">
                    <Link
                      href={`/intelligence/${encodeURIComponent(ev.id)}`}
                      className="group block space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2 font-mono text-[10px]">
                        <span className="uppercase tracking-wider text-[#9B1C1C]">
                          {ev.event_type.replace(/_/g, " ")}
                        </span>
                        <span className="text-stone-500">
                          {formatUtcTimestamp(ev.detected_at)}
                        </span>
                      </div>
                      <p className="font-serif text-sm font-medium leading-snug text-stone-950 group-hover:text-[#9B1C1C]">
                        {ev.title}
                      </p>
                      {ev.summary && (
                        <p className="line-clamp-2 text-xs text-stone-600">{ev.summary}</p>
                      )}
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {/* Column 2: Liquidity Watch */}
          <div className="space-y-3 lg:border-r lg:border-stone-300/90 lg:pr-6">
            <BroadsheetColumnHeader
              kicker="Pool Depth"
              title="Liquidity Watch"
              envelope={liqSection}
              actionHref={
                liqSection.data?.latest_report_slug
                  ? `/reports/${encodeURIComponent(liqSection.data.latest_report_slug)}`
                  : "/intelligence"
              }
              actionLabel={liqSection.data?.latest_report_slug ? "Read Brief" : "Signals"}
            />
            {liqSection.section_status !== "available" && <EditorialNotice envelope={liqSection} />}
            {liqSection.data && liqSection.data.events.length > 0 && (
              <ul className="divide-y divide-stone-200/80">
                {liqSection.data.events.map((ev) => (
                  <li key={ev.id} className="py-2.5 first:pt-0 last:pb-0">
                    <Link
                      href={`/intelligence/${encodeURIComponent(ev.id)}`}
                      className="group block space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2 font-mono text-[10px]">
                        <span className="uppercase tracking-wider text-[#9B1C1C]">
                          {ev.event_type.replace(/_/g, " ")}
                        </span>
                        <span className="text-stone-500">
                          {formatUtcTimestamp(ev.detected_at)}
                        </span>
                      </div>
                      <p className="font-serif text-sm font-medium leading-snug text-stone-950 group-hover:text-[#9B1C1C]">
                        {ev.title}
                      </p>
                      {ev.summary && (
                        <p className="line-clamp-2 text-xs text-stone-600">{ev.summary}</p>
                      )}
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {/* Column 3: Emerging Tokens & Discovered Pools */}
          <div className="space-y-3">
            <BroadsheetColumnHeader
              kicker="Discovery Desk"
              title="Emerging Pools"
              envelope={emerging}
              actionHref={
                emerging.data?.latest_report_slug
                  ? `/reports/${encodeURIComponent(emerging.data.latest_report_slug)}`
                  : "/markets"
              }
              actionLabel={emerging.data?.latest_report_slug ? "Read Brief" : "Pools"}
            />
            {emerging.section_status !== "available" && <EditorialNotice envelope={emerging} />}
            {emerging.data && emerging.data.pools.length > 0 && (
              <ul className="divide-y divide-stone-200/80">
                {emerging.data.pools.map((p) => (
                  <li
                    key={p.pool_id}
                    className="flex items-center justify-between gap-3 py-2.5 first:pt-0 last:pb-0"
                  >
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <Link
                        href={`/markets/pools/${encodeURIComponent(p.pool_address)}`}
                        className="block truncate font-serif text-sm font-medium text-stone-950 hover:text-[#9B1C1C] hover:underline"
                      >
                        {p.name ?? p.pool_address}
                      </Link>
                      <p className="font-mono text-[10px] text-stone-500">
                        {p.dex_name ?? "DEX"} · {p.monitoring_status} · {p.discovery_source}
                      </p>
                    </div>
                    <div className="shrink-0 text-right font-mono text-[11px] tabular-nums">
                      <p className="text-stone-950">Liq {formatUsdCompact(p.pool_liquidity_usd)}</p>
                      <p className="text-stone-500">Vol {formatUsdCompact(p.pool_volume_24h_usd)}</p>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </section>

      {/* Third-Party Ecosystem News Wire */}
      <section id="ecosystem-wire" className="scroll-mt-20 space-y-4">
        <div className="broadsheet-section-rule" aria-hidden="true" />
        <BroadsheetColumnHeader
          kicker="External Publisher Wire"
          title="Ecosystem News"
          envelope={news}
          actionHref="/intelligence"
          actionLabel="All News"
        />
        {news.section_status !== "available" && <EditorialNotice envelope={news} />}
        {news.data && news.data.length > 0 && (
          <ul className="grid gap-x-8 gap-y-4 md:grid-cols-2">
            {news.data.map((item) => {
              const safeLink = isSafeHttpUrl(item.url);
              return (
                <li key={item.id} className="border-b border-stone-200/80 pb-3">
                  <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[10px]">
                    <span className="uppercase tracking-wider text-stone-600">
                      External · {item.source_name ?? item.source}
                    </span>
                    <span className="text-stone-500">
                      {formatUtcTimestamp(item.published_at ?? item.ingested_at)}
                    </span>
                  </div>
                  {safeLink ? (
                    <a
                      href={item.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="mt-1 inline-flex items-start gap-1.5 font-serif text-sm font-medium leading-snug text-stone-950 hover:text-[#9B1C1C] hover:underline"
                    >
                      <span>{item.title}</span>
                      <ExternalLink
                        className="mt-0.5 h-3 w-3 shrink-0 text-stone-400"
                        aria-hidden="true"
                      />
                    </a>
                  ) : (
                    <p className="mt-1 font-serif text-sm font-medium text-stone-950">
                      {item.title}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        )}
        {news.coverage_note && (
          <p className="font-mono text-[10px] text-stone-500">{news.coverage_note}</p>
        )}
      </section>

      {/* E. Broadsheet Colophon Footer */}
      <footer className="space-y-4 pt-2">
        <div className="broadsheet-double-rule" aria-hidden="true" />
        <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-start">
          <div className="space-y-1">
            <p className="font-serif text-lg font-semibold text-stone-950">
              The SMIP Dispatch
            </p>
            <p className="max-w-2xl text-xs leading-relaxed text-stone-600">
              Published by the Solana Market Intelligence Platform. All research editions and
              metrics are descriptive summaries of persisted, bounded tracked observations — never
              investment advice, trading signals, or exhaustive Solana network coverage.
            </p>
          </div>
          <div className="flex shrink-0 flex-col items-start gap-1.5 font-mono text-[10px] uppercase tracking-wider text-stone-600 sm:items-end">
            <span>Edition assembled {formatUtcTimestamp(data.as_of)}</span>
            <div className="flex flex-wrap gap-x-4 gap-y-1">
              <Link href="/reports" className="hover:text-[#9B1C1C] hover:underline">
                Archive
              </Link>
              <Link href="/markets" className="hover:text-[#9B1C1C] hover:underline">
                Markets
              </Link>
              <Link href="/intelligence" className="hover:text-[#9B1C1C] hover:underline">
                Intelligence
              </Link>
              <Link href="/my-intelligence" className="hover:text-[#9B1C1C] hover:underline">
                Workspace
              </Link>
            </div>
          </div>
        </div>
      </footer>
    </div>
  );
}
