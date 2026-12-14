"use client";

import * as React from "react";
import { AlertTriangle, RefreshCw } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError, fetchLatestOnchainActivity } from "@/lib/api";
import {
  formatDecimalFixed,
  formatFeePercent,
  formatInteger,
  formatPercentChange,
  formatRatioPercent,
  formatUsdCompact,
  formatUtcTimestamp,
} from "@/lib/format";
import type { BadgeVariant } from "@/lib/report-helpers";
import type {
  EditorialSectionStatus,
  OnchainActivityLatestResponse,
  OnchainActivityScopeLatest,
} from "@/types/api";

function getScopeStatusBadge(status: EditorialSectionStatus): {
  label: string;
  variant: BadgeVariant;
} {
  switch (status) {
    case "available":
      return { label: "Live", variant: "positive" };
    case "stale":
      return { label: "Stale", variant: "warning" };
    case "empty":
      return { label: "No Snapshot", variant: "muted" };
    case "unavailable":
      return { label: "Unavailable", variant: "negative" };
    case "not_implemented":
      return { label: "Scheduled", variant: "outline" };
  }
}

function ScopeSubHeader({
  title,
  scope,
}: {
  title: string;
  scope: OnchainActivityScopeLatest;
}) {
  const badge = getScopeStatusBadge(scope.section_status);
  return (
    <div className="flex flex-wrap items-center justify-between gap-1.5">
      <div className="flex items-center gap-1.5">
        <h3 className="text-[11px] font-semibold uppercase tracking-[0.12em] text-stone-700">
          {title}
        </h3>
        <Badge variant={badge.variant} className="text-[10px]">
          {badge.label}
        </Badge>
      </div>
      {scope.as_of && (
        <span className="font-mono text-[10px] text-stone-500">
          {formatUtcTimestamp(scope.as_of)}
        </span>
      )}
    </div>
  );
}

export function OnchainActivityCard({ refreshKey = 0 }: { refreshKey?: number }) {
  const [data, setData] = React.useState<OnchainActivityLatestResponse | null>(null);
  const [loading, setLoading] = React.useState<boolean>(true);
  const [error, setError] = React.useState<string | null>(null);
  const [retryTick, setRetryTick] = React.useState<number>(0);

  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function load() {
      try {
        const res = await fetchLatestOnchainActivity(controller.signal);
        if (!active) return;
        setData(res);
        setError(null);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setError(
          err instanceof ApiError ? err.message : "Unable to load on-chain activity telemetry."
        );
      } finally {
        if (active) setLoading(false);
      }
    }

    void load();
    return () => {
      active = false;
      controller.abort();
    };
  }, [refreshKey, retryTick]);

  const dex = data?.dex_aggregate ?? null;
  const net = data?.network ?? null;
  const dexMetrics = dex?.snapshot?.metrics_json?.dex_aggregate ?? null;
  const trades24h = dex?.snapshot?.metrics_json?.observed_pool_trades?.window_24h ?? null;
  const throughput = net?.snapshot?.metrics_json?.throughput ?? null;
  const epoch = net?.snapshot?.metrics_json?.epoch_telemetry ?? null;
  const liqDelta = formatPercentChange(dexMetrics?.matched_liquidity_change_pct);

  return (
    <Card className="bg-white" aria-labelledby="onchain-activity-heading">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-start justify-between gap-2 border-b border-stone-200/80 pb-3">
          <div className="space-y-0.5">
            <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-stone-500">
              Tracked DEX &amp; Network Telemetry
            </p>
            <h2
              id="onchain-activity-heading"
              className="font-serif text-lg font-medium tracking-tight text-stone-900 sm:text-xl"
            >
              On-Chain Activity
            </h2>
          </div>
          {data?.as_of && (
            <span className="font-mono text-[10px] text-stone-500">
              SLA {data.freshness_sla_minutes}m
            </span>
          )}
        </div>
      </CardHeader>

      <CardContent className="space-y-4 pt-1">
        {loading && !data ? (
          <div className="space-y-3" aria-busy="true" aria-label="Loading on-chain activity">
            <Skeleton className="h-16 w-full" />
            <Skeleton className="h-16 w-full" />
          </div>
        ) : error ? (
          <div
            role="status"
            className="flex items-start justify-between gap-3 rounded-md border border-rose-200/80 bg-rose-50/60 px-3 py-2.5 text-xs text-rose-900"
          >
            <div className="space-y-0.5">
              <p className="font-medium">On-chain activity unavailable</p>
              <p className="text-[11px] text-rose-800">{error}</p>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-7 shrink-0 px-2 text-[11px]"
              onClick={() => {
                setLoading(true);
                setError(null);
                setRetryTick((t) => t + 1);
              }}
            >
              <RefreshCw className="mr-1 h-3 w-3" aria-hidden="true" />
              Retry
            </Button>
          </div>
        ) : data && dex && net ? (
          <>
            {/* 1. Tracked DEX Activity (distinct from Solana network throughput) */}
            <section className="space-y-2.5" aria-label="Tracked DEX Activity">
              <ScopeSubHeader title="DEX Activity (Tracked Pools)" scope={dex} />

              {dex.status_reason && (
                <div
                  role="status"
                  className={
                    dex.section_status === "stale"
                      ? "flex items-start gap-2 rounded-md border border-amber-200/80 bg-amber-50/70 px-2.5 py-2 text-[11px] text-amber-900"
                      : "rounded-md border border-dashed border-stone-200 bg-stone-50/70 px-2.5 py-2 text-[11px] text-stone-600"
                  }
                >
                  {dex.section_status === "stale" && (
                    <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                  )}
                  <span>{dex.status_reason}</span>
                </div>
              )}

              {dex.snapshot && dexMetrics && (
                <dl className="grid grid-cols-2 gap-2 text-xs">
                  <div className="rounded-md border border-stone-200/80 bg-stone-50/60 px-2.5 py-2">
                    <dt className="text-[10px] font-semibold uppercase tracking-wider text-stone-500">
                      24h DEX Volume
                    </dt>
                    <dd
                      className="mt-0.5 font-mono text-sm font-semibold text-stone-950 tabular-nums"
                      title={
                        dexMetrics.total_volume_24h_usd
                          ? `Exact API value: $${dexMetrics.total_volume_24h_usd}`
                          : undefined
                      }
                    >
                      {formatUsdCompact(dexMetrics.total_volume_24h_usd)}
                    </dd>
                    <p className="font-mono text-[10px] text-stone-500">
                      1h: {formatUsdCompact(dexMetrics.total_volume_1h_usd)}
                    </p>
                  </div>

                  <div className="rounded-md border border-stone-200/80 bg-stone-50/60 px-2.5 py-2">
                    <dt className="text-[10px] font-semibold uppercase tracking-wider text-stone-500">
                      Two-Sided Liquidity
                    </dt>
                    <dd
                      className="mt-0.5 font-mono text-sm font-semibold text-stone-950 tabular-nums"
                      title={
                        dexMetrics.total_two_sided_liquidity_usd
                          ? `Exact API value: $${dexMetrics.total_two_sided_liquidity_usd}`
                          : undefined
                      }
                    >
                      {formatUsdCompact(dexMetrics.total_two_sided_liquidity_usd)}
                    </dd>
                    <p className="font-mono text-[10px] text-stone-500">
                      Matched 24h: {liqDelta.text}
                    </p>
                  </div>

                  <div className="rounded-md border border-stone-200/80 bg-stone-50/60 px-2.5 py-2">
                    <dt className="text-[10px] font-semibold uppercase tracking-wider text-stone-500">
                      Buy Tx Share
                    </dt>
                    <dd className="mt-0.5 font-mono text-sm font-semibold text-stone-950 tabular-nums">
                      {formatRatioPercent(dexMetrics.buy_transaction_share, 1)}
                    </dd>
                    <p className="text-[10px] text-stone-500">Tx-count share (not USD flow)</p>
                  </div>

                  <div className="rounded-md border border-stone-200/80 bg-stone-50/60 px-2.5 py-2">
                    <dt className="text-[10px] font-semibold uppercase tracking-wider text-stone-500">
                      Fresh Pools
                    </dt>
                    <dd className="mt-0.5 font-mono text-sm font-semibold text-stone-950 tabular-nums">
                      {formatInteger(dexMetrics.fresh_pools_observed_count)} /{" "}
                      {formatInteger(dexMetrics.active_monitored_eligible_pools_total)}
                    </dd>
                    <p className="text-[10px] text-stone-500">Monitored &amp; eligible subset</p>
                  </div>
                </dl>
              )}

              {trades24h && (
                <p className="font-mono text-[10px] text-stone-600">
                  Deep-detail trades (24h): {formatInteger(trades24h.observed_trade_count)} · SMIP
                  anomalies: {formatInteger(trades24h.smip_anomalous_trade_count)} · Observed tx
                  signers: {formatInteger(trades24h.distinct_observed_tx_signers)} (signers, not
                  unique traders)
                </p>
              )}

              {dex.coverage_note && (
                <p className="text-[11px] text-stone-500">{dex.coverage_note}</p>
              )}
            </section>

            {/* 2. Solana Network Throughput Telemetry (distinct from DEX activity) */}
            <section
              className="space-y-2.5 border-t border-stone-200/80 pt-3.5"
              aria-label="Solana Network Throughput"
            >
              <ScopeSubHeader title="Network Throughput (Solana RPC)" scope={net} />

              {net.status_reason && (
                <div
                  role="status"
                  className={
                    net.section_status === "stale"
                      ? "flex items-start gap-2 rounded-md border border-amber-200/80 bg-amber-50/70 px-2.5 py-2 text-[11px] text-amber-900"
                      : "rounded-md border border-dashed border-stone-200 bg-stone-50/70 px-2.5 py-2 text-[11px] text-stone-600"
                  }
                >
                  {net.section_status === "stale" && (
                    <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                  )}
                  <span>{net.status_reason}</span>
                </div>
              )}

              {net.snapshot && (
                <dl className="grid grid-cols-2 gap-2 text-xs">
                  <div className="rounded-md border border-stone-200/80 bg-stone-50/60 px-2.5 py-2">
                    <dt className="text-[10px] font-semibold uppercase tracking-wider text-stone-500">
                      Total TPS
                    </dt>
                    <dd
                      className="mt-0.5 font-mono text-sm font-semibold text-stone-950 tabular-nums"
                      title={
                        throughput?.total_tps
                          ? `Exact API value: ${throughput.total_tps}`
                          : "Total TPS unavailable"
                      }
                    >
                      {formatDecimalFixed(throughput?.total_tps, 2)}
                    </dd>
                    <p className="text-[10px] text-stone-500">Incl. consensus votes</p>
                  </div>

                  <div className="rounded-md border border-stone-200/80 bg-stone-50/60 px-2.5 py-2">
                    <dt className="text-[10px] font-semibold uppercase tracking-wider text-stone-500">
                      Sample Window
                    </dt>
                    <dd className="mt-0.5 font-mono text-sm font-semibold text-stone-950 tabular-nums">
                      {formatInteger(throughput?.sample_count)} samples
                    </dd>
                    <p className="font-mono text-[10px] text-stone-500">
                      {formatInteger(throughput?.total_sample_period_secs)}s total duration
                    </p>
                  </div>

                  <div className="col-span-2 flex flex-wrap items-center justify-between gap-2 rounded-md border border-stone-200/80 bg-stone-50/60 px-2.5 py-2">
                    <dt className="text-[10px] font-semibold uppercase tracking-wider text-stone-500">
                      Current Epoch Telemetry
                    </dt>
                    <dd className="font-mono text-xs font-medium text-stone-900 tabular-nums">
                      Epoch {formatInteger(epoch?.epoch)} ·{" "}
                      {formatFeePercent(epoch?.epoch_progress_pct)} complete
                    </dd>
                  </div>
                </dl>
              )}

              {net.coverage_note && (
                <p className="text-[11px] text-stone-500">{net.coverage_note}</p>
              )}
            </section>

            {/* Deferred Metrics Disclosure supplied verbatim by API */}
            <div className="rounded-md border border-stone-200/70 bg-[#F7F6F2] px-3 py-2 text-[10px] leading-relaxed text-stone-600">
              <span className="font-semibold uppercase tracking-wider text-stone-700">
                Scope &amp; Deferred Metrics:{" "}
              </span>
              {data.deferred_metrics_note}
            </div>
          </>
        ) : null}
      </CardContent>
    </Card>
  );
}
