"use client";

import * as React from "react";
import { AlertTriangle, RefreshCw } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError, fetchLatestSentiment } from "@/lib/api";
import {
  UNAVAILABLE_LABEL,
  formatDecimalFixed,
  formatRatioPercent,
  formatUtcTimestamp,
} from "@/lib/format";
import type { BadgeVariant } from "@/lib/report-helpers";
import type {
  EditorialSectionStatus,
  MarketSentimentLatestResponse,
  SentimentClassification,
  SentimentConfidence,
} from "@/types/api";

function getStatusBadge(status: EditorialSectionStatus): {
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

function getClassificationMeta(classification: SentimentClassification | null): {
  label: string;
  variant: BadgeVariant;
} {
  switch (classification) {
    case "bullish":
      return { label: "Bullish", variant: "positive" };
    case "moderately_bullish":
      return { label: "Moderately Bullish", variant: "positive" };
    case "neutral":
      return { label: "Neutral", variant: "secondary" };
    case "moderately_bearish":
      return { label: "Moderately Bearish", variant: "warning" };
    case "bearish":
      return { label: "Bearish", variant: "negative" };
    default:
      return { label: "Insufficient Data", variant: "muted" };
  }
}

function getConfidenceLabel(confidence: SentimentConfidence): {
  label: string;
  variant: BadgeVariant;
} {
  switch (confidence) {
    case "high":
      return { label: "High (tracked universe)", variant: "positive" };
    case "medium":
      return { label: "Medium", variant: "secondary" };
    case "low":
      return { label: "Low", variant: "warning" };
  }
}

export function MarketSentimentCard({ refreshKey = 0 }: { refreshKey?: number }) {
  const [data, setData] = React.useState<MarketSentimentLatestResponse | null>(null);
  const [loading, setLoading] = React.useState<boolean>(true);
  const [error, setError] = React.useState<string | null>(null);
  const [retryTick, setRetryTick] = React.useState<number>(0);

  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function load() {
      try {
        const res = await fetchLatestSentiment({ signal: controller.signal });
        if (!active) return;
        setData(res);
        setError(null);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setError(
          err instanceof ApiError ? err.message : "Unable to load market sentiment snapshot."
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

  const statusMeta = data
    ? getStatusBadge(data.section_status)
    : error
      ? getStatusBadge("unavailable")
      : null;
  const snap = data?.snapshot ?? null;
  const isInsufficient = snap?.status === "insufficient_data" || snap?.composite_score === null;
  const classMeta = getClassificationMeta(snap?.classification ?? null);
  const confMeta = snap ? getConfidenceLabel(snap.confidence) : null;

  return (
    <Card className="bg-white" aria-labelledby="market-sentiment-heading">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-start justify-between gap-2 border-b border-stone-200/80 pb-3">
          <div className="space-y-0.5">
            <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-stone-500">
              Composite Market Assessment
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <h2
                id="market-sentiment-heading"
                className="font-serif text-lg font-medium tracking-tight text-stone-900 sm:text-xl"
              >
                Market Sentiment
              </h2>
              {statusMeta && (
                <Badge variant={statusMeta.variant} className="text-[10px]">
                  {statusMeta.label}
                </Badge>
              )}
            </div>
          </div>
          {data?.as_of && (
            <span className="font-mono text-[10px] text-stone-500">
              {formatUtcTimestamp(data.as_of)}
            </span>
          )}
        </div>
      </CardHeader>

      <CardContent className="space-y-3 pt-1">
        {loading && !data ? (
          <div className="space-y-2.5" aria-busy="true" aria-label="Loading market sentiment">
            <Skeleton className="h-10 w-36" />
            <Skeleton className="h-4 w-full" />
            <Skeleton className="h-4 w-5/6" />
          </div>
        ) : error ? (
          <div
            role="status"
            className="flex items-start justify-between gap-3 rounded-md border border-rose-200/80 bg-rose-50/60 px-3 py-2.5 text-xs text-rose-900"
          >
            <div className="space-y-0.5">
              <p className="font-medium">Market sentiment unavailable</p>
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
        ) : !data || !snap ? (
          <div
            role="status"
            className="rounded-md border border-dashed border-stone-200 bg-stone-50/70 px-3.5 py-3 text-xs text-stone-600"
          >
            <p className="font-medium text-stone-800">
              {data?.status_reason ?? "No deterministic market sentiment snapshot is available yet."}
            </p>
            {data?.coverage_note && (
              <p className="mt-1 text-[11px] text-stone-500">{data.coverage_note}</p>
            )}
          </div>
        ) : (
          <>
            {(data.is_stale || data.section_status === "stale" || isInsufficient) &&
              data.status_reason && (
                <div
                  role="status"
                  className="flex items-start gap-2 rounded-md border border-amber-200/80 bg-amber-50/70 px-3 py-2 text-[11px] text-amber-900"
                >
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                  <span>{data.status_reason}</span>
                </div>
              )}

            {/* Primary Score & Classification */}
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <div className="flex items-baseline gap-1.5 tabular-nums">
                <span
                  className="font-mono text-2xl font-semibold tracking-tight text-stone-950"
                  title={
                    snap.composite_score !== null
                      ? `Exact API value: ${snap.composite_score}`
                      : "Composite score unavailable"
                  }
                >
                  {isInsufficient
                    ? UNAVAILABLE_LABEL
                    : formatDecimalFixed(snap.composite_score, 2)}
                </span>
                {!isInsufficient && (
                  <span className="font-mono text-xs text-stone-500">/ 100</span>
                )}
              </div>
              <Badge variant={classMeta.variant} className="text-[11px]">
                {classMeta.label}
              </Badge>
            </div>

            {/* Distinct Confidence & Pillar Completeness readouts */}
            <dl className="grid grid-cols-2 gap-2.5 pt-1 text-xs">
              <div className="rounded-md border border-stone-200/80 bg-stone-50/60 px-2.5 py-2">
                <dt className="text-[10px] font-semibold uppercase tracking-wider text-stone-500">
                  Confidence
                </dt>
                <dd className="mt-1">
                  {confMeta && (
                    <Badge variant={confMeta.variant} className="text-[10px]">
                      {confMeta.label}
                    </Badge>
                  )}
                </dd>
              </div>
              <div className="rounded-md border border-stone-200/80 bg-stone-50/60 px-2.5 py-2">
                <dt className="text-[10px] font-semibold uppercase tracking-wider text-stone-500">
                  Pillar Completeness
                </dt>
                <dd
                  className="mt-1 font-mono text-sm font-semibold text-stone-900 tabular-nums"
                  title={`Exact API value: ${snap.pillar_completeness}`}
                >
                  {formatRatioPercent(snap.pillar_completeness, 0)}
                </dd>
              </div>
            </dl>

            {/* Coverage & Limitations Disclosures */}
            <div className="space-y-1.5 border-t border-stone-100 pt-2.5 text-[11px] text-stone-600">
              <p>
                <span className="font-semibold text-stone-700">Tracked Coverage: </span>
                {snap.coverage_metadata?.coverage_disclosure ??
                  data.coverage_note ??
                  "Computed within SMIP's tracked Solana universe (is_exhaustive=False)."}
              </p>
              <p className="font-mono text-[10px] text-stone-500">
                Methodology: {snap.methodology_version} · Freshness SLA:{" "}
                {data.freshness_sla_minutes}m
              </p>
              <p className="text-[10px] italic text-stone-500">
                Descriptive summary of observed conditions within SMIP&apos;s tracked universe only;
                not a forecast or trading signal. Social sentiment remains deferred.
              </p>
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}
