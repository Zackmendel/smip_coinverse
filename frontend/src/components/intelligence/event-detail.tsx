"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowLeft, ArrowRight, Clock } from "lucide-react";
import { ErrorState, UnavailableValue } from "@/components/shared/state-views";
import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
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
  fetchAssets,
  fetchIntelligenceEventDetail,
  fetchPools,
} from "@/lib/api";
import { formatUtcTimestamp } from "@/lib/format";
import type { AssetSummary, IntelligenceEvent, PoolSummary } from "@/types/api";

export function IntelligenceEventDetail({ eventId }: { eventId: string }) {
  const [event, setEvent] = React.useState<IntelligenceEvent | null>(null);
  const [linkedAsset, setLinkedAsset] = React.useState<AssetSummary | null>(null);
  const [linkedPool, setLinkedPool] = React.useState<PoolSummary | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function load() {
      try {
        const [ev, assetsRes, poolsRes] = await Promise.all([
          fetchIntelligenceEventDetail(eventId, { signal: controller.signal }),
          fetchAssets({ limit: 100, offset: 0, signal: controller.signal }),
          fetchPools({ limit: 100, offset: 0, signal: controller.signal }),
        ]);
        if (!active) return;
        setEvent(ev);
        setLinkedAsset(
          ev.asset_id ? (assetsRes.items.find((a) => a.id === ev.asset_id) ?? null) : null
        );
        setLinkedPool(
          ev.pool_id ? (poolsRes.items.find((p) => p.id === ev.pool_id) ?? null) : null
        );
        setError(null);
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setError(
          err instanceof ApiError
            ? err.status === 404
              ? `Intelligence event ${eventId} was not found.`
              : err.message
            : "An unexpected error occurred while loading the intelligence event."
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
  }, [eventId]);

  if (loading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-5 w-40" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-56 w-full" />
      </div>
    );
  }

  if (error || !event) {
    return (
      <div className="space-y-4">
        <Link
          href="/intelligence"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-stone-600 hover:text-stone-900"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Back to Intelligence Feed
        </Link>
        <ErrorState
          title="Intelligence Event Unavailable"
          message={error ?? "Event could not be loaded."}
        />
      </div>
    );
  }

  const metricEntries = Object.entries(event.metrics_json ?? {});

  return (
    <div className="space-y-6">
      <Link
        href="/intelligence"
        className="inline-flex items-center gap-1.5 text-xs font-medium text-stone-600 hover:text-stone-900"
      >
        <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
        Intelligence Feed
      </Link>

      <div className="space-y-2 border-b border-stone-200/90 pb-5">
        <div className="flex flex-wrap items-center gap-2">
          <Badge
            variant={
              event.severity === "critical"
                ? "negative"
                : event.severity === "warning"
                  ? "warning"
                  : "secondary"
            }
          >
            {event.severity}
          </Badge>
          <Badge variant="outline" className="font-mono text-[11px]">
            {event.event_type}
          </Badge>
          <span className="inline-flex items-center gap-1 font-mono text-[11px] text-stone-500">
            <Clock className="h-3 w-3" aria-hidden="true" />
            Detected: {formatUtcTimestamp(event.detected_at)}
          </span>
        </div>

        <h1 className="font-serif text-2xl font-medium tracking-tight text-stone-900 sm:text-3xl">
          {event.title}
        </h1>
        {event.summary && (
          <p className="max-w-3xl text-sm leading-relaxed text-stone-600">{event.summary}</p>
        )}
      </div>

      {/* Associated Asset & Pool Links */}
      {(linkedAsset || linkedPool) && (
        <div className="grid gap-4 sm:grid-cols-2">
          {linkedAsset && (
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-xs font-medium text-stone-500">
                  Associated Asset
                </CardTitle>
              </CardHeader>
              <CardContent className="flex items-center justify-between gap-2">
                <div>
                  <p className="font-semibold text-stone-900">
                    {linkedAsset.symbol ?? linkedAsset.name}
                  </p>
                  <p className="font-mono text-[11px] text-stone-500">
                    {linkedAsset.mint_address}
                  </p>
                </div>
                <Link
                  href={`/markets/${linkedAsset.mint_address}`}
                  className="inline-flex items-center gap-1 text-xs font-medium text-stone-800 hover:underline"
                >
                  Open Asset
                  <ArrowRight className="h-3 w-3" aria-hidden="true" />
                </Link>
              </CardContent>
            </Card>
          )}
          {linkedPool && (
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-xs font-medium text-stone-500">
                  Associated Liquidity Pool
                </CardTitle>
              </CardHeader>
              <CardContent className="flex items-center justify-between gap-2">
                <div>
                  <p className="font-semibold text-stone-900">
                    {linkedPool.name ?? "Liquidity Pool"}
                  </p>
                  <p className="font-mono text-[11px] text-stone-500">
                    {linkedPool.pool_address}
                  </p>
                </div>
                <Link
                  href={`/markets/pools/${linkedPool.pool_address}`}
                  className="inline-flex items-center gap-1 text-xs font-medium text-stone-800 hover:underline"
                >
                  Open Pool
                  <ArrowRight className="h-3 w-3" aria-hidden="true" />
                </Link>
              </CardContent>
            </Card>
          )}
        </div>
      )}

      {/* Supporting Structured Metrics */}
      <Card>
        <CardHeader className="border-b border-stone-100">
          <CardTitle>Supporting Event Metrics &amp; Provenance</CardTitle>
          <CardDescription>
            Exact structured metrics persisted by the deterministic detector (`metrics_json`).
          </CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead>Field</TableHead>
                <TableHead>Value</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow>
                <TableCell className="font-mono text-xs text-stone-500">source</TableCell>
                <TableCell className="font-mono text-xs text-stone-800">{event.source}</TableCell>
              </TableRow>
              <TableRow>
                <TableCell className="font-mono text-xs text-stone-500">dedupe_key</TableCell>
                <TableCell className="font-mono text-xs text-stone-800">
                  {event.dedupe_key}
                </TableCell>
              </TableRow>
              <TableRow>
                <TableCell className="font-mono text-xs text-stone-500">created_at</TableCell>
                <TableCell className="font-mono text-xs text-stone-800">
                  {formatUtcTimestamp(event.created_at)}
                </TableCell>
              </TableRow>
              {metricEntries.length === 0 ? (
                <TableRow>
                  <TableCell className="font-mono text-xs text-stone-500">metrics_json</TableCell>
                  <TableCell>
                    <UnavailableValue reason="No structured metrics recorded" />
                  </TableCell>
                </TableRow>
              ) : (
                metricEntries.map(([key, val]) => (
                  <TableRow key={key}>
                    <TableCell className="font-mono text-xs text-stone-500">{key}</TableCell>
                    <TableCell className="font-mono text-xs text-stone-900">
                      {val === null || val === undefined ? (
                        <UnavailableValue />
                      ) : typeof val === "object" ? (
                        JSON.stringify(val)
                      ) : (
                        String(val)
                      )}
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </div>
  );
}
