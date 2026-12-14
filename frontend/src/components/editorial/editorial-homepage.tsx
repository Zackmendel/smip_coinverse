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
    <div className="space-y-1 border-b-2 border-[var(--editorial-ink)] pb-2">
      <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[10px]">
        <span className="font-semibold uppercase tracking-[0.16em] text-[var(--editorial-crimson)]">{kicker}</span>
        {actionHref && actionLabel && (
          <Link
            href={actionHref}
            className="inline-flex items-center gap-1 font-semibold uppercase tracking-wider text-[var(--editorial-ink)] underline-offset-4 hover:text-[var(--editorial-crimson)] hover:underline"
          >
            {actionLabel}
            <ArrowRight className="h-3 w-3" aria-hidden="true" />
          </Link>
        )}
      </div>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="font-display text-xl font-bold tracking-tight text-[var(--editorial-ink)]">{title}</h2>
          {envelope.section_status !== "available" && (
            <Badge variant={statusMeta.variant} className="text-[10px]">
              {statusMeta.label}
            </Badge>
          )}
        </div>
        {envelope.as_of && (
          <span className="font-mono text-[10px] text-[var(--editorial-muted)]">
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
          ? "flex items-start gap-2 border-l-2 border-amber-800 bg-amber-50/90 px-3 py-2 text-xs text-amber-950"
          : "border-l-2 border-[var(--editorial-rule)] bg-[var(--editorial-paper-dark)]/50 px-3 py-2 text-xs leading-relaxed text-[var(--editorial-muted)]"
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
      <div className="grid grid-cols-1 gap-3 border-b-2 border-[var(--editorial-ink)] pb-4 md:grid-cols-12">
        <Skeleton className="h-20 md:col-span-3" />
        <Skeleton className="h-20 md:col-span-6" />
        <Skeleton className="h-20 md:col-span-3" />
      </div>
      <div className="grid gap-6 lg:grid-cols-12">
        <div className="space-y-4 lg:col-span-8">
          <Skeleton className="h-80 w-full" />
          <div className="grid gap-4 sm:grid-cols-2">
            <Skeleton className="h-44 w-full" />
            <Skeleton className="h-44 w-full" />
          </div>
        </div>
        <div className="space-y-4 lg:col-span-4">
          <Skeleton className="h-60 w-full" />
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

  const editionLabel =
    selectionMode === "primary" && leadTypeMeta
      ? `${leadTypeMeta.label}${isLeadStale ? " · Older Edition" : ""}`
      : selectionMode === "secondary_fallback"
        ? "Secondary Fallback Edition"
        : "Edition Pending";

  const latestResearch = data.latest_research;
  const movers = data.market_movers;
  const volSection = data.volume_anomalies;
  const liqSection = data.liquidity_watch;
  const emerging = data.emerging_tokens;
  const news = data.ecosystem_news;
  const snapshot = data.compact_market_snapshot;

  return (
    <div className="space-y-8 pb-8">
      {/* A. Newspaper Broadsheet Masthead */}
      <EditorialMasthead
        asOf={data.as_of}
        editionLabel={editionLabel}
        coverageNote={data.coverage_note}
        snapshot={snapshot}
        onchainActivity={data.onchain_activity}
        refreshing={refreshing}
        onRefresh={() => {
          setRefreshing(true);
          setRefreshTick((t) => t + 1);
        }}
      />

      {/* B + C (Main Broadsheet 8 cols) & D (Editorial Side Rail 4 cols) */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* Left + Center 8 Columns */}
        <div className="min-w-0 space-y-6 lg:col-span-8 lg:border-r lg:border-[var(--editorial-rule)] lg:pr-6">
          {/* B. Dominant Lead Edition */}
          <article id="lead-edition" className="scroll-mt-20 border-b-2 border-[var(--editorial-ink)] pb-6">
            {leadReport ? (
              <div className="space-y-4">
                {/* Top Kicker & Dateline */}
                <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[11px] text-[var(--editorial-muted)]">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold uppercase text-[var(--editorial-crimson)]">
                      {selectionMode === "primary"
                        ? isLeadStale
                          ? "Older Primary Dispatch"
                          : "Lead Dispatch"
                        : "Featured Research"}
                      {leadTypeMeta ? ` · ${leadTypeMeta.label}` : ""}
                    </span>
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
                  </div>
                  {leadReport.published_at && (
                    <span className="inline-flex items-center gap-1 uppercase">
                      <Clock className="h-3 w-3" aria-hidden="true" />
                      Published {formatUtcTimestamp(leadReport.published_at)}
                    </span>
                  )}
                </div>

                {/* Giant Playfair Display Broadsheet Headline */}
                <Link href={getReportHref(leadReport)} className="group block">
                  <h2 className="break-words font-display text-3xl font-black leading-[1.08] tracking-tight text-[var(--editorial-ink)] group-hover:text-[var(--editorial-crimson)] sm:text-4xl lg:text-[42px]">
                    {leadReport.title}
                  </h2>
                </Link>

                {/* Byline & Reporting Window Strip */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-y border-[var(--editorial-rule)] py-1.5 font-mono text-[11px] text-[var(--editorial-muted)]">
                  <span>
                    BY SMIP RESEARCH DESK · VALIDATED POSTGRESQL EVIDENCE
                    {leadReport.confidence
                      ? ` · ${getConfidenceMeta(leadReport.confidence).label.toUpperCase()}`
                      : ""}
                  </span>
                  {leadReport.coverage_start_at && leadReport.coverage_end_at && (
                    <span>
                      WINDOW: {formatUtcTimestamp(leadReport.coverage_start_at)} →{" "}
                      {formatUtcTimestamp(leadReport.coverage_end_at)}
                    </span>
                  )}
                </div>

                {/* Fallback Notice when Primary Edition is Absent */}
                {selectionMode === "secondary_fallback" && leadPayload?.primary_unavailable_note && (
                  <div className="border-l-2 border-[var(--editorial-ink)] bg-[var(--editorial-paper-dark)]/60 px-3.5 py-2.5 text-xs leading-relaxed text-[var(--editorial-ink)]">
                    {leadPayload.primary_unavailable_note}
                  </div>
                )}

                {/* Preserved Stale Primary Edition Warning */}
                {isLeadStale && (
                  <div
                    role="status"
                    className="flex items-start gap-2.5 border border-amber-800/70 bg-amber-50/90 px-3.5 py-2.5 text-xs leading-relaxed text-amber-950"
                  >
                    <AlertTriangle
                      className="mt-0.5 h-4 w-4 shrink-0 text-amber-800"
                      aria-hidden="true"
                    />
                    <div className="space-y-0.5">
                      <p className="font-mono text-[11px] font-semibold uppercase tracking-wider">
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

                {/* 2-Column Editorial Lead Copy (Drop-Cap Executive Summary + Key Measured Observations) */}
                <div
                  className={
                    leadReport.key_highlights && leadReport.key_highlights.length > 0
                      ? "grid grid-cols-1 gap-5 md:grid-cols-2"
                      : "space-y-4"
                  }
                >
                  <p className="drop-cap font-serif text-[16px] leading-relaxed text-[var(--editorial-ink)]">
                    {leadReport.executive_summary ||
                      "Validated research synthesis available in the full report reader."}
                  </p>

                  <div className="flex flex-col justify-between space-y-4">
                    {leadReport.key_highlights && leadReport.key_highlights.length > 0 && (
                      <div className="space-y-2 border-t border-[var(--editorial-rule)] pt-3 md:border-t-0 md:pt-0">
                        <h3 className="font-mono text-[10px] font-semibold uppercase tracking-[0.16em] text-[var(--editorial-muted)]">
                          Key Measured Observations
                        </h3>
                        <ul className="space-y-2 font-serif text-[14px] leading-relaxed text-[var(--editorial-ink)]/90">
                          {leadReport.key_highlights.map((highlight, idx) => (
                            <li key={idx} className="flex items-start gap-2">
                              <span
                                className="mt-2 h-1.5 w-1.5 shrink-0 bg-[var(--editorial-crimson)]"
                                aria-hidden="true"
                              />
                              <span>{highlight}</span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}

                    <div className="flex flex-wrap items-center gap-2 pt-1 font-mono text-[11px]">
                      <Link
                        href={getReportHref(leadReport)}
                        className="inline-flex items-center gap-1.5 bg-[var(--editorial-ink)] px-3.5 py-2 font-semibold uppercase text-[var(--editorial-paper)] transition-colors hover:bg-[var(--editorial-crimson)]"
                      >
                        Read Full Dispatch →
                      </Link>
                      <Link
                        href="/reports"
                        className="border border-[var(--editorial-ink)] bg-[var(--editorial-paper)] px-3 py-2 font-semibold uppercase text-[var(--editorial-ink)] transition-colors hover:bg-[var(--editorial-paper-dark)]"
                      >
                        Reports Archive
                      </Link>
                    </div>
                  </div>
                </div>

                {/* Synthesised Supporting Reports */}
                {leadReport.related_reports.length > 0 && (
                  <div className="space-y-2 border-t border-[var(--editorial-rule)] pt-3">
                    <h3 className="font-mono text-[10px] font-semibold uppercase tracking-[0.16em] text-[var(--editorial-muted)]">
                      Synthesised Supporting Briefs
                    </h3>
                    <div className="flex flex-wrap gap-2">
                      {leadReport.related_reports.map((rel, idx) =>
                        rel.slug ? (
                          <Link
                            key={`${rel.slug}-${idx}`}
                            href={`/reports/${encodeURIComponent(rel.slug)}`}
                            className="inline-flex items-center gap-1.5 border border-[var(--editorial-ink)] bg-[var(--editorial-paper-dark)]/45 px-2.5 py-1 font-mono text-[11px] text-[var(--editorial-ink)] transition-colors hover:bg-[var(--editorial-ink)] hover:text-[var(--editorial-paper)]"
                          >
                            <span className="uppercase opacity-75">
                              {getReportTypeMeta(rel.report_type ?? undefined).label}
                            </span>
                            <span className="max-w-[220px] truncate font-sans font-medium">
                              {rel.title ?? rel.slug}
                            </span>
                          </Link>
                        ) : null
                      )}
                    </div>
                  </div>
                )}

                {/* Scope & Limitations Footer Line */}
                {leadReport.limitations.length > 0 && (
                  <div className="border-t border-[var(--editorial-rule)] pt-2.5 font-mono text-[11px] leading-relaxed text-[var(--editorial-muted)]">
                    <span className="font-semibold uppercase text-[var(--editorial-ink)]">
                      Scope &amp; Limitations:{" "}
                    </span>
                    {leadReport.limitations[0]}
                  </div>
                )}
              </div>
            ) : (
              <div className="space-y-4 border border-[var(--editorial-ink)] bg-[var(--editorial-paper-dark)]/45 p-5">
                <p className="font-mono text-[11px] font-semibold uppercase tracking-wider text-[var(--editorial-crimson)]">
                  Primary Editions
                </p>
                <h2 className="font-display text-2xl font-bold text-[var(--editorial-ink)]">
                  No Validated Edition Published Yet
                </h2>
                <EditorialNotice envelope={leadEnvelope} />
                <div>
                  <Link
                    href="/reports"
                    className="inline-flex items-center gap-1.5 border border-[var(--editorial-ink)] bg-[var(--editorial-ink)] px-3.5 py-2 font-mono text-[11px] font-semibold uppercase text-[var(--editorial-paper)] hover:bg-[var(--editorial-crimson)]"
                  >
                    Browse Reports Archive →
                  </Link>
                </div>
              </div>
            )}
          </article>

          {/* C. Supporting Research (Previous Primary Edition + 2-Col Secondary Briefs) */}
          <section id="supporting-research" className="scroll-mt-20 space-y-5">
            {/* Previous Primary Edition Highlight (only rendered when available) */}
            {previousReport && previousTypeMeta && (
              <div className="space-y-2 border-b border-[var(--editorial-rule)] pb-5">
                <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[11px]">
                  <span className="font-semibold uppercase text-[var(--editorial-crimson)]">
                    Previous Primary Edition · {previousTypeMeta.label}
                  </span>
                  {previousReport.published_at && (
                    <span className="text-[var(--editorial-muted)]">
                      Published {formatUtcTimestamp(previousReport.published_at)}
                    </span>
                  )}
                </div>

                <Link href={getReportHref(previousReport)} className="group block space-y-1">
                  <h3 className="font-display text-2xl font-bold leading-tight text-[var(--editorial-ink)] group-hover:text-[var(--editorial-crimson)]">
                    {previousReport.title}
                  </h3>
                  {previousReport.coverage_start_at && previousReport.coverage_end_at && (
                    <p className="font-mono text-[10px] text-[var(--editorial-muted)]">
                      WINDOW: {formatUtcTimestamp(previousReport.coverage_start_at)} →{" "}
                      {formatUtcTimestamp(previousReport.coverage_end_at)}
                    </p>
                  )}
                  {previousReport.executive_summary && (
                    <p className="line-clamp-2 font-serif text-[15px] leading-relaxed text-[var(--editorial-ink)]/90">
                      {previousReport.executive_summary}
                    </p>
                  )}
                </Link>

                <Link
                  href={getReportHref(previousReport)}
                  className="inline-block font-mono text-[11px] font-semibold uppercase underline underline-offset-4 hover:text-[var(--editorial-crimson)]"
                >
                  Open Previous {previousTypeMeta.label} →
                </Link>
              </div>
            )}

            {/* Supporting Secondary Research Briefs */}
            <div className="space-y-4">
              <div className="flex items-center gap-2 font-mono text-[11px] font-semibold uppercase tracking-widest text-[var(--editorial-muted)]">
                <span>{"{ SUPPORTING RESEARCH BRIEFS }"}</span>
                <span className="flex-1 border-b border-[var(--editorial-rule)]" />
                <Link
                  href="/reports"
                  className="text-[var(--editorial-ink)] underline-offset-4 hover:text-[var(--editorial-crimson)] hover:underline"
                >
                  All Reports →
                </Link>
              </div>

              {latestResearch.section_status === "stale" && (
                <EditorialNotice envelope={latestResearch} />
              )}

              {latestResearch.data && latestResearch.data.length > 0 ? (
                <div className="grid grid-cols-1 gap-6 md:grid-cols-2">
                  {latestResearch.data.map((item, idx) => {
                    const typeMeta = getReportTypeMeta(item.report_type);
                    return (
                      <article
                        key={item.id}
                        className={`flex flex-col justify-between border-b border-[var(--editorial-rule)] pb-4 ${
                          idx % 2 === 0 ? "md:border-r md:border-[var(--editorial-rule)] md:pr-5" : ""
                        }`}
                      >
                        <div>
                          <div className="mb-1 flex flex-wrap items-center justify-between gap-1 font-mono text-[11px]">
                            <span className="font-semibold uppercase text-[var(--editorial-crimson)]">
                              {typeMeta.label}
                            </span>
                            <span className="text-[10px] text-[var(--editorial-muted)]">
                              {formatUtcTimestamp(item.published_at ?? item.generated_at)}
                            </span>
                          </div>
                          <Link href={getReportHref(item)} className="group block">
                            <h3 className="mb-2 font-display text-xl font-bold leading-tight text-[var(--editorial-ink)] group-hover:text-[var(--editorial-crimson)]">
                              {item.title}
                            </h3>
                          </Link>
                          {item.executive_summary && (
                            <p className="mb-3 line-clamp-3 font-serif text-[14px] leading-relaxed text-[var(--editorial-ink)]/90">
                              {item.executive_summary}
                            </p>
                          )}
                        </div>
                        <div className="flex items-center justify-between border-t border-[var(--editorial-rule)]/70 pt-2 font-mono text-[11px]">
                          <Link
                            href={getReportHref(item)}
                            className="font-semibold uppercase underline underline-offset-4 hover:text-[var(--editorial-crimson)]"
                          >
                            Open Brief →
                          </Link>
                          <span className="text-[10px] uppercase text-[var(--editorial-muted)]">
                            {item.scope_type}
                          </span>
                        </div>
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

        {/* D. Right 4 Columns: Market Ledger Box, Live V2.5 Telemetry & Charter */}
        <aside aria-label="Editorial side rail" className="space-y-6 lg:col-span-4">
          {/* Compact Market Ledger Box (inverted solid-ink header matching reference) */}
          <section className="border-2 border-[var(--editorial-ink)] bg-[var(--editorial-paper)]">
            <div className="flex items-center justify-between bg-[var(--editorial-ink)] px-3 py-2 font-mono text-[11px] font-semibold uppercase tracking-wider text-[var(--editorial-paper)]">
              <span>Market Ledger · Movers</span>
              <span>
                {movers.section_status === "stale" ? "STALE" : "COINGECKO"}
              </span>
            </div>

            <div className="p-3">
              {movers.section_status !== "available" && (
                <div className="mb-2.5">
                  <EditorialNotice envelope={movers} />
                </div>
              )}

              {movers.data && movers.data.items.length > 0 ? (
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse font-mono text-[11px] tabular-nums">
                    <thead>
                      <tr className="border-b-2 border-[var(--editorial-ink)] text-left text-[var(--editorial-muted)]">
                        <th className="py-1.5">TOKEN</th>
                        <th className="py-1.5 text-right">PRICE</th>
                        <th className="py-1.5 text-right">24H</th>
                        <th className="py-1.5 text-right">VOL 24H</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--editorial-rule)]">
                      {movers.data.items.map((m) => {
                        const pct = formatPercentChange(m.price_change_24h_pct);
                        return (
                          <tr key={m.asset_id} className="hover:bg-[var(--editorial-paper-dark)]/50">
                            <td className="py-1.5 pr-2 font-semibold text-[var(--editorial-ink)]">
                              <Link
                                href={`/markets/${encodeURIComponent(m.mint_address)}`}
                                className="hover:text-[var(--editorial-crimson)] hover:underline"
                              >
                                {m.symbol ?? "UNKNOWN"}
                              </Link>
                            </td>
                            <td className="py-1.5 text-right text-[var(--editorial-ink)]">
                              {formatUsdPrice(m.aggregated_price_usd)}
                            </td>
                            <td
                              className={`py-1.5 text-right font-semibold ${
                                pct.direction === "up"
                                  ? "text-[var(--editorial-forest)]"
                                  : pct.direction === "down"
                                    ? "text-[var(--editorial-crimson)]"
                                    : "text-[var(--editorial-muted)]"
                              }`}
                            >
                              {pct.text}
                            </td>
                            <td className="py-1.5 text-right text-[var(--editorial-muted)]">
                              {formatUsdCompact(m.aggregated_volume_24h_usd)}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              ) : null}

              <Link
                href={
                  movers.data?.latest_report_slug
                    ? `/reports/${encodeURIComponent(movers.data.latest_report_slug)}`
                    : "/markets"
                }
                className="mt-3 block w-full border border-[var(--editorial-ink)] bg-[var(--editorial-paper-dark)]/70 py-2 text-center font-mono text-[11px] font-semibold uppercase text-[var(--editorial-ink)] transition-colors hover:bg-[var(--editorial-ink)] hover:text-[var(--editorial-paper)]"
              >
                {movers.data?.latest_report_slug
                  ? "Read Market Movers Brief →"
                  : "Open Full Markets Desk →"}
              </Link>
            </div>
          </section>

          {/* V2.5 Live Deterministic Sentiment & On-Chain Telemetry */}
          <div className="space-y-5">
            <MarketSentimentCard refreshKey={refreshTick} />
            <OnchainActivityCard refreshKey={refreshTick} />
          </div>

          {/* Editorial Verification Charter Box */}
          <section className="border border-[var(--editorial-ink)] bg-[var(--editorial-paper)] p-3.5 font-mono text-[11px] leading-relaxed">
            <div className="mb-2 border-b border-[var(--editorial-rule)] pb-1.5 font-semibold uppercase text-[var(--editorial-ink)]">
              Editorial Standard · No Predictions
            </div>
            <p className="text-[var(--editorial-muted)]">
              Every headline and metric in The SMIP Dispatch is validated deterministically against
              persisted PostgreSQL observations and exact Decimal evidence records. Unverified
              drafts are withheld — never price targets or promotional hype.
            </p>
            <div className="mt-2.5 flex flex-wrap gap-3 pt-1 uppercase">
              <Link href="/markets" className="font-semibold text-[var(--editorial-ink)] underline hover:text-[var(--editorial-crimson)]">
                Markets →
              </Link>
              <Link
                href="/intelligence"
                className="font-semibold text-[var(--editorial-ink)] underline hover:text-[var(--editorial-crimson)]"
              >
                Intelligence →
              </Link>
            </div>
          </section>
        </aside>
      </div>

      {/* Below-the-Fold 3-Column Wire Dispatches */}
      <section id="market-dispatches" className="scroll-mt-20 space-y-5">
        <div className="broadsheet-double-rule" aria-hidden="true" />
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
          {/* Column 1: Unusual Volume */}
          <div className="space-y-3 lg:border-r lg:border-[var(--editorial-rule)] lg:pr-5">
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
              <ul className="divide-y divide-[var(--editorial-rule)]">
                {volSection.data.events.map((ev) => (
                  <li key={ev.id} className="py-2.5 first:pt-0 last:pb-0">
                    <Link
                      href={`/intelligence/${encodeURIComponent(ev.id)}`}
                      className="group block space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2 font-mono text-[10px]">
                        <span className="font-semibold uppercase text-[var(--editorial-crimson)]">
                          {ev.event_type.replace(/_/g, " ")}
                        </span>
                        <span className="text-[var(--editorial-muted)]">
                          {formatUtcTimestamp(ev.detected_at)}
                        </span>
                      </div>
                      <p className="font-serif text-[15px] font-medium leading-snug text-[var(--editorial-ink)] group-hover:text-[var(--editorial-crimson)]">
                        {ev.title}
                      </p>
                      {ev.summary && (
                        <p className="line-clamp-2 font-serif text-xs text-[var(--editorial-muted)]">
                          {ev.summary}
                        </p>
                      )}
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {/* Column 2: Liquidity Watch */}
          <div className="space-y-3 lg:border-r lg:border-[var(--editorial-rule)] lg:pr-5">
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
              <ul className="divide-y divide-[var(--editorial-rule)]">
                {liqSection.data.events.map((ev) => (
                  <li key={ev.id} className="py-2.5 first:pt-0 last:pb-0">
                    <Link
                      href={`/intelligence/${encodeURIComponent(ev.id)}`}
                      className="group block space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2 font-mono text-[10px]">
                        <span className="font-semibold uppercase text-[var(--editorial-crimson)]">
                          {ev.event_type.replace(/_/g, " ")}
                        </span>
                        <span className="text-[var(--editorial-muted)]">
                          {formatUtcTimestamp(ev.detected_at)}
                        </span>
                      </div>
                      <p className="font-serif text-[15px] font-medium leading-snug text-[var(--editorial-ink)] group-hover:text-[var(--editorial-crimson)]">
                        {ev.title}
                      </p>
                      {ev.summary && (
                        <p className="line-clamp-2 font-serif text-xs text-[var(--editorial-muted)]">
                          {ev.summary}
                        </p>
                      )}
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {/* Column 3: Emerging Pools */}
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
              <ul className="divide-y divide-[var(--editorial-rule)]">
                {emerging.data.pools.map((p) => (
                  <li
                    key={p.pool_id}
                    className="flex items-center justify-between gap-3 py-2.5 first:pt-0 last:pb-0"
                  >
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <Link
                        href={`/markets/pools/${encodeURIComponent(p.pool_address)}`}
                        className="block truncate font-serif text-[15px] font-medium text-[var(--editorial-ink)] hover:text-[var(--editorial-crimson)] hover:underline"
                      >
                        {p.name ?? p.pool_address}
                      </Link>
                      <p className="font-mono text-[10px] text-[var(--editorial-muted)]">
                        {p.dex_name ?? "DEX"} · {p.monitoring_status} · {p.discovery_source}
                      </p>
                    </div>
                    <div className="shrink-0 text-right font-mono text-[11px] tabular-nums">
                      <p className="text-[var(--editorial-ink)]">Liq {formatUsdCompact(p.pool_liquidity_usd)}</p>
                      <p className="text-[var(--editorial-muted)]">Vol {formatUsdCompact(p.pool_volume_24h_usd)}</p>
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
          <ul className="grid gap-x-8 gap-y-3 md:grid-cols-2">
            {news.data.map((item) => {
              const safeLink = isSafeHttpUrl(item.url);
              return (
                <li key={item.id} className="border-b border-[var(--editorial-rule)] pb-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[10px]">
                    <span className="uppercase tracking-wider text-[var(--editorial-muted)]">
                      External · {item.source_name ?? item.source}
                    </span>
                    <span className="text-[var(--editorial-muted)]">
                      {formatUtcTimestamp(item.published_at ?? item.ingested_at)}
                    </span>
                  </div>
                  {safeLink ? (
                    <a
                      href={item.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="mt-1 inline-flex items-start gap-1.5 font-serif text-[15px] font-medium leading-snug text-[var(--editorial-ink)] hover:text-[var(--editorial-crimson)] hover:underline"
                    >
                      <span>{item.title}</span>
                      <ExternalLink
                        className="mt-0.5 h-3 w-3 shrink-0 text-[var(--editorial-muted)]"
                        aria-hidden="true"
                      />
                    </a>
                  ) : (
                    <p className="mt-1 font-serif text-[15px] font-medium text-[var(--editorial-ink)]">
                      {item.title}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        )}
        {news.coverage_note && (
          <p className="font-mono text-[10px] text-[var(--editorial-muted)]">{news.coverage_note}</p>
        )}
      </section>

      {/* E. Broadsheet Print Footer */}
      <footer className="mt-6 flex flex-col justify-between gap-3 border-t-2 border-[var(--editorial-ink)] pt-4 font-mono text-[11px] text-[var(--editorial-muted)] sm:flex-row sm:items-center">
        <div>
          THE SMIP DISPATCH · EVIDENCE-ONLY RESEARCH · ASSEMBLED {formatUtcTimestamp(data.as_of)}
        </div>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 uppercase">
          <span>NOT FINANCIAL ADVICE</span>
          <Link href="/reports" className="text-[var(--editorial-ink)] hover:text-[var(--editorial-crimson)] hover:underline">
            Archive
          </Link>
          <Link href="/markets" className="text-[var(--editorial-ink)] hover:text-[var(--editorial-crimson)] hover:underline">
            Markets
          </Link>
          <Link
            href="/intelligence"
            className="text-[var(--editorial-ink)] hover:text-[var(--editorial-crimson)] hover:underline"
          >
            Intelligence
          </Link>
        </div>
      </footer>
    </div>
  );
}
