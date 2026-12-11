"use client";

import * as React from "react";
import Link from "next/link";
import {
  ArrowRight,
  ExternalLink,
  Filter,
  Newspaper,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
} from "lucide-react";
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
  ApiError,
  fetchAssets,
  fetchIntelligenceEvents,
  fetchNews,
  fetchPools,
} from "@/lib/api";
import { formatUtcTimestamp, isSafeHttpUrl } from "@/lib/format";
import type {
  AssetSummary,
  IntelligenceEvent,
  IntelligenceSeverity,
  NewsItem,
  PaginatedResponse,
  PoolSummary,
} from "@/types/api";

/**
 * Exact event_type identifiers implemented by SMIP's deterministic detectors
 * (`backend/intelligence/detectors/`). No synthetic categories are added.
 */
const DETECTOR_EVENT_TYPES: ReadonlyArray<{ value: string; label: string }> = [
  { value: "aggregated_price_move_1h", label: "Aggregated Price Move (1h)" },
  { value: "aggregated_price_move_24h", label: "Aggregated Price Move (24h)" },
  { value: "aggregated_price_move_7d", label: "Aggregated Price Move (7d)" },
  { value: "aggregated_volatility_spike", label: "Aggregated Volatility Spike" },
  { value: "price_dislocation", label: "Pool vs. Market Dislocation" },
  { value: "pool_volume_spike", label: "Pool Volume Spike" },
  { value: "liquidity_shift", label: "Liquidity Shift" },
  { value: "orderflow_imbalance", label: "Orderflow Imbalance" },
  { value: "anomalous_trade", label: "Anomalous Trade" },
  { value: "unclassified_holder_concentration", label: "Unclassified Holder Concentration" },
  { value: "wallet_owner_concentration", label: "Wallet Owner Concentration" },
];

const EVENTS_PAGE_SIZE = 20;
const NEWS_PAGE_SIZE = 10;

function SeverityBadge({ severity }: { severity: string }) {
  if (severity === "critical") return <Badge variant="negative">Critical</Badge>;
  if (severity === "warning") return <Badge variant="warning">Warning</Badge>;
  return <Badge variant="secondary">Info</Badge>;
}

function NewsThumbnail({ src, alt }: { src: string; alt: string }) {
  const [failed, setFailed] = React.useState(false);
  if (failed) return null;
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={src}
      alt={alt}
      loading="lazy"
      referrerPolicy="no-referrer"
      onError={() => setFailed(true)}
      className="h-16 w-24 shrink-0 rounded border border-stone-200 object-cover bg-stone-100"
    />
  );
}

export function IntelligenceFeed() {
  // Lookup maps from tracked assets & pools (used for filters and resolving event UUIDs to links)
  const [assets, setAssets] = React.useState<AssetSummary[]>([]);
  const [pools, setPools] = React.useState<PoolSummary[]>([]);

  // Event filters (all backed by actual GET /api/v1/intelligence/events query params)
  const [severity, setSeverity] = React.useState<"" | IntelligenceSeverity>("");
  const [eventType, setEventType] = React.useState("");
  const [mintFilter, setMintFilter] = React.useState("");
  const [poolFilter, setPoolFilter] = React.useState("");
  const [eventsOffset, setEventsOffset] = React.useState(0);

  const [eventsPage, setEventsPage] = React.useState<PaginatedResponse<IntelligenceEvent> | null>(
    null
  );
  const [eventsLoading, setEventsLoading] = React.useState(true);
  const [eventsError, setEventsError] = React.useState<string | null>(null);

  // News state (distinct section backed by GET /api/v1/news)
  const [newsMintFilter, setNewsMintFilter] = React.useState("");
  const [newsOffset, setNewsOffset] = React.useState(0);
  const [newsPage, setNewsPage] = React.useState<PaginatedResponse<NewsItem> | null>(null);
  const [newsLoading, setNewsLoading] = React.useState(true);
  const [newsError, setNewsError] = React.useState<string | null>(null);

  const [refreshTick, setRefreshTick] = React.useState(0);

  // Load assets & pools once for filter controls and UUID resolution
  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function loadCatalog() {
      try {
        const [assetsRes, poolsRes] = await Promise.all([
          fetchAssets({ limit: 100, offset: 0, signal: controller.signal }),
          fetchPools({ limit: 100, offset: 0, signal: controller.signal }),
        ]);
        if (!active) return;
        setAssets(assetsRes.items);
        setPools(poolsRes.items);
      } catch {
        // Non-fatal: filters degrade gracefully if catalog lookup fails.
      }
    }

    void loadCatalog();
    return () => {
      active = false;
      controller.abort();
    };
  }, [refreshTick]);

  // Load deterministic intelligence events
  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function loadEvents() {
      setEventsLoading(true);
      try {
        const res = await fetchIntelligenceEvents({
          severity: severity || undefined,
          eventType: eventType || undefined,
          mint: mintFilter || undefined,
          poolAddress: poolFilter || undefined,
          limit: EVENTS_PAGE_SIZE,
          offset: eventsOffset,
          signal: controller.signal,
        });
        if (!active) return;
        setEventsPage(res);
        setEventsError(null);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setEventsError(
          err instanceof ApiError
            ? err.message
            : "An unexpected error occurred while loading intelligence events."
        );
      } finally {
        if (active) setEventsLoading(false);
      }
    }

    void loadEvents();
    return () => {
      active = false;
      controller.abort();
    };
  }, [severity, eventType, mintFilter, poolFilter, eventsOffset, refreshTick]);

  // Load external news items (strictly separated from deterministic events)
  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function loadNews() {
      setNewsLoading(true);
      try {
        const res = await fetchNews({
          mint: newsMintFilter || undefined,
          limit: NEWS_PAGE_SIZE,
          offset: newsOffset,
          signal: controller.signal,
        });
        if (!active) return;
        setNewsPage(res);
        setNewsError(null);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setNewsError(
          err instanceof ApiError
            ? err.message
            : "An unexpected error occurred while loading news items."
        );
      } finally {
        if (active) setNewsLoading(false);
      }
    }

    void loadNews();
    return () => {
      active = false;
      controller.abort();
    };
  }, [newsMintFilter, newsOffset, refreshTick]);

  const assetById = React.useMemo(() => {
    const map = new Map<string, AssetSummary>();
    for (const a of assets) map.set(a.id, a);
    return map;
  }, [assets]);

  const assetByCoingeckoId = React.useMemo(() => {
    const map = new Map<string, AssetSummary>();
    for (const a of assets) {
      if (a.coingecko_id) map.set(a.coingecko_id, a);
    }
    return map;
  }, [assets]);

  const poolById = React.useMemo(() => {
    const map = new Map<string, PoolSummary>();
    for (const p of pools) map.set(p.id, p);
    return map;
  }, [pools]);

  const hasActiveEventFilters = Boolean(severity || eventType || mintFilter || poolFilter);

  const resetEventFilters = () => {
    setSeverity("");
    setEventType("");
    setMintFilter("");
    setPoolFilter("");
    setEventsOffset(0);
  };

  return (
    <div className="space-y-8">
      {/* Page Header */}
      <div className="flex flex-col justify-between gap-4 border-b border-stone-200/90 pb-5 sm:flex-row sm:items-end">
        <div className="space-y-1.5">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-stone-500">
            Surveillance &amp; Context
          </p>
          <h1 className="font-serif text-2xl font-medium tracking-tight text-stone-900 sm:text-3xl">
            Intelligence Feed
          </h1>
          <p className="max-w-2xl text-xs leading-relaxed text-stone-600 sm:text-sm">
            Deterministic anomaly events generated from persisted Solana market history, paired with
            a separate external news stream for contextual reading.
          </p>
        </div>

        <Button
          variant="outline"
          size="sm"
          onClick={() => setRefreshTick((t) => t + 1)}
          disabled={eventsLoading && newsLoading}
        >
          <RefreshCw
            className={`h-3.5 w-3.5 ${eventsLoading || newsLoading ? "animate-spin" : ""}`}
            aria-hidden="true"
          />
          Refresh
        </Button>
      </div>

      {/* SECTION 1: Deterministic Intelligence Events */}
      <section aria-label="Deterministic intelligence events" className="space-y-4">
        <Card>
          <CardHeader className="space-y-3 border-b border-stone-100">
            <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
              <div>
                <CardTitle>Deterministic Intelligence Events</CardTitle>
                <CardDescription>
                  Threshold-backed signals produced by SMIP&apos;s Python intelligence engine.
                </CardDescription>
              </div>
              <Badge variant="outline" className="w-fit font-mono text-[10px]">
                DETERMINISTIC SIGNALS
              </Badge>
            </div>

            {/* Filter Controls */}
            <div className="flex flex-wrap items-center gap-2 pt-1">
              <span className="inline-flex items-center gap-1 text-[11px] font-medium text-stone-500">
                <Filter className="h-3 w-3" aria-hidden="true" />
                Filters:
              </span>

              <select
                aria-label="Filter by severity"
                value={severity}
                onChange={(e) => {
                  setSeverity(e.target.value as "" | IntelligenceSeverity);
                  setEventsOffset(0);
                }}
                className="h-8 rounded-md border border-stone-300 bg-white px-2.5 text-xs text-stone-800"
              >
                <option value="">All severities</option>
                <option value="critical">Critical</option>
                <option value="warning">Warning</option>
                <option value="info">Info</option>
              </select>

              <select
                aria-label="Filter by event type"
                value={eventType}
                onChange={(e) => {
                  setEventType(e.target.value);
                  setEventsOffset(0);
                }}
                className="h-8 rounded-md border border-stone-300 bg-white px-2.5 text-xs text-stone-800"
              >
                <option value="">All event types</option>
                {DETECTOR_EVENT_TYPES.map((t) => (
                  <option key={t.value} value={t.value}>
                    {t.label}
                  </option>
                ))}
              </select>

              <select
                aria-label="Filter by tracked asset"
                value={mintFilter}
                onChange={(e) => {
                  setMintFilter(e.target.value);
                  setEventsOffset(0);
                }}
                className="h-8 rounded-md border border-stone-300 bg-white px-2.5 text-xs text-stone-800"
              >
                <option value="">All tracked assets</option>
                {assets.map((a) => (
                  <option key={a.id} value={a.mint_address}>
                    {a.symbol ?? a.name ?? a.mint_address}
                  </option>
                ))}
              </select>

              <select
                aria-label="Filter by tracked pool"
                value={poolFilter}
                onChange={(e) => {
                  setPoolFilter(e.target.value);
                  setEventsOffset(0);
                }}
                className="h-8 rounded-md border border-stone-300 bg-white px-2.5 text-xs text-stone-800"
              >
                <option value="">All tracked pools</option>
                {pools.map((p) => (
                  <option key={p.id} value={p.pool_address}>
                    {p.name ?? p.pool_address}
                  </option>
                ))}
              </select>

              {hasActiveEventFilters && (
                <Button variant="ghost" size="sm" onClick={resetEventFilters}>
                  <RotateCcw className="h-3 w-3" aria-hidden="true" />
                  Reset
                </Button>
              )}
            </div>
          </CardHeader>

          <CardContent className="pt-4">
            {eventsError && !eventsLoading ? (
              <ErrorState
                title="Unable to load intelligence events"
                message={eventsError}
                onRetry={() => setRefreshTick((t) => t + 1)}
              />
            ) : eventsLoading ? (
              <div className="space-y-3">
                <Skeleton className="h-16 w-full" />
                <Skeleton className="h-16 w-full" />
              </div>
            ) : !eventsPage || eventsPage.items.length === 0 ? (
              <EmptyState
                icon={<ShieldAlert className="h-4 w-4" aria-hidden="true" />}
                title={
                  hasActiveEventFilters
                    ? "No events match the active filters"
                    : "No intelligence events recorded"
                }
                description={
                  hasActiveEventFilters
                    ? "Try clearing one or more filters to view all recorded deterministic events."
                    : "An empty feed is expected when persisted snapshots have not crossed anomaly thresholds or historical lookback minimums."
                }
              />
            ) : (
              <div className="divide-y divide-stone-100">
                {eventsPage.items.map((ev) => {
                  const asset = ev.asset_id ? assetById.get(ev.asset_id) : undefined;
                  const pool = ev.pool_id ? poolById.get(ev.pool_id) : undefined;
                  const metricEntries = Object.entries(ev.metrics_json ?? {}).slice(0, 4);

                  return (
                    <article
                      key={ev.id}
                      className="flex flex-col gap-3 py-4 first:pt-0 last:pb-0 sm:flex-row sm:items-start sm:justify-between"
                    >
                      <div className="min-w-0 flex-1 space-y-1.5">
                        <div className="flex flex-wrap items-center gap-2">
                          <SeverityBadge severity={ev.severity} />
                          <span className="font-mono text-[11px] text-stone-600">
                            {ev.event_type}
                          </span>
                          <span className="text-[11px] text-stone-400">· {ev.source}</span>
                          {asset && (
                            <Link
                              href={`/markets/${asset.mint_address}`}
                              className="rounded border border-stone-200 bg-stone-50 px-1.5 py-0.5 text-[11px] font-medium text-stone-700 hover:border-stone-400"
                            >
                              Asset: {asset.symbol ?? asset.name}
                            </Link>
                          )}
                          {pool && (
                            <Link
                              href={`/markets/pools/${pool.pool_address}`}
                              className="rounded border border-stone-200 bg-stone-50 px-1.5 py-0.5 text-[11px] font-medium text-stone-700 hover:border-stone-400"
                            >
                              Pool: {pool.name ?? "Pool"}
                            </Link>
                          )}
                        </div>

                        <Link
                          href={`/intelligence/${ev.id}`}
                          className="block text-sm font-semibold text-stone-900 underline-offset-4 hover:underline"
                        >
                          {ev.title}
                        </Link>

                        {ev.summary && (
                          <p className="text-xs leading-relaxed text-stone-600">{ev.summary}</p>
                        )}

                        {metricEntries.length > 0 && (
                          <div className="flex flex-wrap gap-1.5 pt-1">
                            {metricEntries.map(([k, v]) => (
                              <span
                                key={k}
                                className="rounded bg-stone-100 px-2 py-0.5 font-mono text-[11px] text-stone-700"
                              >
                                {k}: {typeof v === "object" && v !== null ? JSON.stringify(v) : String(v)}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>

                      <div className="flex shrink-0 flex-row items-center justify-between gap-3 sm:flex-col sm:items-end">
                        <span className="font-mono text-[11px] text-stone-500">
                          {formatUtcTimestamp(ev.detected_at)}
                        </span>
                        <Link
                          href={`/intelligence/${ev.id}`}
                          className="inline-flex items-center gap-1 text-xs font-medium text-stone-800 hover:text-stone-950"
                        >
                          Inspect
                          <ArrowRight className="h-3 w-3" aria-hidden="true" />
                        </Link>
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </CardContent>

          {eventsPage && (
            <PaginationBar
              pagination={eventsPage.pagination}
              onPageChange={(nextOffset) => setEventsOffset(nextOffset)}
              disabled={eventsLoading}
            />
          )}
        </Card>
      </section>

      {/* SECTION 2: External News (Strictly Separated from Deterministic Events) */}
      <section aria-label="External crypto news" className="space-y-4">
        <Card>
          <CardHeader className="flex flex-col gap-3 border-b border-stone-100 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <CardTitle>External Crypto News</CardTitle>
                <Badge variant="muted" className="font-mono text-[10px]">
                  UNVERIFIED MEDIA · SEPARATE FROM SIGNALS
                </Badge>
              </div>
              <CardDescription>
                Ingested articles from CoinGecko News for editorial context. News items are not
                scored for sentiment and are not verified market signals.
              </CardDescription>
            </div>

            <select
              aria-label="Filter news by related asset"
              value={newsMintFilter}
              onChange={(e) => {
                setNewsMintFilter(e.target.value);
                setNewsOffset(0);
              }}
              className="h-8 w-full rounded-md border border-stone-300 bg-white px-2.5 text-xs text-stone-800 sm:w-52"
            >
              <option value="">All ingested news</option>
              {assets
                .filter((a) => Boolean(a.coingecko_id))
                .map((a) => (
                  <option key={a.id} value={a.mint_address}>
                    Related to {a.symbol ?? a.name}
                  </option>
                ))}
            </select>
          </CardHeader>

          <CardContent className="pt-4">
            {newsError && !newsLoading ? (
              <ErrorState
                title="Unable to load news"
                message={newsError}
                onRetry={() => setRefreshTick((t) => t + 1)}
              />
            ) : newsLoading ? (
              <div className="space-y-3">
                <Skeleton className="h-20 w-full" />
                <Skeleton className="h-20 w-full" />
                <Skeleton className="h-20 w-full" />
              </div>
            ) : !newsPage || newsPage.items.length === 0 ? (
              <EmptyState
                icon={<Newspaper className="h-4 w-4" aria-hidden="true" />}
                title="No news items available"
                description={
                  newsMintFilter
                    ? "No ingested news articles are tagged with the selected asset."
                    : "Run news ingestion to populate external crypto news articles."
                }
              />
            ) : (
              <div className="divide-y divide-stone-100">
                {newsPage.items.map((item) => {
                  const safeLink = isSafeHttpUrl(item.url);
                  const safeImg = isSafeHttpUrl(item.image_url);
                  return (
                    <article
                      key={item.id}
                      className="flex flex-col gap-3 py-4 first:pt-0 last:pb-0 sm:flex-row sm:items-start sm:justify-between"
                    >
                      <div className="flex min-w-0 flex-1 items-start gap-3.5">
                        {safeImg && item.image_url && (
                          <NewsThumbnail src={item.image_url} alt={item.title} />
                        )}
                        <div className="min-w-0 flex-1 space-y-1.5">
                          <div className="flex flex-wrap items-center gap-2 text-[11px] text-stone-500">
                            <span className="font-medium text-stone-700">
                              {item.source_name ?? item.source}
                            </span>
                            {item.author && <span>· {item.author}</span>}
                            <span className="font-mono">
                              · {item.published_at ? formatUtcTimestamp(item.published_at) : "Publication time unavailable"}
                            </span>
                          </div>

                          {safeLink ? (
                            <a
                              href={item.url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-start gap-1.5 text-sm font-medium text-stone-900 underline-offset-4 hover:underline"
                            >
                              <span>{item.title}</span>
                              <ExternalLink
                                className="mt-1 h-3.5 w-3.5 shrink-0 text-stone-400"
                                aria-hidden="true"
                              />
                            </a>
                          ) : (
                            <p className="text-sm font-medium text-stone-900">{item.title}</p>
                          )}

                          {item.related_coin_ids.length > 0 && (
                            <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                              {item.related_coin_ids.map((cgId) => {
                                const matched = assetByCoingeckoId.get(cgId);
                                if (matched) {
                                  return (
                                    <Link
                                      key={cgId}
                                      href={`/markets/${matched.mint_address}`}
                                      className="rounded border border-stone-200 bg-stone-50 px-1.5 py-0.5 font-mono text-[10px] text-stone-700 hover:border-stone-400"
                                    >
                                      {matched.symbol ?? cgId}
                                    </Link>
                                  );
                                }
                                return (
                                  <Badge key={cgId} variant="muted" className="font-mono text-[10px]">
                                    {cgId}
                                  </Badge>
                                );
                              })}
                            </div>
                          )}
                        </div>
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </CardContent>

          {newsPage && (
            <PaginationBar
              pagination={newsPage.pagination}
              onPageChange={(nextOffset) => setNewsOffset(nextOffset)}
              disabled={newsLoading}
            />
          )}
        </Card>
      </section>
    </div>
  );
}
