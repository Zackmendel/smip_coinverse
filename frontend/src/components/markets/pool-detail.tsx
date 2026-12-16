"use client";

import * as React from "react";
import Link from "next/link";
import {
  AlertCircle,
  ArrowLeft,
  Clock,
  Info,
  RefreshCw,
} from "lucide-react";
import { PoolOhlcvChart } from "@/components/charts/pool-ohlcv-chart";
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
  fetchPoolDetail,
  fetchPoolOhlcv,
  fetchPoolTrades,
} from "@/lib/api";
import {
  STALE_THRESHOLD_MINUTES,
  evaluateFreshness,
  formatFeePercent,
  formatInteger,
  formatPercentChange,
  formatTokenQuantity,
  formatUsdCompact,
  formatUsdPrice,
  formatUtcTimestamp,
} from "@/lib/format";
import type {
  OhlcvCandle,
  OhlcvTimeframe,
  PaginatedResponse,
  PoolDetailResponse,
  PoolTrade,
} from "@/types/api";

const TRADES_PAGE_SIZE = 25;

export function PoolDetail({ address }: { address: string }) {
  const [pool, setPool] = React.useState<PoolDetailResponse | null>(null);
  const [timeframe, setTimeframe] = React.useState<OhlcvTimeframe>("hour");
  const [ohlcv, setOhlcv] = React.useState<PaginatedResponse<OhlcvCandle> | null>(null);
  const [ohlcvLoading, setOhlcvLoading] = React.useState(true);
  const [ohlcvError, setOhlcvError] = React.useState<string | null>(null);

  const [tradeKind, setTradeKind] = React.useState<"all" | "buy" | "sell">("all");
  const [anomalousOnly, setAnomalousOnly] = React.useState(false);
  const [tradesOffset, setTradesOffset] = React.useState(0);
  const [trades, setTrades] = React.useState<PaginatedResponse<PoolTrade> | null>(null);
  const [tradesLoading, setTradesLoading] = React.useState(true);

  const [loading, setLoading] = React.useState(true);
  const [refreshing, setRefreshing] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [refreshTick, setRefreshTick] = React.useState(0);

  // Pool detail
  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function load() {
      try {
        const res = await fetchPoolDetail(address, { signal: controller.signal });
        if (!active) return;
        setPool(res);
        setError(null);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setError(
          err instanceof ApiError
            ? err.status === 404
              ? `No tracked liquidity pool found for address ${address}.`
              : err.message
            : "An unexpected error occurred while loading pool details."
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
  }, [address, refreshTick]);

  // Pool OHLCV
  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function loadOhlcv() {
      setOhlcvLoading(true);
      setOhlcvError(null);
      try {
        const res = await fetchPoolOhlcv(address, {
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
  }, [address, timeframe, refreshTick]);

  // Pool Trades
  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function loadTrades() {
      setTradesLoading(true);
      try {
        const res = await fetchPoolTrades(address, {
          kind: tradeKind === "all" ? undefined : tradeKind,
          anomalousOnly,
          limit: TRADES_PAGE_SIZE,
          offset: tradesOffset,
          signal: controller.signal,
        });
        if (!active) return;
        setTrades(res);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setTrades(null);
      } finally {
        if (active) setTradesLoading(false);
      }
    }

    void loadTrades();
    return () => {
      active = false;
      controller.abort();
    };
  }, [address, tradeKind, anomalousOnly, tradesOffset, refreshTick]);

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
      <div className="space-y-6" aria-busy="true" aria-label="Loading pool intelligence">
        <Skeleton className="h-5 w-36" />
        <Skeleton className="h-16 w-full" />
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-28 w-full" />
          ))}
        </div>
        <Skeleton className="h-[360px] w-full" />
      </div>
    );
  }

  if (error || !pool) {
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
          title="Pool Intelligence Unavailable"
          message={error ?? "Pool could not be loaded."}
          onRetry={handleRetry}
        />
      </div>
    );
  }

  const snap = pool.latest_snapshot;
  const freshness = evaluateFreshness(snap?.observed_at);
  const change24h = formatPercentChange(snap?.price_change_24h_pct);
  const baseAsset = pool.assets.find((a) => a.token_position === 0) ?? pool.assets[0] ?? null;
  const quoteAsset = pool.assets.find((a) => a.token_position === 1) ?? pool.assets[1] ?? null;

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

      {/* Pool Header */}
      <div className="flex flex-col justify-between gap-4 border-b border-stone-200/90 pb-5 sm:flex-row sm:items-end">
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="font-serif text-2xl font-medium tracking-tight text-stone-900 sm:text-3xl">
              {pool.name ?? "Solana Liquidity Pool"}
            </h1>
            {pool.dex && <Badge variant="secondary">{pool.dex.name}</Badge>}
            {pool.pool_fee_pct && (
              <Badge variant="outline" className="font-mono text-[11px]">
                {formatFeePercent(pool.pool_fee_pct)} fee
              </Badge>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-stone-500">
            <span className="inline-flex items-center gap-1">
              Pool: <CopyableAddress address={pool.pool_address} label="pool address" />
            </span>
            <span className="font-mono text-[11px] uppercase">Network: {pool.network}</span>
            {pool.pool_created_at && (
              <span className="font-mono text-[11px]">
                Created: {formatUtcTimestamp(pool.pool_created_at)}
              </span>
            )}
          </div>

          {pool.assets.length > 0 && (
            <div className="flex flex-wrap items-center gap-2 pt-1">
              {pool.assets.map((asset) => (
                <Link
                  key={asset.asset_id}
                  href={`/markets/${asset.mint_address}`}
                  className="inline-flex items-center gap-1.5 rounded-md border border-stone-200 bg-white px-2.5 py-1 text-xs font-medium text-stone-800 transition-colors hover:border-stone-400 hover:bg-stone-50"
                >
                  <span className="text-[10px] uppercase tracking-wider text-stone-400">
                    {asset.token_position === 0
                      ? "Base"
                      : asset.token_position === 1
                        ? "Quote"
                        : "Token"}
                  </span>
                  <span>{asset.symbol ?? asset.name ?? "Unknown"}</span>
                </Link>
              ))}
            </div>
          )}
        </div>

        <Badge variant={freshness.isStale ? "warning" : "positive"} className="w-fit py-1">
          <Clock className="h-3 w-3" aria-hidden="true" />
          {snap
            ? freshness.isStale
              ? `Historical Snapshot · ${freshness.ageLabel}`
              : `Observed ${freshness.ageLabel}`
            : "No Pool Snapshot"}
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
          <p className="leading-relaxed">
            {freshness.isStale
              ? `Pool snapshot exceeds ${STALE_THRESHOLD_MINUTES}-minute SLA — values reflect persisted GeckoTerminal observations, not live on-chain quotes.`
              : "Pool-level observations are within freshness SLA."}
          </p>
        </div>
        {snap && (
          <div className="shrink-0 font-mono text-[11px] sm:text-right">
            <div>Observed: {formatUtcTimestamp(snap.observed_at)}</div>
            <div className="text-[10px] opacity-75">Source: {snap.source}</div>
          </div>
        )}
      </div>

      {/* KPI Cards */}
      <section aria-label="Pool snapshot metrics" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-medium text-stone-500">
              Pool Base / Quote Price
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-1">
            <div className="font-mono text-2xl font-semibold text-stone-900 tabular-nums">
              {snap?.pool_base_price_usd ? (
                formatUsdPrice(snap.pool_base_price_usd)
              ) : (
                <UnavailableValue />
              )}
            </div>
            <p className="text-[11px] text-stone-500">
              {baseAsset?.symbol ?? "Base"} · Quote ({quoteAsset?.symbol ?? "Quote"}):{" "}
              {snap?.pool_quote_price_usd ? formatUsdPrice(snap.pool_quote_price_usd) : "—"}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-medium text-stone-500">Pool Liquidity</CardTitle>
          </CardHeader>
          <CardContent className="space-y-1">
            <div className="font-mono text-2xl font-semibold text-stone-900 tabular-nums">
              {snap?.pool_liquidity_usd ? (
                formatUsdCompact(snap.pool_liquidity_usd)
              ) : (
                <UnavailableValue />
              )}
            </div>
            <p className="text-[11px] text-stone-500">
              Locked:{" "}
              {snap?.locked_liquidity_pct
                ? formatFeePercent(snap.locked_liquidity_pct)
                : "Unavailable"}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-medium text-stone-500">
              Pool Volume (24h / 1h)
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-1">
            <div className="font-mono text-2xl font-semibold text-stone-900 tabular-nums">
              {snap?.pool_volume_24h_usd ? (
                formatUsdCompact(snap.pool_volume_24h_usd)
              ) : (
                <UnavailableValue />
              )}
            </div>
            <p className="text-[11px] text-stone-500">
              1h: {snap?.pool_volume_1h_usd ? formatUsdCompact(snap.pool_volume_1h_usd) : "—"} ·
              24h chg: {change24h.text}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-medium text-stone-500">
              24h Buy / Sell Activity
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-1">
            <div className="font-mono text-2xl font-semibold tabular-nums">
              {snap && (snap.buys_24h !== null || snap.sells_24h !== null) ? (
                <>
                  <span className="text-teal-800">{formatInteger(snap.buys_24h)}</span>
                  <span className="mx-1.5 text-stone-300">/</span>
                  <span className="text-red-800">{formatInteger(snap.sells_24h)}</span>
                </>
              ) : (
                <UnavailableValue />
              )}
            </div>
            <p className="text-[11px] text-stone-500">
              Unique traders (24h):{" "}
              {snap?.unique_traders_24h !== null && snap?.unique_traders_24h !== undefined
                ? formatInteger(snap.unique_traders_24h)
                : "Unavailable"}
            </p>
          </CardContent>
        </Card>
      </section>

      {/* Pool OHLCV Chart */}
      <Card>
        <CardHeader className="flex flex-col gap-3 border-b border-stone-100 sm:flex-row sm:items-center sm:justify-between">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <CardTitle>Pool OHLCV Price &amp; Volume</CardTitle>
              <Badge variant="outline" className="font-mono text-[10px]">
                POOL-SPECIFIC · GECKOTERMINAL
              </Badge>
            </div>
            <CardDescription>
              Historical pool candlesticks and USD volume. Reflects this specific DEX pool only.
            </CardDescription>
          </div>
          <div className="inline-flex w-fit rounded-md border border-stone-200 bg-stone-50 p-0.5">
            {(["minute", "hour", "day"] as OhlcvTimeframe[]).map((tf) => (
              <button
                key={tf}
                type="button"
                onClick={() => setTimeframe(tf)}
                className={`rounded px-2.5 py-1 text-xs font-medium capitalize transition-colors ${
                  timeframe === tf
                    ? "bg-stone-900 text-stone-50"
                    : "text-stone-600 hover:text-stone-900"
                }`}
              >
                {tf}
              </button>
            ))}
          </div>
        </CardHeader>
        <CardContent className="pt-4">
          {ohlcvLoading ? (
            <Skeleton className="h-[340px] w-full" />
          ) : ohlcvError ? (
            <ErrorState title="Unable to load pool OHLCV" message={ohlcvError} />
          ) : !ohlcv || ohlcv.items.length === 0 ? (
            <EmptyState
              title={`No ${timeframe} candles available`}
              description={`No persisted ${timeframe} OHLCV candles exist for this pool yet. Switch to "hour" to inspect available hourly history.`}
            />
          ) : (
            <PoolOhlcvChart candles={ohlcv.items} height={340} />
          )}
        </CardContent>
        <CardFooter className="justify-between text-[11px] text-stone-500">
          <span>
            {ohlcv && ohlcv.items.length > 0
              ? `Showing ${ohlcv.items.length} of ${ohlcv.pagination.total} persisted ${timeframe} candles`
              : "No candles rendered"}
          </span>
          <span>TradingView Lightweight Charts</span>
        </CardFooter>
      </Card>

      {/* Recent Pool Trades */}
      <Card>
        <CardHeader className="flex flex-col gap-3 border-b border-stone-100 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle>Recent Pool Trades</CardTitle>
            <CardDescription>
              Persisted swap tape ordered newest-first from GeckoTerminal.
            </CardDescription>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="inline-flex rounded-md border border-stone-200 bg-stone-50 p-0.5">
              {(["all", "buy", "sell"] as const).map((k) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => {
                    setTradeKind(k);
                    setTradesOffset(0);
                  }}
                  className={`rounded px-2.5 py-1 text-xs font-medium capitalize transition-colors ${
                    tradeKind === k
                      ? "bg-stone-900 text-stone-50"
                      : "text-stone-600 hover:text-stone-900"
                  }`}
                >
                  {k}
                </button>
              ))}
            </div>

            <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-stone-200 bg-white px-2.5 py-1 text-xs text-stone-700">
              <input
                type="checkbox"
                checked={anomalousOnly}
                onChange={(e) => {
                  setAnomalousOnly(e.target.checked);
                  setTradesOffset(0);
                }}
                className="rounded border-stone-300"
              />
              Anomalous only
            </label>
          </div>
        </CardHeader>

        <CardContent className="p-0">
          {tradesLoading ? (
            <div className="space-y-3 p-5">
              <Skeleton className="h-9 w-full" />
              <Skeleton className="h-9 w-full" />
              <Skeleton className="h-9 w-full" />
            </div>
          ) : !trades || trades.items.length === 0 ? (
            <div className="p-5">
              <EmptyState
                title="No matching trades"
                description={
                  anomalousOnly
                    ? "No trades in this pool are currently flagged as anomalous."
                    : "No persisted trades match the current filters."
                }
              />
            </div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Traded (UTC)</TableHead>
                  <TableHead>Side</TableHead>
                  <TableHead className="text-right">Volume (USD)</TableHead>
                  <TableHead className="text-right">From Amount</TableHead>
                  <TableHead className="text-right">To Amount</TableHead>
                  <TableHead className="text-right">Transaction</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {trades.items.map((trade) => (
                  <TableRow key={trade.id}>
                    <TableCell className="font-mono text-xs text-stone-700">
                      {formatUtcTimestamp(trade.traded_at)}
                    </TableCell>
                    <TableCell>
                      <div className="flex items-center gap-1.5">
                        <Badge
                          variant={
                            trade.kind === "buy"
                              ? "positive"
                              : trade.kind === "sell"
                                ? "negative"
                                : "secondary"
                          }
                          className="uppercase"
                        >
                          {trade.kind}
                        </Badge>
                        {trade.is_anomalous && (
                          <Badge variant="warning" className="text-[10px]">
                            Anomalous
                          </Badge>
                        )}
                      </div>
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs font-medium text-stone-900 tabular-nums">
                      {trade.pool_volume_usd ? (
                        formatUsdCompact(trade.pool_volume_usd)
                      ) : (
                        <UnavailableValue />
                      )}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs text-stone-700 tabular-nums">
                      {trade.from_token_amount ? (
                        formatTokenQuantity(trade.from_token_amount)
                      ) : (
                        <UnavailableValue />
                      )}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs text-stone-700 tabular-nums">
                      {trade.to_token_amount ? (
                        formatTokenQuantity(trade.to_token_amount)
                      ) : (
                        <UnavailableValue />
                      )}
                    </TableCell>
                    <TableCell className="text-right">
                      <CopyableAddress address={trade.tx_hash} label="transaction hash" />
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
        {trades && (
          <PaginationBar
            pagination={trades.pagination}
            onPageChange={(nextOffset) => setTradesOffset(nextOffset)}
            disabled={tradesLoading}
          />
        )}
      </Card>
    </div>
  );
}
