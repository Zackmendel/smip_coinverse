"use client";

import * as React from "react";
import Link from "next/link";
import {
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  Clock,
  ExternalLink,
  Info,
  Newspaper,
  RefreshCw,
  ShieldAlert,
  TrendingDown,
  TrendingUp,
} from "lucide-react";
import { PoolOhlcvChart } from "@/components/charts/pool-ohlcv-chart";
import { TokenMarketChart } from "@/components/charts/token-market-chart";
import { PaginationBar } from "@/components/shared/pagination-bar";
import {
  CopyableAddress,
  EmptyState,
  ErrorState,
  UnavailableValue,
} from "@/components/shared/state-views";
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
  ApiError,
  fetchAssetDetail,
  fetchAssetMarketHistory,
  fetchPoolOhlcv,
} from "@/lib/api";
import {
  STALE_THRESHOLD_MINUTES,
  evaluateFreshness,
  formatInteger,
  formatPercentChange,
  formatTokenQuantity,
  formatUsdCompact,
  formatUsdPrice,
  formatUtcTimestamp,
  isSafeHttpUrl,
} from "@/lib/format";
import type {
  AssetDetailResponse,
  OhlcvCandle,
  OhlcvTimeframe,
  PaginatedResponse,
  TokenMarketSnapshot,
} from "@/types/api";

const WSOL_MINT = "So11111111111111111111111111111111111111112";
const HISTORY_PAGE_SIZE = 20;

function PercentText({ value }: { value: string | null | undefined }) {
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

function positionLabel(pos: number | null): string {
  if (pos === 0) return "Base";
  if (pos === 1) return "Quote";
  return "Unclassified";
}

export function TokenDetail({ mint }: { mint: string }) {
  const [detail, setDetail] = React.useState<AssetDetailResponse | null>(null);
  const [history, setHistory] = React.useState<PaginatedResponse<TokenMarketSnapshot> | null>(null);
  const [historyOffset, setHistoryOffset] = React.useState(0);

  const [selectedPoolAddress, setSelectedPoolAddress] = React.useState<string | null>(null);
  const [timeframe, setTimeframe] = React.useState<OhlcvTimeframe>("hour");
  const [ohlcv, setOhlcv] = React.useState<PaginatedResponse<OhlcvCandle> | null>(null);
  const [ohlcvLoading, setOhlcvLoading] = React.useState(false);
  const [ohlcvError, setOhlcvError] = React.useState<string | null>(null);

  const [loading, setLoading] = React.useState(true);
  const [refreshing, setRefreshing] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [refreshTick, setRefreshTick] = React.useState(0);

  // Load asset detail + aggregated market history
  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function load() {
      try {
        const [assetRes, historyRes] = await Promise.all([
          fetchAssetDetail(mint, { eventsLimit: 10, newsLimit: 8, signal: controller.signal }),
          fetchAssetMarketHistory(mint, {
            limit: HISTORY_PAGE_SIZE,
            offset: historyOffset,
            signal: controller.signal,
          }),
        ]);
        if (!active) return;
        setDetail(assetRes);
        setHistory(historyRes);
        setSelectedPoolAddress((prev) => {
          if (prev && assetRes.pools.some((p) => p.pool_address === prev)) return prev;
          return assetRes.pools[0]?.pool_address ?? null;
        });
        setError(null);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setError(
          err instanceof ApiError
            ? err.status === 404
              ? `No tracked asset found for mint address ${mint}.`
              : err.message
            : "An unexpected error occurred while loading token details."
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
  }, [mint, historyOffset, refreshTick]);

  // Load pool-specific OHLCV for the selected associated pool
  React.useEffect(() => {
    if (!selectedPoolAddress) return;
    const controller = new AbortController();
    let active = true;
    const poolAddr = selectedPoolAddress;

    async function loadOhlcv() {
      setOhlcvLoading(true);
      setOhlcvError(null);
      try {
        const res = await fetchPoolOhlcv(poolAddr, {
          timeframe,
          limit: 200,
          offset: 0,
          signal: controller.signal,
        });
        if (!active) return;
        setOhlcv(res);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setOhlcv(null);
        setOhlcvError(
          err instanceof ApiError ? err.message : "Failed to load pool OHLCV candles."
        );
      } finally {
        if (active) setOhlcvLoading(false);
      }
    }

    void loadOhlcv();
    return () => {
      active = false;
      controller.abort();
    };
  }, [selectedPoolAddress, timeframe, refreshTick]);

  const handleRefresh = React.useCallback(() => {
    setRefreshing(true);
    setRefreshTick((t) => t + 1);
  }, []);

  const handleRetry = React.useCallback(() => {
    setLoading(true);
    setError(null);
    setRefreshTick((t) => t + 1);
  }, []);

  if (loading) {
    return (
      <div className="space-y-6" aria-busy="true" aria-label="Loading token detail">
        <Skeleton className="h-5 w-36" />
        <Skeleton className="h-16 w-full" />
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-28 w-full" />
          ))}
        </div>
        <Skeleton className="h-72 w-full" />
      </div>
    );
  }

  if (error || !detail) {
    return (
      <div className="space-y-4">
        <Link
          href="/markets"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-stone-600 hover:text-stone-900"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Back to Markets
        </Link>
        <ErrorState
          title="Token Detail Unavailable"
          message={error ?? "Asset could not be loaded."}
          onRetry={handleRetry}
        />
      </div>
    );
  }

  const snap = detail.latest_market_snapshot;
  const fallbackPool =
    !snap
      ? detail.pools.find(
          (p) =>
            p.latest_snapshot &&
            (p.token_position === 0
              ? p.latest_snapshot.pool_base_price_usd !== null
              : p.token_position === 1
                ? p.latest_snapshot.pool_quote_price_usd !== null
                : false)
        ) ?? null
      : null;
  const fallbackSnap = fallbackPool?.latest_snapshot ?? null;
  const fallbackPriceUsd =
    fallbackPool && fallbackSnap
      ? fallbackPool.token_position === 0
        ? fallbackSnap.pool_base_price_usd
        : fallbackPool.token_position === 1
          ? fallbackSnap.pool_quote_price_usd
          : null
      : null;
  const freshness = evaluateFreshness(snap?.observed_at);
  const isWsol = detail.mint_address === WSOL_MINT;
  const selectedPool =
    detail.pools.find((p) => p.pool_address === selectedPoolAddress) ?? null;

  return (
    <div className="space-y-6">
      {/* Breadcrumb */}
      <div className="flex items-center justify-between gap-2">
        <Link
          href="/markets"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-stone-600 hover:text-stone-900"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Markets
        </Link>
        <Button variant="outline" size="sm" onClick={handleRefresh} disabled={refreshing}>
          <RefreshCw
            className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`}
            aria-hidden="true"
          />
          Refresh
        </Button>
      </div>

      {/* Asset Header */}
      <div className="flex flex-col justify-between gap-4 border-b border-stone-200/90 pb-5 sm:flex-row sm:items-end">
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="font-serif text-2xl font-medium tracking-tight text-stone-900 sm:text-3xl">
              {detail.name ?? detail.symbol ?? "Unknown Asset"}
            </h1>
            {detail.symbol && (
              <Badge variant="secondary" className="font-mono text-xs">
                {detail.symbol}
              </Badge>
            )}
            {isWsol && (
              <Badge variant="outline" className="text-[11px]">
                Wrapped SOL (WSOL) Mint
              </Badge>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-stone-500">
            <span className="inline-flex items-center gap-1">
              Mint: <CopyableAddress address={detail.mint_address} label="mint address" />
            </span>
            {detail.coingecko_id && (
              <span className="font-mono text-[11px]">CoinGecko ID: {detail.coingecko_id}</span>
            )}
            {detail.decimals !== null && (
              <span className="font-mono text-[11px]">Decimals: {detail.decimals}</span>
            )}
          </div>
        </div>

        <Badge variant={freshness.isStale ? "warning" : "positive"} className="w-fit py-1">
          <Clock className="h-3 w-3" aria-hidden="true" />
          {snap
            ? freshness.isStale
              ? `Historical Snapshot · ${freshness.ageLabel}`
              : `Observed ${freshness.ageLabel}`
            : "No Market Snapshot"}
        </Badge>
      </div>

      {/* Freshness & Provenance Notice */}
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
              {snap
                ? freshness.isStale
                  ? `Recorded snapshot exceeds ${STALE_THRESHOLD_MINUTES}-minute SLA — values reflect historical observations, not live prices.`
                  : `Latest aggregated snapshot from ${snap.source}.`
                : fallbackPool && fallbackSnap
                  ? `No CoinGecko aggregated snapshot yet — displaying Pool-Derived · GeckoTerminal metrics from associated pool (${fallbackPool.name ?? fallbackPool.pool_address}). Figures reflect that pool only, not token-wide aggregated volume.`
                  : "No CoinGecko market snapshot has been persisted for this asset yet."}
            </p>
            {isWsol && (
              <p className="text-[11px] opacity-85">
                Note: On-chain SPL supply for this mint reflects Wrapped SOL (WSOL) only, not native
                or circulating SOL supply.
              </p>
            )}
          </div>
        </div>
        {snap && (
          <div className="shrink-0 font-mono text-[11px] sm:text-right">
            <div>Observed: {formatUtcTimestamp(snap.observed_at)}</div>
            <div className="text-[10px] opacity-75">Source: {snap.source}</div>
          </div>
        )}
      </div>

      {/* Key Metrics Strip */}
      <section aria-label="Asset market summary" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-medium text-stone-500">
              {snap ? "Recorded Aggregated Price" : fallbackPriceUsd ? "Pool-Derived Price" : "Recorded Aggregated Price"}
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-1">
            <div className="font-mono text-2xl font-semibold text-stone-900 tabular-nums">
              {snap?.aggregated_price_usd ? (
                formatUsdPrice(snap.aggregated_price_usd)
              ) : fallbackPriceUsd ? (
                formatUsdPrice(fallbackPriceUsd)
              ) : (
                <UnavailableValue />
              )}
            </div>
            <div className="flex items-center gap-2 text-[11px] text-stone-500">
              {snap ? (
                <>
                  <span>24h:</span>
                  <PercentText value={snap.price_change_24h_pct} />
                </>
              ) : fallbackSnap ? (
                <span className="font-mono text-[10px] uppercase">
                  Pool-Derived · GeckoTerminal
                  {fallbackSnap.pool_liquidity_usd
                    ? ` · Liq ${formatUsdCompact(fallbackSnap.pool_liquidity_usd)}`
                    : ""}
                  {fallbackSnap.pool_volume_24h_usd
                    ? ` · 24h Vol ${formatUsdCompact(fallbackSnap.pool_volume_24h_usd)}`
                    : ""}
                </span>
              ) : (
                <>
                  <span>24h:</span>
                  <PercentText value={null} />
                </>
              )}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-medium text-stone-500">
              Aggregated Market Cap
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-1">
            <div className="font-mono text-2xl font-semibold text-stone-900 tabular-nums">
              {snap?.aggregated_market_cap_usd ? (
                formatUsdCompact(snap.aggregated_market_cap_usd)
              ) : (
                <UnavailableValue />
              )}
            </div>
            <p className="text-[11px] text-stone-500">
              FDV:{" "}
              {snap?.aggregated_fdv_usd ? formatUsdCompact(snap.aggregated_fdv_usd) : "Unavailable"}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-medium text-stone-500">
              Aggregated 24h Volume
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-1">
            <div className="font-mono text-2xl font-semibold text-stone-900 tabular-nums">
              {snap?.aggregated_volume_24h_usd ? (
                formatUsdCompact(snap.aggregated_volume_24h_usd)
              ) : (
                <UnavailableValue />
              )}
            </div>
            <p className="text-[11px] text-stone-500">
              Source: {snap?.source ?? "Unavailable"}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-medium text-stone-500">
              {isWsol ? "Wrapped SOL SPL Supply" : "On-Chain Token Supply"}
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-1">
            <div className="font-mono text-2xl font-semibold text-stone-900 tabular-nums">
              {detail.total_supply ? (
                formatTokenQuantity(detail.total_supply)
              ) : (
                <UnavailableValue reason="Token supply not yet recorded" />
              )}
            </div>
            <p className="text-[11px] text-stone-500">
              {isWsol
                ? "WSOL SPL mint only (not native SOL)"
                : "Solana RPC getTokenSupply"}
            </p>
          </CardContent>
        </Card>
      </section>

      {/* Pool-Specific OHLCV Chart (when associated pools exist) */}
      {selectedPool && (
        <Card>
          <CardHeader className="flex flex-col gap-3 border-b border-stone-100 sm:flex-row sm:items-center sm:justify-between">
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <CardTitle>
                  Pool-Specific Price History — {selectedPool.name ?? "Associated Pool"}
                </CardTitle>
                <Badge variant="warning" className="text-[10px]">
                  Pool-Specific OHLCV (Not Aggregated Token Price)
                </Badge>
              </div>
              <CardDescription>
                DEX candle history from GeckoTerminal for{" "}
                {selectedPool.dex?.name ?? "Solana DEX"} (role:{" "}
                {positionLabel(selectedPool.token_position)}). Kept strictly separate from
                CoinGecko aggregated token pricing.
              </CardDescription>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {detail.pools.length > 1 && (
                <select
                  aria-label="Select associated pool"
                  value={selectedPool.pool_address}
                  onChange={(e) => setSelectedPoolAddress(e.target.value)}
                  className="h-7 rounded-md border border-stone-300 bg-white px-2 text-xs text-stone-800"
                >
                  {detail.pools.map((p) => (
                    <option key={p.pool_id} value={p.pool_address}>
                      {p.name ?? p.pool_address}
                    </option>
                  ))}
                </select>
              )}
              <div className="inline-flex rounded-md border border-stone-200 bg-stone-50 p-0.5">
                {(["minute", "hour", "day"] as OhlcvTimeframe[]).map((tf) => (
                  <button
                    key={tf}
                    type="button"
                    onClick={() => setTimeframe(tf)}
                    className={`rounded px-2 py-0.5 text-[11px] font-medium capitalize transition-colors ${
                      timeframe === tf
                        ? "bg-stone-900 text-stone-50"
                        : "text-stone-600 hover:text-stone-900"
                    }`}
                  >
                    {tf}
                  </button>
                ))}
              </div>
              <Link
                href={`/markets/pools/${selectedPool.pool_address}`}
                className="inline-flex items-center gap-1 rounded-md border border-stone-300 bg-white px-2.5 py-1 text-[11px] font-medium text-stone-800 hover:bg-stone-50"
              >
                Full Pool Inspector
                <ArrowRight className="h-3 w-3" aria-hidden="true" />
              </Link>
            </div>
          </CardHeader>
          <CardContent className="pt-4">
            {ohlcvLoading ? (
              <Skeleton className="h-[320px] w-full" />
            ) : ohlcvError ? (
              <ErrorState title="Unable to load pool OHLCV" message={ohlcvError} />
            ) : !ohlcv || ohlcv.items.length === 0 ? (
              <EmptyState
                title={`No ${timeframe} OHLCV candles recorded`}
                description={`No persisted ${timeframe}-interval candles exist for this pool yet. Try switching to the "hour" timeframe.`}
              />
            ) : (
              <PoolOhlcvChart candles={ohlcv.items} height={320} />
            )}
          </CardContent>
          <CardFooter className="justify-between text-[11px] text-stone-500">
            <span>
              {ohlcv && ohlcv.items.length > 0
                ? `${ohlcv.items.length} of ${ohlcv.pagination.total} persisted ${timeframe} candles · Source: ${ohlcv.items[0]?.source ?? "geckoterminal"}`
                : "Source: GeckoTerminal OHLCV"}
            </span>
            <span>TradingView Lightweight Charts</span>
          </CardFooter>
        </Card>
      )}

      {/* Historical Aggregated Market Observations */}
      <Card>
        <CardHeader className="flex flex-col gap-1 border-b border-stone-100 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle>Aggregated Token Market Observations</CardTitle>
            <CardDescription>
              Persisted CoinGecko snapshots ordered newest-first.{" "}
              {history && history.pagination.total < 10
                ? `Only ${history.pagination.total} observations recorded so far — displayed as an exact table rather than an interpolated chart.`
                : "Exact recorded Decimal values with UTC observation timestamps."}
            </CardDescription>
          </div>
          <Badge variant="outline" className="w-fit font-mono text-[10px]">
            AGGREGATED · COINGECKO
          </Badge>
        </CardHeader>
        <CardContent className="p-0">
          {!history || history.items.length === 0 ? (
            <div className="p-5">
              <EmptyState
                title="No historical market snapshots"
                description="Run market ingestion to record aggregated CoinGecko snapshots for this asset."
              />
            </div>
          ) : (
            <>
              <div className="border-b border-stone-100 p-4">
                <TokenMarketChart snapshots={history.items} height={260} />
              </div>
              <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Observed (UTC)</TableHead>
                  <TableHead className="text-right">Price (USD)</TableHead>
                  <TableHead className="text-right">24h Change</TableHead>
                  <TableHead className="text-right">24h Volume</TableHead>
                  <TableHead className="text-right">Market Cap</TableHead>
                  <TableHead className="text-right">Source</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {history.items.map((row) => (
                  <TableRow key={row.id}>
                    <TableCell className="font-mono text-xs text-stone-700">
                      {formatUtcTimestamp(row.observed_at)}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs font-medium text-stone-900 tabular-nums">
                      {row.aggregated_price_usd ? (
                        formatUsdPrice(row.aggregated_price_usd)
                      ) : (
                        <UnavailableValue />
                      )}
                    </TableCell>
                    <TableCell className="text-right">
                      <PercentText value={row.price_change_24h_pct} />
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs text-stone-700 tabular-nums">
                      {row.aggregated_volume_24h_usd ? (
                        formatUsdCompact(row.aggregated_volume_24h_usd)
                      ) : (
                        <UnavailableValue />
                      )}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs text-stone-700 tabular-nums">
                      {row.aggregated_market_cap_usd ? (
                        formatUsdCompact(row.aggregated_market_cap_usd)
                      ) : (
                        <UnavailableValue />
                      )}
                    </TableCell>
                    <TableCell className="text-right font-mono text-[11px] text-stone-500">
                      {row.source}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            </>
          )}
        </CardContent>
        {history && (
          <PaginationBar
            pagination={history.pagination}
            onPageChange={(nextOffset) => setHistoryOffset(nextOffset)}
          />
        )}
      </Card>

      {/* Associated Liquidity Pools */}
      <Card>
        <CardHeader className="border-b border-stone-100">
          <CardTitle>Associated Liquidity Pools</CardTitle>
          <CardDescription>
            DEX pools containing this asset. Click any pool to inspect OHLCV candles and recent
            trades.
          </CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {detail.pools.length === 0 ? (
            <div className="p-5">
              <EmptyState
                title="No associated pools tracked"
                description="No tracked DEX pools are currently linked to this asset."
              />
            </div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Pool</TableHead>
                  <TableHead>Role</TableHead>
                  <TableHead className="text-right">Liquidity</TableHead>
                  <TableHead className="text-right">24h Volume</TableHead>
                  <TableHead className="text-right">Buys / Sells</TableHead>
                  <TableHead className="text-right">Observed (UTC)</TableHead>
                  <TableHead className="text-right">Inspect</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {detail.pools.map((pool) => {
                  const ps = pool.latest_snapshot;
                  return (
                    <TableRow key={pool.pool_id}>
                      <TableCell>
                        <div className="flex flex-col gap-0.5">
                          <div className="flex items-center gap-1.5">
                            <Link
                              href={`/markets/pools/${pool.pool_address}`}
                              className="font-semibold text-stone-900 underline-offset-4 hover:underline"
                            >
                              {pool.name ?? "Unnamed Pool"}
                            </Link>
                            {pool.dex && (
                              <Badge variant="secondary" className="text-[10px]">
                                {pool.dex.name}
                              </Badge>
                            )}
                          </div>
                          <CopyableAddress address={pool.pool_address} label="pool address" />
                        </div>
                      </TableCell>
                      <TableCell>
                        <Badge variant="outline" className="text-[10px]">
                          {positionLabel(pool.token_position)}
                        </Badge>
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs font-medium text-stone-900 tabular-nums">
                        {ps?.pool_liquidity_usd ? (
                          formatUsdCompact(ps.pool_liquidity_usd)
                        ) : (
                          <UnavailableValue />
                        )}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs text-stone-700 tabular-nums">
                        {ps?.pool_volume_24h_usd ? (
                          formatUsdCompact(ps.pool_volume_24h_usd)
                        ) : (
                          <UnavailableValue />
                        )}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs tabular-nums">
                        {ps && (ps.buys_24h !== null || ps.sells_24h !== null) ? (
                          <span>
                            <span className="text-teal-800">{formatInteger(ps.buys_24h)}</span>
                            <span className="mx-1 text-stone-400">/</span>
                            <span className="text-red-800">{formatInteger(ps.sells_24h)}</span>
                          </span>
                        ) : (
                          <UnavailableValue />
                        )}
                      </TableCell>
                      <TableCell className="text-right font-mono text-[11px] text-stone-600">
                        {ps ? formatUtcTimestamp(ps.observed_at) : <UnavailableValue />}
                      </TableCell>
                      <TableCell className="text-right">
                        <Link
                          href={`/markets/pools/${pool.pool_address}`}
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
      </Card>

      {/* Related Intelligence Events & Related News (strictly separated) */}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader className="border-b border-stone-100">
            <CardTitle>Deterministic Intelligence Events</CardTitle>
            <CardDescription>
              Threshold-triggered signals linked to this asset.
            </CardDescription>
          </CardHeader>
          <CardContent className="pt-4">
            {detail.recent_events.length === 0 ? (
              <EmptyState
                icon={<ShieldAlert className="h-4 w-4" aria-hidden="true" />}
                title="No intelligence events for this asset"
                description="No deterministic anomaly thresholds have triggered for this asset yet."
              />
            ) : (
              <div className="divide-y divide-stone-100">
                {detail.recent_events.map((ev) => (
                  <div key={ev.id} className="space-y-1 py-3 first:pt-0 last:pb-0">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5">
                        <Badge
                          variant={
                            ev.severity === "critical"
                              ? "negative"
                              : ev.severity === "warning"
                                ? "warning"
                                : "secondary"
                          }
                        >
                          {ev.severity}
                        </Badge>
                        <span className="font-mono text-[11px] text-stone-500">
                          {ev.event_type}
                        </span>
                      </div>
                      <span className="font-mono text-[11px] text-stone-400">
                        {formatUtcTimestamp(ev.detected_at)}
                      </span>
                    </div>
                    <Link
                      href={`/intelligence/${ev.id}`}
                      className="block text-sm font-medium text-stone-900 underline-offset-4 hover:underline"
                    >
                      {ev.title}
                    </Link>
                    {ev.summary && (
                      <p className="text-xs leading-relaxed text-stone-600">{ev.summary}</p>
                    )}
                  </div>
                ))}
              </div>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="border-b border-stone-100">
            <CardTitle>Related News (Unverified External Media)</CardTitle>
            <CardDescription>
              External articles tagged with this asset&apos;s CoinGecko ID. Not verified market
              signals.
            </CardDescription>
          </CardHeader>
          <CardContent className="pt-4">
            {detail.recent_news.length === 0 ? (
              <EmptyState
                icon={<Newspaper className="h-4 w-4" aria-hidden="true" />}
                title="No related news items"
                description="No ingested news articles currently reference this asset."
              />
            ) : (
              <div className="divide-y divide-stone-100">
                {detail.recent_news.map((item) => (
                  <div key={item.id} className="space-y-1 py-3 first:pt-0 last:pb-0">
                    <div className="flex items-center justify-between gap-2 text-[11px] text-stone-500">
                      <span>{item.source_name ?? item.source}</span>
                      <span className="font-mono">
                        {item.published_at ? formatUtcTimestamp(item.published_at) : "—"}
                      </span>
                    </div>
                    {isSafeHttpUrl(item.url) ? (
                      <a
                        href={item.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-start gap-1 text-sm font-medium text-stone-900 underline-offset-4 hover:underline"
                      >
                        <span>{item.title}</span>
                        <ExternalLink className="mt-1 h-3 w-3 shrink-0 text-stone-400" aria-hidden="true" />
                      </a>
                    ) : (
                      <p className="text-sm font-medium text-stone-900">{item.title}</p>
                    )}
                  </div>
                ))}
              </div>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
