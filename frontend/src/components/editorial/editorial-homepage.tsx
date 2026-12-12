"use client";

import * as React from "react";
import Link from "next/link";
import {
  AlertTriangle,
  ArrowRight,
  Clock,
  ExternalLink,
  Newspaper,
  RefreshCw,
  Sparkles,
} from "lucide-react";
import { ErrorState, UnavailableValue } from "@/components/shared/state-views";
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
import { ApiError, fetchEditorialHomepage } from "@/lib/api";
import {
  formatInteger,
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
      return { label: "Scheduled V2.5", variant: "outline" };
  }
}

function SectionStatusHeader({
  eyebrow,
  title,
  envelope,
  actionHref,
  actionLabel,
}: {
  eyebrow: string;
  title: string;
  envelope: EditorialSectionEnvelope<unknown>;
  actionHref?: string;
  actionLabel?: string;
}) {
  const statusMeta = getSectionStatusBadge(envelope.section_status);
  return (
    <div className="flex flex-wrap items-start justify-between gap-2 border-b border-stone-200/80 pb-3">
      <div className="space-y-0.5">
        <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-stone-500">
          {eyebrow}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="font-serif text-lg font-medium tracking-tight text-stone-900 sm:text-xl">
            {title}
          </h2>
          {envelope.section_status !== "available" && (
            <Badge variant={statusMeta.variant} className="text-[10px]">
              {statusMeta.label}
            </Badge>
          )}
        </div>
      </div>
      <div className="flex items-center gap-3">
        {envelope.as_of && (
          <span className="font-mono text-[10px] text-stone-500">
            {formatUtcTimestamp(envelope.as_of)}
          </span>
        )}
        {actionHref && actionLabel && (
          <Link
            href={actionHref}
            className="inline-flex items-center gap-1 text-xs font-medium text-stone-800 underline-offset-4 hover:underline"
          >
            {actionLabel}
            <ArrowRight className="h-3 w-3" aria-hidden="true" />
          </Link>
        )}
      </div>
    </div>
  );
}

function SectionNotice({ envelope }: { envelope: EditorialSectionEnvelope<unknown> }) {
  if (!envelope.status_reason && envelope.section_status === "available") return null;
  const isStale = envelope.section_status === "stale";
  const isPlanned = envelope.section_status === "not_implemented";
  return (
    <div
      className={
        isStale
          ? "flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50/80 px-3 py-2 text-xs text-amber-900"
          : isPlanned
            ? "rounded-md border border-dashed border-stone-300 bg-stone-50/80 px-3.5 py-3 text-xs leading-relaxed text-stone-600"
            : "rounded-md border border-stone-200 bg-stone-50/70 px-3.5 py-3 text-xs leading-relaxed text-stone-600"
      }
    >
      {isStale && <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />}
      <div className="space-y-1">
        {envelope.status_reason && <p>{envelope.status_reason}</p>}
        {envelope.coverage_note && isPlanned && (
          <p className="text-[11px] text-stone-500">{envelope.coverage_note}</p>
        )}
      </div>
    </div>
  );
}

function HomepageSkeleton() {
  return (
    <div className="space-y-6">
      <div className="space-y-2 border-b border-stone-200 pb-5">
        <Skeleton className="h-3 w-40" />
        <Skeleton className="h-9 w-80" />
        <Skeleton className="h-4 w-full max-w-2xl" />
      </div>
      <div className="grid gap-6 lg:grid-cols-3">
        <Skeleton className="h-72 lg:col-span-2" />
        <Skeleton className="h-72" />
      </div>
      <div className="grid gap-6 md:grid-cols-2">
        <Skeleton className="h-56" />
        <Skeleton className="h-56" />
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

  const lead = data.lead_daily_brief;
  const leadReport = lead.data;
  const latestResearch = data.latest_research;
  const movers = data.market_movers;
  const volSection = data.volume_anomalies;
  const liqSection = data.liquidity_watch;
  const emerging = data.emerging_tokens;
  const news = data.ecosystem_news;
  const sentiment = data.market_sentiment;
  const onchain = data.onchain_activity;
  const snapshot = data.compact_market_snapshot;

  return (
    <div className="space-y-8">
      {/* Newspaper Masthead */}
      <header className="border-b-2 border-stone-900 pb-5">
        <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.16em] text-stone-500">
              <Newspaper className="h-3.5 w-3.5 text-stone-700" aria-hidden="true" />
              <span>Solana Research Publication</span>
              <span aria-hidden="true">·</span>
              <span className="font-mono font-normal normal-case tracking-normal text-stone-600">
                Edition assembled {formatUtcTimestamp(data.as_of)}
              </span>
            </div>
            <h1 className="font-serif text-3xl font-medium tracking-tight text-stone-950 sm:text-4xl">
              The Solana Intelligence Edition
            </h1>
            <p className="max-w-3xl text-xs leading-relaxed text-stone-600 sm:text-sm">
              Evidence-backed Solana market research synthesised from deterministic intelligence
              signals and validated PostgreSQL observations.
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <Link
              href="/reports"
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-stone-300 bg-white px-3 text-xs font-medium text-stone-800 hover:bg-stone-50"
            >
              Archive
              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
            </Link>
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
                className={`mr-1.5 h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`}
                aria-hidden="true"
              />
              Refresh
            </Button>
          </div>
        </div>
        {data.coverage_note && (
          <p className="mt-3 text-[11px] leading-relaxed text-stone-500">{data.coverage_note}</p>
        )}
      </header>

      {/* 1. Lead Solana Daily Brief + 2. Latest Intelligence & Research */}
      <section className="grid gap-6 lg:grid-cols-12">
        {/* Lead Daily Brief (8 cols) */}
        <div className="lg:col-span-8">
          <Card className="h-full border-stone-300/90 bg-white shadow-xs">
            <CardHeader className="space-y-3 border-b border-stone-200/80 pb-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant="default" className="text-[10px] uppercase tracking-wider">
                    Lead Daily Brief
                  </Badge>
                  {lead.section_status !== "available" && (
                    <Badge
                      variant={getSectionStatusBadge(lead.section_status).variant}
                      className="text-[10px]"
                    >
                      {getSectionStatusBadge(lead.section_status).label}
                    </Badge>
                  )}
                  {leadReport?.confidence && (
                    <Badge
                      variant={getConfidenceMeta(leadReport.confidence).variant}
                      className="text-[10px]"
                    >
                      {getConfidenceMeta(leadReport.confidence).label}
                    </Badge>
                  )}
                </div>
                {leadReport?.published_at && (
                  <span className="inline-flex items-center gap-1 font-mono text-[11px] text-stone-500">
                    <Clock className="h-3 w-3" aria-hidden="true" />
                    {formatUtcTimestamp(leadReport.published_at)}
                  </span>
                )}
              </div>

              {leadReport ? (
                <>
                  <Link href={getReportHref(leadReport)} className="group block">
                    <CardTitle className="font-serif text-2xl font-medium leading-snug tracking-tight text-stone-950 group-hover:underline sm:text-3xl">
                      {leadReport.title}
                    </CardTitle>
                  </Link>
                  {leadReport.coverage_start_at && leadReport.coverage_end_at && (
                    <CardDescription className="font-mono text-[11px]">
                      Reporting window: {formatUtcTimestamp(leadReport.coverage_start_at)} →{" "}
                      {formatUtcTimestamp(leadReport.coverage_end_at)}
                    </CardDescription>
                  )}
                </>
              ) : (
                <CardTitle className="font-serif text-2xl font-medium text-stone-900">
                  Solana Daily Brief
                </CardTitle>
              )}
            </CardHeader>

            <CardContent className="space-y-5 pt-5">
              {lead.section_status === "stale" && <SectionNotice envelope={lead} />}

              {leadReport ? (
                <>
                  <p className="text-sm leading-7 text-stone-800 sm:text-[15px]">
                    {leadReport.executive_summary ||
                      "Validated daily synthesis available in the full report reader."}
                  </p>

                  {leadReport.related_reports.length > 0 && (
                    <div className="space-y-2 border-t border-stone-100 pt-4">
                      <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-stone-500">
                        Synthesised Supporting Reports
                      </p>
                      <div className="flex flex-wrap gap-2">
                        {leadReport.related_reports.map((rel, idx) =>
                          rel.slug ? (
                            <Link
                              key={`${rel.slug}-${idx}`}
                              href={`/reports/${encodeURIComponent(rel.slug)}`}
                              className="inline-flex items-center gap-1.5 rounded-md border border-stone-200 bg-stone-50 px-2.5 py-1 text-xs font-medium text-stone-800 transition-colors hover:border-stone-400 hover:bg-stone-100"
                            >
                              <span className="text-[10px] uppercase tracking-wide text-stone-500">
                                {getReportTypeMeta(rel.report_type ?? undefined).label}
                              </span>
                              <span className="max-w-[220px] truncate">{rel.title ?? rel.slug}</span>
                            </Link>
                          ) : null
                        )}
                      </div>
                    </div>
                  )}

                  {leadReport.limitations.length > 0 && (
                    <div className="rounded-md border border-stone-200/80 bg-stone-50/70 px-3.5 py-2.5 text-[11px] leading-relaxed text-stone-600">
                      <span className="font-semibold text-stone-700">Scope & Limitations: </span>
                      {leadReport.limitations[0]}
                    </div>
                  )}

                  <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                    <Link
                      href={getReportHref(leadReport)}
                      className="inline-flex items-center gap-1.5 rounded-md bg-stone-900 px-4 py-2 text-xs font-medium text-stone-50 transition-colors hover:bg-stone-800"
                    >
                      Read Full Daily Brief
                      <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                    </Link>
                    {leadReport.slug && (
                      <span className="font-mono text-[10px] text-stone-500">
                        /reports/{leadReport.slug}
                      </span>
                    )}
                  </div>
                </>
              ) : (
                <SectionNotice envelope={lead} />
              )}
            </CardContent>
          </Card>
        </div>

        {/* 2. Latest Intelligence & Research Feed (4 cols) */}
        <div className="lg:col-span-4">
          <Card className="h-full bg-white">
            <CardHeader className="border-b border-stone-200/80 pb-3">
              <div className="flex items-center justify-between gap-2">
                <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-stone-500">
                  Continuous Wire
                </p>
                <Link
                  href="/reports"
                  className="text-[11px] font-medium text-stone-700 underline-offset-4 hover:underline"
                >
                  All Reports
                </Link>
              </div>
              <CardTitle className="font-serif text-lg font-medium text-stone-900">
                Latest Research
              </CardTitle>
            </CardHeader>
            <CardContent className="pt-4">
              {latestResearch.section_status === "stale" && (
                <div className="mb-3">
                  <SectionNotice envelope={latestResearch} />
                </div>
              )}
              {latestResearch.data && latestResearch.data.length > 0 ? (
                <ul className="divide-y divide-stone-100">
                  {latestResearch.data.map((item) => {
                    const typeMeta = getReportTypeMeta(item.report_type);
                    return (
                      <li key={item.id} className="py-3 first:pt-0 last:pb-0">
                        <Link href={getReportHref(item)} className="group block space-y-1">
                          <div className="flex flex-wrap items-center justify-between gap-1.5">
                            <Badge variant={typeMeta.variant} className="text-[10px]">
                              {typeMeta.label}
                            </Badge>
                            <span className="font-mono text-[10px] text-stone-500">
                              {formatUtcTimestamp(item.published_at ?? item.generated_at)}
                            </span>
                          </div>
                          <p className="font-serif text-sm font-medium leading-snug text-stone-900 group-hover:underline">
                            {item.title}
                          </p>
                          {item.executive_summary && (
                            <p className="line-clamp-2 text-xs leading-relaxed text-stone-600">
                              {item.executive_summary}
                            </p>
                          )}
                        </Link>
                      </li>
                    );
                  })}
                </ul>
              ) : (
                <SectionNotice envelope={latestResearch} />
              )}
            </CardContent>
          </Card>
        </div>
      </section>

      {/* 3. Market Movers & 4. Unusual Volume Activity */}
      <section className="grid gap-6 md:grid-cols-2">
        {/* 3. Market Movers */}
        <Card className="bg-white">
          <CardHeader className="pb-3">
            <SectionStatusHeader
              eyebrow="Aggregated Token Performance"
              title="Market Movers"
              envelope={movers}
              actionHref={
                movers.data?.latest_report_slug
                  ? `/reports/${encodeURIComponent(movers.data.latest_report_slug)}`
                  : "/markets"
              }
              actionLabel={movers.data?.latest_report_slug ? "Read Brief" : "Markets"}
            />
          </CardHeader>
          <CardContent className="space-y-3 pt-1">
            {movers.section_status !== "available" && <SectionNotice envelope={movers} />}
            {movers.data && movers.data.items.length > 0 && (
              <ul className="divide-y divide-stone-100">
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
                        <p className="truncate text-xs font-semibold text-stone-900">
                          {m.symbol ?? "UNKNOWN"}{" "}
                          <span className="font-normal text-stone-500">{m.name ?? ""}</span>
                        </p>
                        <p className="font-mono text-[10px] text-stone-500">
                          Vol 24h: {formatUsdCompact(m.aggregated_volume_24h_usd)}
                        </p>
                      </Link>
                      <div className="shrink-0 text-right tabular-nums">
                        <p className="font-mono text-xs font-medium text-stone-900">
                          {formatUsdPrice(m.aggregated_price_usd)}
                        </p>
                        <Badge
                          variant={
                            pct.direction === "up"
                              ? "positive"
                              : pct.direction === "down"
                                ? "negative"
                                : "muted"
                          }
                          className="font-mono text-[10px]"
                        >
                          {pct.text}
                        </Badge>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </CardContent>
        </Card>

        {/* 4. Unusual Volume Activity */}
        <Card className="bg-white">
          <CardHeader className="pb-3">
            <SectionStatusHeader
              eyebrow="DEX Trading Activity"
              title="Unusual Volume Activity"
              envelope={volSection}
              actionHref={
                volSection.data?.latest_report_slug
                  ? `/reports/${encodeURIComponent(volSection.data.latest_report_slug)}`
                  : "/intelligence"
              }
              actionLabel={volSection.data?.latest_report_slug ? "Read Brief" : "Signals"}
            />
          </CardHeader>
          <CardContent className="space-y-3 pt-1">
            {volSection.section_status !== "available" && <SectionNotice envelope={volSection} />}
            {volSection.data && volSection.data.events.length > 0 && (
              <ul className="divide-y divide-stone-100">
                {volSection.data.events.map((ev) => (
                  <li key={ev.id} className="py-2.5 first:pt-0 last:pb-0">
                    <Link
                      href={`/intelligence/${encodeURIComponent(ev.id)}`}
                      className="group block space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <Badge
                          variant={
                            ev.severity === "critical"
                              ? "negative"
                              : ev.severity === "warning"
                                ? "warning"
                                : "secondary"
                          }
                          className="text-[10px]"
                        >
                          {ev.event_type.replace(/_/g, " ")}
                        </Badge>
                        <span className="font-mono text-[10px] text-stone-500">
                          {formatUtcTimestamp(ev.detected_at)}
                        </span>
                      </div>
                      <p className="text-xs font-medium text-stone-900 group-hover:underline">
                        {ev.title}
                      </p>
                      {ev.summary && (
                        <p className="line-clamp-2 text-[11px] text-stone-600">{ev.summary}</p>
                      )}
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </section>

      {/* 5. Liquidity Watch & 6. Emerging Tokens */}
      <section className="grid gap-6 md:grid-cols-2">
        {/* 5. Liquidity Watch */}
        <Card className="bg-white">
          <CardHeader className="pb-3">
            <SectionStatusHeader
              eyebrow="Pool Depth & Shifts"
              title="Liquidity Watch"
              envelope={liqSection}
              actionHref={
                liqSection.data?.latest_report_slug
                  ? `/reports/${encodeURIComponent(liqSection.data.latest_report_slug)}`
                  : "/intelligence"
              }
              actionLabel={liqSection.data?.latest_report_slug ? "Read Brief" : "Signals"}
            />
          </CardHeader>
          <CardContent className="space-y-3 pt-1">
            {liqSection.section_status !== "available" && <SectionNotice envelope={liqSection} />}
            {liqSection.data && liqSection.data.events.length > 0 && (
              <ul className="divide-y divide-stone-100">
                {liqSection.data.events.map((ev) => (
                  <li key={ev.id} className="py-2.5 first:pt-0 last:pb-0">
                    <Link
                      href={`/intelligence/${encodeURIComponent(ev.id)}`}
                      className="group block space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <Badge
                          variant={
                            ev.severity === "critical"
                              ? "negative"
                              : ev.severity === "warning"
                                ? "warning"
                                : "secondary"
                          }
                          className="text-[10px]"
                        >
                          {ev.event_type.replace(/_/g, " ")}
                        </Badge>
                        <span className="font-mono text-[10px] text-stone-500">
                          {formatUtcTimestamp(ev.detected_at)}
                        </span>
                      </div>
                      <p className="text-xs font-medium text-stone-900 group-hover:underline">
                        {ev.title}
                      </p>
                      {ev.summary && (
                        <p className="line-clamp-2 text-[11px] text-stone-600">{ev.summary}</p>
                      )}
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>

        {/* 6. Emerging Tokens */}
        <Card className="bg-white">
          <CardHeader className="pb-3">
            <SectionStatusHeader
              eyebrow="Newly Discovered Eligible Pools"
              title="Emerging Tokens"
              envelope={emerging}
              actionHref={
                emerging.data?.latest_report_slug
                  ? `/reports/${encodeURIComponent(emerging.data.latest_report_slug)}`
                  : "/markets"
              }
              actionLabel={emerging.data?.latest_report_slug ? "Read Brief" : "Pools"}
            />
          </CardHeader>
          <CardContent className="space-y-3 pt-1">
            {emerging.section_status !== "available" && <SectionNotice envelope={emerging} />}
            {emerging.data && emerging.data.pools.length > 0 && (
              <ul className="divide-y divide-stone-100">
                {emerging.data.pools.map((p) => (
                  <li
                    key={p.pool_id}
                    className="flex items-center justify-between gap-3 py-2.5 first:pt-0 last:pb-0"
                  >
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="truncate text-xs font-semibold text-stone-900">
                          {p.name ?? p.pool_address}
                        </span>
                        <Badge variant="outline" className="text-[10px]">
                          {p.monitoring_status}
                        </Badge>
                      </div>
                      <p className="font-mono text-[10px] text-stone-500">
                        {p.dex_name ?? "DEX"} · {p.discovery_source}
                      </p>
                    </div>
                    <div className="shrink-0 text-right font-mono text-[11px] tabular-nums">
                      <p className="text-stone-900">Liq: {formatUsdCompact(p.pool_liquidity_usd)}</p>
                      <p className="text-stone-500">Vol: {formatUsdCompact(p.pool_volume_24h_usd)}</p>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </section>

      {/* 7. Ecosystem News + 8. Market Sentiment + 9. On-chain Activity */}
      <section className="grid gap-6 lg:grid-cols-12">
        {/* 7. External Ecosystem News (7 cols) */}
        <Card className="bg-white lg:col-span-7">
          <CardHeader className="pb-3">
            <SectionStatusHeader
              eyebrow="Third-Party Publisher Wire"
              title="Ecosystem News"
              envelope={news}
              actionHref="/intelligence"
              actionLabel="All News"
            />
          </CardHeader>
          <CardContent className="space-y-3 pt-1">
            {news.section_status !== "available" && <SectionNotice envelope={news} />}
            {news.data && news.data.length > 0 && (
              <ul className="divide-y divide-stone-100">
                {news.data.map((item) => {
                  const safeLink = isSafeHttpUrl(item.url);
                  return (
                    <li key={item.id} className="py-2.5 first:pt-0 last:pb-0">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5">
                          <Badge variant="muted" className="text-[10px]">
                            External News
                          </Badge>
                          <span className="text-[11px] font-medium text-stone-600">
                            {item.source_name ?? item.source}
                          </span>
                        </div>
                        <span className="font-mono text-[10px] text-stone-500">
                          {formatUtcTimestamp(item.published_at ?? item.ingested_at)}
                        </span>
                      </div>
                      {safeLink ? (
                        <a
                          href={item.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="mt-1 inline-flex items-start gap-1 text-xs font-medium text-stone-900 hover:underline"
                        >
                          <span>{item.title}</span>
                          <ExternalLink
                            className="mt-0.5 h-3 w-3 shrink-0 text-stone-400"
                            aria-hidden="true"
                          />
                        </a>
                      ) : (
                        <p className="mt-1 text-xs font-medium text-stone-900">{item.title}</p>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
            {news.coverage_note && (
              <p className="pt-1 text-[11px] text-stone-500">{news.coverage_note}</p>
            )}
          </CardContent>
        </Card>

        {/* 8. Market Sentiment & 9. On-chain Activity (5 cols, honest V2.5 readiness cards) */}
        <div className="space-y-6 lg:col-span-5">
          <Card className="bg-white">
            <CardHeader className="pb-3">
              <SectionStatusHeader
                eyebrow="Composite Market Assessment"
                title="Market Sentiment"
                envelope={sentiment}
              />
            </CardHeader>
            <CardContent className="pt-1">
              <SectionNotice envelope={sentiment} />
            </CardContent>
          </Card>

          <Card className="bg-white">
            <CardHeader className="pb-3">
              <SectionStatusHeader
                eyebrow="Network & DEX Telemetry"
                title="On-chain Activity"
                envelope={onchain}
              />
            </CardHeader>
            <CardContent className="pt-1">
              <SectionNotice envelope={onchain} />
            </CardContent>
          </Card>
        </div>
      </section>

      {/* 10. Compact Market Snapshot */}
      <section>
        <Card className="border-stone-200/90 bg-[#F3F2EE]/70">
          <CardHeader className="pb-3">
            <SectionStatusHeader
              eyebrow="Supporting Context"
              title="Compact Market Snapshot"
              envelope={snapshot}
              actionHref="/markets"
              actionLabel="Full Markets"
            />
          </CardHeader>
          <CardContent className="space-y-3 pt-1">
            {snapshot.section_status !== "available" && <SectionNotice envelope={snapshot} />}
            {snapshot.data && (
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                <div className="rounded-md border border-stone-200/80 bg-white px-3.5 py-3">
                  <p className="text-[10px] font-semibold uppercase tracking-wider text-stone-500">
                    SOL Price (Aggregated)
                  </p>
                  <div className="mt-1 flex items-baseline gap-2 tabular-nums">
                    <span className="font-mono text-base font-semibold text-stone-950">
                      {snapshot.data.sol_price_usd ? (
                        formatUsdPrice(snapshot.data.sol_price_usd)
                      ) : (
                        <UnavailableValue />
                      )}
                    </span>
                    {snapshot.data.sol_price_change_24h_pct && (
                      <span className="font-mono text-xs text-stone-600">
                        {formatPercentChange(snapshot.data.sol_price_change_24h_pct).text}
                      </span>
                    )}
                  </div>
                </div>

                <div className="rounded-md border border-stone-200/80 bg-white px-3.5 py-3">
                  <p className="text-[10px] font-semibold uppercase tracking-wider text-stone-500">
                    SOL 24h Volume
                  </p>
                  <p className="mt-1 font-mono text-base font-semibold text-stone-950 tabular-nums">
                    {formatUsdCompact(snapshot.data.sol_volume_24h_usd)}
                  </p>
                </div>

                <div className="rounded-md border border-stone-200/80 bg-white px-3.5 py-3">
                  <p className="text-[10px] font-semibold uppercase tracking-wider text-stone-500">
                    Tracked Market Breadth
                  </p>
                  <p className="mt-1 font-mono text-sm font-medium text-stone-900 tabular-nums">
                    {formatInteger(snapshot.data.breadth_advancing)} up ·{" "}
                    {formatInteger(snapshot.data.breadth_declining)} down
                  </p>
                  <p className="text-[10px] text-stone-500">
                    Across {formatInteger(snapshot.data.tracked_assets_count)} active tracked assets
                  </p>
                </div>

                <div className="rounded-md border border-stone-200/80 bg-white px-3.5 py-3">
                  <p className="text-[10px] font-semibold uppercase tracking-wider text-stone-500">
                    Monitored Pool Coverage
                  </p>
                  <p className="mt-1 font-mono text-sm font-medium text-stone-900 tabular-nums">
                    {formatInteger(snapshot.data.monitored_pools_count)} monitored ·{" "}
                    {formatInteger(snapshot.data.probation_pools_count)} probation
                  </p>
                  <p className="inline-flex items-center gap-1 text-[10px] text-stone-500">
                    <Sparkles className="h-2.5 w-2.5" aria-hidden="true" />
                    {snapshot.data.is_exhaustive_coverage
                      ? "Complete coverage"
                      : `Bounded eligible subset (${formatInteger(snapshot.data.discovered_pools_count)} discovered)`}
                  </p>
                </div>
              </div>
            )}
          </CardContent>
        </Card>
      </section>
    </div>
  );
}
