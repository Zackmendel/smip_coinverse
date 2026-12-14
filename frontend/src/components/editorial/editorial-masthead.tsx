"use client";

import Link from "next/link";
import { ArrowRight, RefreshCw } from "lucide-react";
import { UnavailableValue } from "@/components/shared/state-views";
import { Button } from "@/components/ui/button";
import {
  formatInteger,
  formatPercentChange,
  formatUsdCompact,
  formatUsdPrice,
  formatUtcTimestamp,
} from "@/lib/format";
import type {
  EditorialCompactMarketSnapshotData,
  EditorialSectionEnvelope,
} from "@/types/api";

function formatEditionDateline(isoTimestamp: string): string {
  const dt = new Date(isoTimestamp);
  if (Number.isNaN(dt.getTime())) return "EDITION DATE UNAVAILABLE";
  return new Intl.DateTimeFormat("en-GB", {
    weekday: "long",
    day: "numeric",
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  })
    .format(dt)
    .toUpperCase();
}

export function EditorialMasthead({
  asOf,
  coverageNote,
  snapshot,
  refreshing,
  onRefresh,
}: {
  asOf: string;
  coverageNote: string | null;
  snapshot: EditorialSectionEnvelope<EditorialCompactMarketSnapshotData>;
  refreshing: boolean;
  onRefresh: () => void;
}) {
  const snapData = snapshot.data;
  const solDelta = formatPercentChange(snapData?.sol_price_change_24h_pct);

  return (
    <header className="space-y-4">
      {/* Top Dateline Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-y border-stone-300 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-stone-600">
        <span className="font-semibold text-[#9B1C1C]">
          Solana Mainnet · Evidence-Backed Edition
        </span>
        <span className="font-semibold text-stone-900">{formatEditionDateline(asOf)}</span>
        <div className="flex items-center gap-3">
          <span className="normal-case tracking-normal text-stone-500">
            Assembled {formatUtcTimestamp(asOf)}
          </span>
          <Button
            variant="ghost"
            size="sm"
            onClick={onRefresh}
            disabled={refreshing}
            className="h-6 px-2 font-mono text-[10px] uppercase tracking-wider text-stone-700 hover:bg-stone-200/70 hover:text-stone-950"
          >
            <RefreshCw
              className={`mr-1 h-3 w-3 ${refreshing ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
            Refresh
          </Button>
        </div>
      </div>

      {/* Broadsheet Titleplate */}
      <div className="py-2 text-center sm:py-3">
        <p className="font-mono text-[10px] font-semibold uppercase tracking-[0.26em] text-[#9B1C1C]">
          SMIP · Solana Market Intelligence Platform
        </p>
        <h1 className="mt-1.5 font-serif text-4xl font-semibold tracking-tight text-stone-950 sm:text-5xl lg:text-[3.5rem] lg:leading-[1.05]">
          The SMIP Dispatch
        </h1>
        <p className="mx-auto mt-2 max-w-2xl font-serif text-sm italic text-stone-600 sm:text-base">
          Deterministic Solana market surveillance, liquidity intelligence, and validated
          PostgreSQL-backed research editions.
        </p>
      </div>

      {/* Double Rule + Newspaper Section Navigation */}
      <div>
        <div className="broadsheet-double-rule" aria-hidden="true" />
        <nav
          aria-label="Edition sections"
          className="flex flex-wrap items-center justify-between gap-x-5 gap-y-2 border-b border-stone-300 py-2.5 text-[11px] font-medium uppercase tracking-[0.12em] text-stone-700"
        >
          <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5">
            <a href="#lead-edition" className="text-[#9B1C1C] hover:underline underline-offset-4">
              Lead Edition
            </a>
            <a href="#supporting-research" className="hover:text-stone-950 hover:underline underline-offset-4">
              Supporting Research
            </a>
            <a href="#market-dispatches" className="hover:text-stone-950 hover:underline underline-offset-4">
              Market Dispatches
            </a>
            <a href="#ecosystem-wire" className="hover:text-stone-950 hover:underline underline-offset-4">
              Ecosystem Wire
            </a>
          </div>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 font-mono text-[10px]">
            <Link
              href="/reports"
              className="inline-flex items-center gap-1 text-stone-800 hover:text-[#9B1C1C] hover:underline underline-offset-4"
            >
              Archive
              <ArrowRight className="h-3 w-3" aria-hidden="true" />
            </Link>
            <Link
              href="/markets"
              className="text-stone-600 hover:text-stone-950 hover:underline underline-offset-4"
            >
              Markets Desk
            </Link>
            <Link
              href="/intelligence"
              className="text-stone-600 hover:text-stone-950 hover:underline underline-offset-4"
            >
              Signals Wire
            </Link>
          </div>
        </nav>
      </div>

      {/* Supported Live Market Context Strip (real API data only; never fabricated) */}
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 border-b border-stone-300/90 bg-[#F3F0E8]/70 px-3.5 py-2 font-mono text-[11px] text-stone-800 tabular-nums">
        {snapData ? (
          <>
            <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5">
              <span>
                <span className="text-[10px] uppercase tracking-wider text-stone-500">SOL </span>
                <strong className="font-semibold text-stone-950">
                  {snapData.sol_price_usd ? (
                    formatUsdPrice(snapData.sol_price_usd)
                  ) : (
                    <UnavailableValue />
                  )}
                </strong>
                {snapData.sol_price_change_24h_pct && (
                  <span
                    className={
                      solDelta.direction === "up"
                        ? "ml-1.5 text-emerald-800"
                        : solDelta.direction === "down"
                          ? "ml-1.5 text-[#9B1C1C]"
                          : "ml-1.5 text-stone-600"
                    }
                  >
                    {solDelta.text}
                  </span>
                )}
              </span>
              <span className="hidden text-stone-300 sm:inline" aria-hidden="true">
                |
              </span>
              <span>
                <span className="text-[10px] uppercase tracking-wider text-stone-500">
                  SOL 24h Vol{" "}
                </span>
                <strong className="font-semibold text-stone-950">
                  {formatUsdCompact(snapData.sol_volume_24h_usd)}
                </strong>
              </span>
              <span className="hidden text-stone-300 md:inline" aria-hidden="true">
                |
              </span>
              <span>
                <span className="text-[10px] uppercase tracking-wider text-stone-500">
                  Breadth{" "}
                </span>
                <span className="text-emerald-800">{formatInteger(snapData.breadth_advancing)}▲</span>{" "}
                <span className="text-[#9B1C1C]">{formatInteger(snapData.breadth_declining)}▼</span>{" "}
                <span className="text-stone-500">
                  / {formatInteger(snapData.tracked_assets_count)} tracked
                </span>
              </span>
              <span className="hidden text-stone-300 lg:inline" aria-hidden="true">
                |
              </span>
              <span>
                <span className="text-[10px] uppercase tracking-wider text-stone-500">
                  Monitored Pools{" "}
                </span>
                <strong className="font-semibold text-stone-950">
                  {formatInteger(snapData.monitored_pools_count)}
                </strong>
                <span className="text-stone-500">
                  {" "}
                  ({formatInteger(snapData.eligible_pools_count)} eligible)
                </span>
              </span>
            </div>
            <div className="flex items-center gap-2 text-[10px] text-stone-500">
              {snapshot.section_status === "stale" && (
                <span className="font-semibold uppercase text-amber-800">Stale Snapshot</span>
              )}
              {snapshot.as_of && <span>{formatUtcTimestamp(snapshot.as_of)}</span>}
            </div>
          </>
        ) : (
          <p className="text-[11px] text-stone-600">
            {snapshot.status_reason ??
              "Aggregated market context strip is currently unavailable."}
          </p>
        )}
      </div>

      {coverageNote && (
        <p className="text-[11px] leading-relaxed text-stone-500">{coverageNote}</p>
      )}
    </header>
  );
}
