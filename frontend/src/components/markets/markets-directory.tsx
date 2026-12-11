"use client";

import * as React from "react";
import Link from "next/link";
import {
  ArrowRight,
  Clock,
  Info,
  RefreshCw,
  Search,
  TrendingDown,
  TrendingUp,
  X,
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
import { PaginationBar } from "@/components/shared/pagination-bar";
import {
  CopyableAddress,
  EmptyState,
  ErrorState,
  UnavailableValue,
} from "@/components/shared/state-views";
import { ApiError, fetchAssets, fetchPools } from "@/lib/api";
import {
  evaluateFreshness,
  formatFeePercent,
  formatInteger,
  formatPercentChange,
  formatUsdCompact,
  formatUsdPrice,
  formatUtcTimestamp,
} from "@/lib/format";
import type { AssetSummary, PaginatedResponse, PoolSummary } from "@/types/api";

const WSOL_MINT = "So11111111111111111111111111111111111111112";
const PAGE_SIZE = 25;

function ChangeCell({ value }: { value: string | null | undefined }) {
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

export function MarketsDirectory() {
  const [searchInput, setSearchInput] = React.useState("");
  const [debouncedQuery, setDebouncedQuery] = React.useState("");
  const [offset, setOffset] = React.useState(0);
  const [refreshTick, setRefreshTick] = React.useState(0);

  const [assetsPage, setAssetsPage] = React.useState<PaginatedResponse<AssetSummary> | null>(null);
  const [poolsPage, setPoolsPage] = React.useState<PaginatedResponse<PoolSummary> | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [refreshing, setRefreshing] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(searchInput.trim());
      setOffset(0);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function load() {
      try {
        const [assetsRes, poolsRes] = await Promise.all([
          fetchAssets({
            q: debouncedQuery || undefined,
            limit: PAGE_SIZE,
            offset,
            signal: controller.signal,
          }),
          fetchPools({ limit: 50, offset: 0, signal: controller.signal }),
        ]);
        if (!active) return;
        setAssetsPage(assetsRes);
        setPoolsPage(poolsRes);
        setError(null);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setError(
          err instanceof ApiError
            ? err.message
            : "An unexpected error occurred while loading markets."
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
  }, [debouncedQuery, offset, refreshTick]);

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

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col justify-between gap-4 border-b border-stone-200/90 pb-5 sm:flex-row sm:items-end">
        <div className="space-y-1.5">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-stone-500">
            Token &amp; Pool Intelligence
          </p>
          <h1 className="font-serif text-2xl font-medium tracking-tight text-stone-900 sm:text-3xl">
            Markets
          </h1>
          <p className="max-w-2xl text-xs leading-relaxed text-stone-600 sm:text-sm">
            Inspect tracked Solana assets and DEX liquidity pools. Select any asset or pool to view
            recorded snapshots, OHLCV price history, and recent swap activity.
          </p>
        </div>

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

      {/* Honest Coverage Notice */}
      <div className="flex items-start gap-2.5 rounded-lg border border-stone-200/90 bg-white px-4 py-3 text-xs text-stone-700">
        <Info className="mt-0.5 h-4 w-4 shrink-0 text-stone-500" aria-hidden="true" />
        <p className="leading-relaxed">
          <span className="font-medium text-stone-900">Curated watchlist scope:</span> SMIP
          currently tracks{" "}
          <span className="font-mono font-medium">
            {assetsPage ? assetsPage.pagination.total : "—"}
          </span>{" "}
          matching Solana {assetsPage?.pagination.total === 1 ? "asset" : "assets"} and{" "}
          <span className="font-mono font-medium">
            {poolsPage ? poolsPage.pagination.total : "—"}
          </span>{" "}
          tracked DEX {poolsPage?.pagination.total === 1 ? "pool" : "pools"}. This directory does
          not represent the entire Solana token universe.
        </p>
      </div>

      {error && !loading && (
        <ErrorState
          title="Unable to load markets"
          message={error}
          onRetry={handleRetry}
        />
      )}

      {/* Tracked Assets Card */}
      <Card>
        <CardHeader className="flex flex-col gap-3 border-b border-stone-100 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle>Tracked Solana Assets</CardTitle>
            <CardDescription>
              Aggregated token market snapshots sourced from CoinGecko.
            </CardDescription>
          </div>
          <div className="relative w-full sm:w-72">
            <Search
              className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-stone-400"
              aria-hidden="true"
            />
            <input
              type="search"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Search symbol, name, or mint…"
              aria-label="Search tracked assets by symbol, name, or mint address"
              className="h-8 w-full rounded-md border border-stone-300 bg-white pl-8 pr-8 text-xs text-stone-900 placeholder:text-stone-400 focus:border-stone-500 focus:outline-none focus:ring-1 focus:ring-stone-400"
            />
            {searchInput && (
              <button
                type="button"
                aria-label="Clear search"
                onClick={() => setSearchInput("")}
                className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-0.5 text-stone-400 hover:text-stone-700"
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            )}
          </div>
        </CardHeader>

        <CardContent className="p-0">
          {loading ? (
            <div className="space-y-3 p-5">
              <Skeleton className="h-10 w-full" />
              <Skeleton className="h-10 w-full" />
            </div>
          ) : !assetsPage || assetsPage.items.length === 0 ? (
            <div className="p-5">
              <EmptyState
                title={debouncedQuery ? "No matching assets" : "No tracked assets available"}
                description={
                  debouncedQuery
                    ? `No tracked assets matched "${debouncedQuery}". Try a symbol (SOL, USDC), name, or Solana mint address.`
                    : "Seed the watchlist and run market ingestion to populate tracked assets."
                }
              />
            </div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Asset</TableHead>
                  <TableHead className="text-right">Recorded Price</TableHead>
                  <TableHead className="text-right">24h Change</TableHead>
                  <TableHead className="text-right">24h Volume</TableHead>
                  <TableHead className="text-right">Market Cap</TableHead>
                  <TableHead className="text-right">Source &amp; Observed (UTC)</TableHead>
                  <TableHead className="text-right">Detail</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {assetsPage.items.map((asset) => {
                  const snap = asset.latest_market_snapshot;
                  const freshness = evaluateFreshness(snap?.observed_at);
                  const isWsol = asset.mint_address === WSOL_MINT;
                  return (
                    <TableRow key={asset.id}>
                      <TableCell>
                        <div className="flex flex-col gap-0.5">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Link
                              href={`/markets/${asset.mint_address}`}
                              className="font-semibold text-stone-900 underline-offset-4 hover:underline"
                            >
                              {asset.symbol ?? "Unknown"}
                            </Link>
                            {asset.name && (
                              <span className="text-xs text-stone-500">{asset.name}</span>
                            )}
                            {isWsol && (
                              <Badge variant="outline" className="text-[10px]">
                                WSOL Mint
                              </Badge>
                            )}
                          </div>
                          <CopyableAddress address={asset.mint_address} label="mint address" />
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
                        <ChangeCell value={snap?.price_change_24h_pct} />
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
                            <span className="inline-flex items-center gap-1 text-[11px] text-stone-400">
                              <Clock className="h-3 w-3" aria-hidden="true" />
                              {snap.source} · {freshness.ageLabel}
                            </span>
                          </div>
                        ) : (
                          <UnavailableValue reason="No market snapshot recorded" />
                        )}
                      </TableCell>
                      <TableCell className="text-right">
                        <Link
                          href={`/markets/${asset.mint_address}`}
                          className="inline-flex items-center gap-1 text-xs font-medium text-stone-800 hover:text-stone-950"
                        >
                          Inspect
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
        {assetsPage && (
          <PaginationBar
            pagination={assetsPage.pagination}
            onPageChange={(nextOffset) => setOffset(nextOffset)}
            disabled={loading || refreshing}
          />
        )}
      </Card>

      {/* Tracked DEX Liquidity Pools Card */}
      <Card>
        <CardHeader className="flex flex-col gap-1 border-b border-stone-100 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle>Tracked DEX Liquidity Pools</CardTitle>
            <CardDescription>
              Pool-specific liquidity, pricing, OHLCV history, and swap tape sourced from
              GeckoTerminal.
            </CardDescription>
          </div>
          <Badge variant="outline" className="w-fit font-mono text-[10px]">
            POOL-LEVEL DATA
          </Badge>
        </CardHeader>
        <CardContent className="p-0">
          {loading ? (
            <div className="space-y-3 p-5">
              <Skeleton className="h-10 w-full" />
            </div>
          ) : !poolsPage || poolsPage.items.length === 0 ? (
            <div className="p-5">
              <EmptyState
                title="No liquidity pools tracked"
                description="Run pool ingestion to populate Solana DEX pool snapshots."
              />
            </div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Pool</TableHead>
                  <TableHead className="text-right">Base / Quote USD</TableHead>
                  <TableHead className="text-right">Liquidity</TableHead>
                  <TableHead className="text-right">24h Volume</TableHead>
                  <TableHead className="text-right">Buys / Sells (24h)</TableHead>
                  <TableHead className="text-right">Observed (UTC)</TableHead>
                  <TableHead className="text-right">Inspector</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {poolsPage.items.map((pool) => {
                  const snap = pool.latest_snapshot;
                  const freshness = evaluateFreshness(snap?.observed_at);
                  return (
                    <TableRow key={pool.id}>
                      <TableCell>
                        <div className="flex flex-col gap-0.5">
                          <div className="flex flex-wrap items-center gap-1.5">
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
                              {snap.pool_base_price_usd
                                ? formatUsdPrice(snap.pool_base_price_usd)
                                : "—"}
                            </span>
                            <span className="text-[11px] text-stone-400">
                              Quote:{" "}
                              {snap.pool_quote_price_usd
                                ? formatUsdPrice(snap.pool_quote_price_usd)
                                : "—"}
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
                          formatUsdCompact(snap.pool_volume_24h_usd)
                        ) : (
                          <UnavailableValue />
                        )}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs tabular-nums">
                        {snap && (snap.buys_24h !== null || snap.sells_24h !== null) ? (
                          <span>
                            <span className="text-teal-800">{formatInteger(snap.buys_24h)}</span>
                            <span className="mx-1 text-stone-400">/</span>
                            <span className="text-red-800">{formatInteger(snap.sells_24h)}</span>
                          </span>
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
                          <UnavailableValue />
                        )}
                      </TableCell>
                      <TableCell className="text-right">
                        <Link
                          href={`/markets/pools/${pool.pool_address}`}
                          className="inline-flex items-center gap-1 text-xs font-medium text-stone-800 hover:text-stone-950"
                        >
                          Pool &amp; OHLCV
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
        <CardFooter className="text-[11px] leading-relaxed text-stone-500">
          Pool-specific metrics reflect individual DEX venues and are kept separate from aggregated
          CoinGecko token market snapshots.
        </CardFooter>
      </Card>
    </div>
  );
}
