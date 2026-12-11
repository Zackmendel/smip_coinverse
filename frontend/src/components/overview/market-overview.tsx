"use client";

import * as React from "react";
import {
  Activity,
  AlertCircle,
  Clock,
  Coins,
  Droplets,
  Info,
  Layers,
  RefreshCw,
  ShieldAlert,
  TrendingDown,
  TrendingUp,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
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
import {
  CopyableAddress,
  EmptyState,
  ErrorState,
  UnavailableValue,
} from "@/components/shared/state-views";
import { ApiError, fetchMarketOverview } from "@/lib/api";
import {
  STALE_THRESHOLD_MINUTES,
  evaluateFreshness,
  formatFeePercent,
  formatInteger,
  formatPercentChange,
  formatUsdCompact,
  formatUsdPrice,
  formatUtcTimestamp,
  sumAvailableDecimals,
} from "@/lib/format";
import type {
  AssetSummary,
  IntelligenceEvent,
  MarketOverviewResponse,
  PoolSummary,
} from "@/types/api";

const WSOL_MINT = "So11111111111111111111111111111111111111112";

function getLatestObservationIso(data: MarketOverviewResponse): string | null {
  const timestamps: number[] = [];
  for (const asset of data.assets) {
    const obs = asset.latest_market_snapshot?.observed_at;
    if (obs) {
      const ms = Date.parse(obs);
      if (Number.isFinite(ms)) timestamps.push(ms);
    }
  }
  for (const pool of data.pools) {
    const obs = pool.latest_snapshot?.observed_at;
    if (obs) {
      const ms = Date.parse(obs);
      if (Number.isFinite(ms)) timestamps.push(ms);
    }
  }
  if (timestamps.length === 0) return null;
  return new Date(Math.max(...timestamps)).toISOString();
}

function PercentCell({ value }: { value: string | null | undefined }) {
  const formatted = formatPercentChange(value);
  if (formatted.direction === "unavailable") {
    return <UnavailableValue reason="24h change unavailable from provider" />;
  }
  if (formatted.direction === "up") {
    return (
      <span className="inline-flex items-center gap-1 font-mono text-xs font-medium text-teal-800 tabular-nums">
        <TrendingUp className="h-3 w-3" aria-hidden="true" />
        {formatted.text}
      </span>
    );
  }
  if (formatted.direction === "down") {
    return (
      <span className="inline-flex items-center gap-1 font-mono text-xs font-medium text-red-800 tabular-nums">
        <TrendingDown className="h-3 w-3" aria-hidden="true" />
        {formatted.text}
      </span>
    );
  }
  return <span className="font-mono text-xs text-stone-600 tabular-nums">{formatted.text}</span>;
}

function SeverityBadge({ severity }: { severity: string }) {
  if (severity === "critical") {
    return <Badge variant="negative">Critical</Badge>;
  }
  if (severity === "warning") {
    return <Badge variant="warning">Warning</Badge>;
  }
  return <Badge variant="secondary">Info</Badge>;
}

function OverviewSkeleton() {
  return (
    <div className="space-y-6" aria-busy="true" aria-label="Loading market overview">
      <Skeleton className="h-14 w-full" />
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 4 }).map((_, i) => (
          <Card key={i}>
            <CardHeader className="pb-2">
              <Skeleton className="h-3.5 w-24" />
            </CardHeader>
            <CardContent className="space-y-2">
              <Skeleton className="h-7 w-28" />
              <Skeleton className="h-3 w-36" />
            </CardContent>
          </Card>
        ))}
      </div>
      <Card>
        <CardHeader>
          <Skeleton className="h-4 w-48" />
          <Skeleton className="h-3 w-72" />
        </CardHeader>
        <CardContent className="space-y-3">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <Skeleton className="h-4 w-52" />
          <Skeleton className="h-3 w-72" />
        </CardHeader>
        <CardContent className="space-y-3">
          <Skeleton className="h-10 w-full" />
        </CardContent>
      </Card>
    </div>
  );
}

function AssetRow({ asset }: { asset: AssetSummary }) {
  const snap = asset.latest_market_snapshot;
  const isWsol = asset.mint_address === WSOL_MINT;
  const freshness = evaluateFreshness(snap?.observed_at);

  return (
    <TableRow>
      <TableCell>
        <div className="flex flex-col gap-0.5">
          <div className="flex items-center gap-2">
            <span className="font-semibold text-stone-900">
              {asset.symbol ?? "Unknown"}
            </span>
            {asset.name && (
              <span className="text-xs text-stone-500">{asset.name}</span>
            )}
            {isWsol && (
              <Badge variant="outline" className="text-[10px]">
                WSOL Mint
              </Badge>
            )}
          </div>
          <div className="flex items-center gap-2">
            <CopyableAddress address={asset.mint_address} label="mint address" />
            {asset.coingecko_id && (
              <span className="text-[11px] text-stone-400">
                cg:{asset.coingecko_id}
              </span>
            )}
          </div>
        </div>
      </TableCell>
      <TableCell className="text-right font-mono text-xs font-medium text-stone-900 tabular-nums">
        {snap?.aggregated_price_usd ? (
          formatUsdPrice(snap.aggregated_price_usd)
        ) : (
          <UnavailableValue />
        )}
      </TableCell>
      <TableCell className="text-right">
        <PercentCell value={snap?.price_change_24h_pct} />
      </TableCell>
      <TableCell className="text-right font-mono text-xs text-stone-700 tabular-nums">
        {snap?.aggregated_volume_24h_usd ? (
          formatUsdCompact(snap.aggregated_volume_24h_usd)
        ) : (
          <UnavailableValue />
        )}
      </TableCell>
      <TableCell className="text-right font-mono text-xs text-stone-700 tabular-nums">
        {snap?.aggregated_market_cap_usd ? (
          formatUsdCompact(snap.aggregated_market_cap_usd)
        ) : (
          <UnavailableValue />
        )}
      </TableCell>
      <TableCell className="text-right">
        {snap ? (
          <div className="flex flex-col items-end gap-0.5">
            <span className="font-mono text-[11px] text-stone-700">
              {formatUtcTimestamp(snap.observed_at)}
            </span>
            <span className="text-[11px] text-stone-400">
              {snap.source} · {freshness.ageLabel}
            </span>
          </div>
        ) : (
          <UnavailableValue reason="No market snapshot ingested yet" />
        )}
      </TableCell>
    </TableRow>
  );
}

function PoolRow({ pool }: { pool: PoolSummary }) {
  const snap = pool.latest_snapshot;
  const freshness = evaluateFreshness(snap?.observed_at);

  return (
    <TableRow>
      <TableCell>
        <div className="flex flex-col gap-0.5">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-semibold text-stone-900">
              {pool.name ?? "Unnamed Pool"}
            </span>
            {pool.dex && (
              <Badge variant="secondary" className="text-[10px]">
                {pool.dex.name}
              </Badge>
            )}
            {pool.pool_fee_pct && (
              <Badge variant="outline" className="font-mono text-[10px]">
                {formatFeePercent(pool.pool_fee_pct)} fee
              </Badge>
            )}
          </div>
          <CopyableAddress address={pool.pool_address} label="pool address" />
        </div>
      </TableCell>
      <TableCell className="text-right font-mono text-xs tabular-nums">
        {snap?.pool_base_price_usd || snap?.pool_quote_price_usd ? (
          <div className="flex flex-col items-end">
            <span className="font-medium text-stone-900">
              {snap.pool_base_price_usd ? formatUsdPrice(snap.pool_base_price_usd) : "—"}
            </span>
            <span className="text-[11px] text-stone-400">
              Quote: {snap.pool_quote_price_usd ? formatUsdPrice(snap.pool_quote_price_usd) : "—"}
            </span>
          </div>
        ) : (
          <UnavailableValue />
        )}
      </TableCell>
      <TableCell className="text-right font-mono text-xs font-medium text-stone-900 tabular-nums">
        {snap?.pool_liquidity_usd ? (
          formatUsdCompact(snap.pool_liquidity_usd)
        ) : (
          <UnavailableValue />
        )}
      </TableCell>
      <TableCell className="text-right font-mono text-xs text-stone-700 tabular-nums">
        {snap?.pool_volume_24h_usd ? (
          <div className="flex flex-col items-end">
            <span>{formatUsdCompact(snap.pool_volume_24h_usd)}</span>
            {snap.pool_volume_1h_usd && (
              <span className="text-[11px] text-stone-400">
                1h: {formatUsdCompact(snap.pool_volume_1h_usd)}
              </span>
            )}
          </div>
        ) : (
          <UnavailableValue />
        )}
      </TableCell>
      <TableCell className="text-right font-mono text-xs tabular-nums">
        {snap && (snap.buys_24h !== null || snap.sells_24h !== null) ? (
          <div className="flex flex-col items-end">
            <span>
              <span className="text-teal-800">{formatInteger(snap.buys_24h)}</span>
              <span className="mx-1 text-stone-400">/</span>
              <span className="text-red-800">{formatInteger(snap.sells_24h)}</span>
            </span>
            <span className="text-[11px] text-stone-400">
              {snap.unique_traders_24h !== null
                ? `${formatInteger(snap.unique_traders_24h)} traders`
                : "traders —"}
            </span>
          </div>
        ) : (
          <UnavailableValue />
        )}
      </TableCell>
      <TableCell className="text-right">
        <PercentCell value={snap?.price_change_24h_pct} />
      </TableCell>
      <TableCell className="text-right">
        {snap ? (
          <div className="flex flex-col items-end gap-0.5">
            <span className="font-mono text-[11px] text-stone-700">
              {formatUtcTimestamp(snap.observed_at)}
            </span>
            <span className="text-[11px] text-stone-400">
              {snap.source} · {freshness.ageLabel}
            </span>
          </div>
        ) : (
          <UnavailableValue reason="No pool snapshot ingested yet" />
        )}
      </TableCell>
    </TableRow>
  );
}

function EventItem({ event }: { event: IntelligenceEvent }) {
  return (
    <div className="flex flex-col gap-2 py-3.5 first:pt-0 last:pb-0 sm:flex-row sm:items-start sm:justify-between">
      <div className="space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <SeverityBadge severity={event.severity} />
          <span className="font-mono text-[11px] text-stone-500">{event.event_type}</span>
          <span className="text-[11px] text-stone-400">· {event.source}</span>
        </div>
        <p className="text-sm font-medium text-stone-900">{event.title}</p>
        {event.summary && (
          <p className="text-xs leading-relaxed text-stone-600">{event.summary}</p>
        )}
      </div>
      <div className="shrink-0 font-mono text-[11px] text-stone-500 sm:text-right">
        {formatUtcTimestamp(event.detected_at)}
      </div>
    </div>
  );
}

export function MarketOverview() {
  const [data, setData] = React.useState<MarketOverviewResponse | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [refreshing, setRefreshing] = React.useState(false);

  const [refreshTick, setRefreshTick] = React.useState(0);

  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function load() {
      try {
        const payload = await fetchMarketOverview({ eventsLimit: 10, signal: controller.signal });
        if (!active) return;
        setData(payload);
        setError(null);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }
        if (err instanceof ApiError) {
          setError(err.message);
        } else {
          setError("An unexpected error occurred while fetching the market overview.");
        }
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

  const handleRefresh = React.useCallback(() => {
    setRefreshing(true);
    setError(null);
    setRefreshTick((t) => t + 1);
  }, []);

  const handleRetry = React.useCallback(() => {
    setLoading(true);
    setError(null);
    setRefreshTick((t) => t + 1);
  }, []);

  const latestObservedIso = data ? getLatestObservationIso(data) : null;
  const freshness = evaluateFreshness(latestObservedIso);

  const marketCapSummary = data
    ? sumAvailableDecimals(
        data.assets.map((a) => a.latest_market_snapshot?.aggregated_market_cap_usd)
      )
    : null;

  const poolLiquiditySummary = data
    ? sumAvailableDecimals(data.pools.map((p) => p.latest_snapshot?.pool_liquidity_usd))
    : null;

  const assetsWithSnapshots = data
    ? data.assets.filter((a) => a.latest_market_snapshot !== null).length
    : 0;

  const criticalCount = data
    ? data.recent_events.filter((e) => e.severity === "critical").length
    : 0;
  const warningCount = data
    ? data.recent_events.filter((e) => e.severity === "warning").length
    : 0;

  return (
    <div className="space-y-6">
      {/* Editorial Page Header */}
      <div className="flex flex-col justify-between gap-4 border-b border-stone-200/90 pb-5 sm:flex-row sm:items-end">
        <div className="space-y-1.5">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-stone-500">
            Solana Market Surveillance
          </p>
          <h1 className="font-serif text-2xl font-medium tracking-tight text-stone-900 sm:text-3xl">
            Market Overview
          </h1>
          <p className="max-w-2xl text-xs leading-relaxed text-stone-600 sm:text-sm">
            Persisted token market snapshots, DEX pool liquidity, and deterministic intelligence
            events served directly from SMIP&apos;s PostgreSQL store.
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          {data && (
            <Badge variant={freshness.isStale ? "warning" : "positive"} className="py-1">
              <Clock className="h-3 w-3" aria-hidden="true" />
              {freshness.isStale ? `Stale · ${freshness.ageLabel}` : `Fresh · ${freshness.ageLabel}`}
            </Badge>
          )}
          <Button
            variant="outline"
            size="sm"
            onClick={handleRefresh}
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

      {/* Loading State */}
      {loading && <OverviewSkeleton />}

      {/* Error State */}
      {!loading && error && (
        <ErrorState
          title="Market Overview Unavailable"
          message={error}
          onRetry={handleRetry}
        />
      )}

      {/* Loaded Content */}
      {!loading && !error && data && (
        <>
          {/* Data Coverage & Freshness Notice */}
          <div
            className={`flex flex-col gap-2 rounded-lg border px-4 py-3 text-xs sm:flex-row sm:items-center sm:justify-between ${
              freshness.isStale
                ? "border-amber-200/90 bg-amber-50/70 text-amber-950"
                : "border-stone-200/90 bg-white text-stone-700"
            }`}
          >
            <div className="flex items-start gap-2.5">
              {freshness.isStale ? (
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" aria-hidden="true" />
              ) : (
                <Info className="mt-0.5 h-4 w-4 shrink-0 text-stone-500" aria-hidden="true" />
              )}
              <div className="space-y-0.5">
                <p className="font-medium">
                  {freshness.isStale
                    ? `Historical snapshot window — latest observation exceeds ${STALE_THRESHOLD_MINUTES}-minute freshness SLA.`
                    : "Observations within freshness SLA."}
                </p>
                <p className="text-[11px] opacity-85">
                  Coverage is currently limited to the curated Solana watchlist ({data.assets.length}{" "}
                  tracked {data.assets.length === 1 ? "asset" : "assets"},{" "}
                  {data.pools.length} tracked {data.pools.length === 1 ? "pool" : "pools"}). Figures
                  below reflect persisted snapshots, not live unverified feeds.
                </p>
              </div>
            </div>
            <div className="shrink-0 font-mono text-[11px] sm:text-right">
              <div>Latest obs: {formatUtcTimestamp(latestObservedIso)}</div>
              <div className="text-[10px] opacity-75">
                API fetched: {formatUtcTimestamp(data.as_of)}
              </div>
            </div>
          </div>

          {/* KPI Summary Strip */}
          <section aria-label="Key market summary metrics" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <Card>
              <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                <CardTitle className="text-xs font-medium text-stone-500">
                  Tracked Assets
                </CardTitle>
                <Coins className="h-4 w-4 text-stone-400" aria-hidden="true" />
              </CardHeader>
              <CardContent>
                <div className="font-mono text-2xl font-semibold tracking-tight text-stone-900 tabular-nums">
                  {formatInteger(data.assets.length)}
                </div>
                <p className="mt-1 text-[11px] text-stone-500">
                  {assetsWithSnapshots} of {data.assets.length} with CoinGecko snapshots
                </p>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                <CardTitle className="text-xs font-medium text-stone-500">
                  Tracked Market Cap
                </CardTitle>
                <Layers className="h-4 w-4 text-stone-400" aria-hidden="true" />
              </CardHeader>
              <CardContent>
                <div className="font-mono text-2xl font-semibold tracking-tight text-stone-900 tabular-nums">
                  {marketCapSummary && marketCapSummary.total !== null ? (
                    formatUsdCompact(marketCapSummary.total)
                  ) : (
                    <UnavailableValue reason="Market cap unavailable for all tracked assets" />
                  )}
                </div>
                <p className="mt-1 text-[11px] text-stone-500">
                  {marketCapSummary
                    ? `Sum of ${marketCapSummary.populatedCount} of ${marketCapSummary.totalCount} tracked assets`
                    : "Aggregated CoinGecko data"}
                </p>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                <CardTitle className="text-xs font-medium text-stone-500">
                  Tracked Pool Liquidity
                </CardTitle>
                <Droplets className="h-4 w-4 text-stone-400" aria-hidden="true" />
              </CardHeader>
              <CardContent>
                <div className="font-mono text-2xl font-semibold tracking-tight text-stone-900 tabular-nums">
                  {poolLiquiditySummary && poolLiquiditySummary.total !== null ? (
                    formatUsdCompact(poolLiquiditySummary.total)
                  ) : (
                    <UnavailableValue reason="Pool liquidity unavailable for all tracked pools" />
                  )}
                </div>
                <p className="mt-1 text-[11px] text-stone-500">
                  {poolLiquiditySummary
                    ? `Across ${poolLiquiditySummary.populatedCount} of ${poolLiquiditySummary.totalCount} DEX ${
                        poolLiquiditySummary.totalCount === 1 ? "pool" : "pools"
                      }`
                    : "Pool-level GeckoTerminal data"}
                </p>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                <CardTitle className="text-xs font-medium text-stone-500">
                  Intelligence Events
                </CardTitle>
                <Activity className="h-4 w-4 text-stone-400" aria-hidden="true" />
              </CardHeader>
              <CardContent>
                <div className="font-mono text-2xl font-semibold tracking-tight text-stone-900 tabular-nums">
                  {formatInteger(data.recent_events.length)}
                </div>
                <p className="mt-1 text-[11px] text-stone-500">
                  {data.recent_events.length === 0
                    ? "No anomaly thresholds crossed"
                    : `${criticalCount} critical · ${warningCount} warning`}
                </p>
              </CardContent>
            </Card>
          </section>

          {/* Aggregated Token Markets Table */}
          <Card>
            <CardHeader className="flex flex-col gap-1 border-b border-stone-100 sm:flex-row sm:items-center sm:justify-between">
              <div>
                <CardTitle>Aggregated Token Markets</CardTitle>
                <CardDescription>
                  Cross-venue token market snapshots ingested from CoinGecko.
                </CardDescription>
              </div>
              <Badge variant="outline" className="w-fit font-mono text-[10px]">
                SOURCE: COINGECKO
              </Badge>
            </CardHeader>
            <CardContent className="p-0">
              {data.assets.length === 0 ? (
                <div className="p-5">
                  <EmptyState
                    title="No tracked assets found"
                    description="Seed the watchlist and run market ingestion to populate Solana token snapshots."
                  />
                </div>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow className="hover:bg-transparent">
                      <TableHead>Asset</TableHead>
                      <TableHead className="text-right">Price (USD)</TableHead>
                      <TableHead className="text-right">24h Change</TableHead>
                      <TableHead className="text-right">24h Volume</TableHead>
                      <TableHead className="text-right">Market Cap</TableHead>
                      <TableHead className="text-right">Observed (UTC)</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {data.assets.map((asset) => (
                      <AssetRow key={asset.id} asset={asset} />
                    ))}
                  </TableBody>
                </Table>
              )}
            </CardContent>
            <CardFooter className="text-[11px] leading-relaxed text-stone-500">
              Aggregated token metrics are kept separate from DEX pool-specific prices. Missing
              provider fields are marked &ldquo;—&rdquo; rather than zero.
            </CardFooter>
          </Card>

          {/* Tracked DEX Liquidity Pools Table */}
          <Card>
            <CardHeader className="flex flex-col gap-1 border-b border-stone-100 sm:flex-row sm:items-center sm:justify-between">
              <div>
                <CardTitle>Tracked DEX Liquidity Pools</CardTitle>
                <CardDescription>
                  Pool-level pricing, liquidity depth, and 24-hour buy/sell activity on Solana DEXs.
                </CardDescription>
              </div>
              <Badge variant="outline" className="w-fit font-mono text-[10px]">
                SOURCE: GECKOTERMINAL
              </Badge>
            </CardHeader>
            <CardContent className="p-0">
              {data.pools.length === 0 ? (
                <div className="p-5">
                  <EmptyState
                    title="No liquidity pools tracked"
                    description="Run pool ingestion to record Solana DEX pool snapshots."
                  />
                </div>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow className="hover:bg-transparent">
                      <TableHead>Pool</TableHead>
                      <TableHead className="text-right">Base / Quote USD</TableHead>
                      <TableHead className="text-right">Liquidity</TableHead>
                      <TableHead className="text-right">Volume (24h / 1h)</TableHead>
                      <TableHead className="text-right">Buys / Sells (24h)</TableHead>
                      <TableHead className="text-right">24h Change</TableHead>
                      <TableHead className="text-right">Observed (UTC)</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {data.pools.map((pool) => (
                      <PoolRow key={pool.id} pool={pool} />
                    ))}
                  </TableBody>
                </Table>
              )}
            </CardContent>
            <CardFooter className="text-[11px] leading-relaxed text-stone-500">
              Pool liquidity represents total pool reserves and is not attributed exclusively to
              either constituent token.
            </CardFooter>
          </Card>

          {/* Recent Intelligence Events */}
          <Card>
            <CardHeader className="flex flex-col gap-1 border-b border-stone-100 sm:flex-row sm:items-center sm:justify-between">
              <div>
                <CardTitle>Recent Intelligence Events</CardTitle>
                <CardDescription>
                  Deterministic market and liquidity signals detected from persisted history.
                </CardDescription>
              </div>
              <Badge variant="outline" className="w-fit font-mono text-[10px]">
                DETERMINISTIC ENGINE
              </Badge>
            </CardHeader>
            <CardContent className="pt-4">
              {data.recent_events.length === 0 ? (
                <EmptyState
                  icon={<ShieldAlert className="h-4 w-4" aria-hidden="true" />}
                  title="No intelligence events triggered"
                  description="No persisted observations have crossed deterministic anomaly thresholds yet. Events appear here automatically once sufficient historical depth triggers a detector."
                />
              ) : (
                <div className="divide-y divide-stone-100">
                  {data.recent_events.map((event) => (
                    <EventItem key={event.id} event={event} />
                  ))}
                </div>
              )}
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
