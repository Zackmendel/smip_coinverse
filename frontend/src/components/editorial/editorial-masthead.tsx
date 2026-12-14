"use client";

import Link from "next/link";
import { RefreshCw } from "lucide-react";
import { UnavailableValue } from "@/components/shared/state-views";
import {
  formatDecimalFixed,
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

function formatShortEditionDate(isoTimestamp: string): string {
  const dt = new Date(isoTimestamp);
  if (Number.isNaN(dt.getTime())) return "EDITION DATE N/A";
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    timeZone: "UTC",
  })
    .format(dt)
    .toUpperCase();
}

function readNetworkTelemetry(onchainSection: EditorialSectionEnvelope<Record<string, unknown>>): {
  epoch: number | null;
  totalTps: string | null;
  epochProgressPct: string | null;
  isStale: boolean;
} {
  const raw = onchainSection.data;
  if (!raw || typeof raw !== "object") {
    return { epoch: null, totalTps: null, epochProgressPct: null, isStale: false };
  }
  const net = (raw as { network?: Record<string, unknown> | null }).network;
  if (!net || typeof net !== "object") {
    return { epoch: null, totalTps: null, epochProgressPct: null, isStale: false };
  }
  const metrics = net.metrics_json as
    | {
        throughput?: { total_tps?: string | null };
        epoch_telemetry?: { epoch?: number | null; epoch_progress_pct?: string | null };
      }
    | undefined;
  return {
    epoch: metrics?.epoch_telemetry?.epoch ?? null,
    totalTps: metrics?.throughput?.total_tps ?? null,
    epochProgressPct: metrics?.epoch_telemetry?.epoch_progress_pct ?? null,
    isStale: Boolean(net.is_stale) || onchainSection.section_status === "stale",
  };
}

export function EditorialMasthead({
  asOf,
  editionLabel,
  coverageNote,
  snapshot,
  onchainActivity,
  refreshing,
  onRefresh,
}: {
  asOf: string;
  editionLabel: string;
  coverageNote: string | null;
  snapshot: EditorialSectionEnvelope<EditorialCompactMarketSnapshotData>;
  onchainActivity: EditorialSectionEnvelope<Record<string, unknown>>;
  refreshing: boolean;
  onRefresh: () => void;
}) {
  const snapData = snapshot.data;
  const solDelta = formatPercentChange(snapData?.sol_price_change_24h_pct);
  const netTelemetry = readNetworkTelemetry(onchainActivity);

  return (
    <header className="space-y-0">
      {/* Iconic 3-Part Broadsheet Masthead Grid */}
      <div className="grid grid-cols-1 items-center gap-3 border-b-2 border-[#141413] pb-3.5 md:grid-cols-12">
        {/* Left Box: Real Solana RPC Telemetry (never fabricated) */}
        <div className="border border-[#141413] bg-[#EAE3D2]/45 p-2.5 font-mono text-[11px] leading-snug tabular-nums md:col-span-3">
          <div className="font-semibold uppercase tracking-wider text-[#141413]">
            Solana RPC Telemetry
          </div>
          {netTelemetry.epoch !== null || netTelemetry.totalTps !== null ? (
            <>
              <div className="mt-0.5 text-[#4A4740]">
                EPOCH {netTelemetry.epoch ?? "—"}{" "}
                {netTelemetry.totalTps ? (
                  <>
                    · TPS:{" "}
                    <span className="font-semibold text-[#141413]">
                      {formatDecimalFixed(netTelemetry.totalTps, 0)}
                    </span>
                  </>
                ) : null}
              </div>
              <div className="text-[#4A4740]">
                STATUS:{" "}
                <span
                  className={
                    netTelemetry.isStale
                      ? "font-semibold text-amber-800"
                      : "font-semibold text-[#185A3B]"
                  }
                >
                  {netTelemetry.isStale ? "STALE SNAPSHOT" : "VERIFIED RPC"}
                </span>
              </div>
            </>
          ) : (
            <div className="mt-0.5 text-[#4A4740]">RPC telemetry snapshot pending</div>
          )}
        </div>

        {/* Center Broadsheet Titleplate */}
        <div className="py-1 text-center md:col-span-6">
          <div className="mb-1 font-mono text-[10px] uppercase tracking-[0.22em] text-[#4A4740]">
            Solana Market Intelligence Platform · Evidence-Only Desk
          </div>
          <h1 className="font-display text-4xl font-black uppercase leading-none tracking-tight text-[#141413] sm:text-5xl lg:text-[3.35rem]">
            The SMIP Dispatch
          </h1>
          <p className="mt-1.5 font-serif text-[14px] italic text-[#4A4740]">
            Deterministic On-Chain Liquidity Surveillance &amp; Verified Ecosystem Reporting
          </p>
        </div>

        {/* Right Box: Inverted Solid-Ink Edition Plate */}
        <div className="border border-[#141413] bg-[#141413] p-2.5 text-left font-mono text-[11px] leading-snug text-[#F4F0E6] tabular-nums md:col-span-3 md:text-right">
          <div className="font-semibold uppercase tracking-wider">
            {formatShortEditionDate(asOf)}
          </div>
          <div className="mt-0.5 uppercase text-[#F4F0E6]/90">{editionLabel}</div>
          <div className="text-[10px] text-[#F4F0E6]/75">
            ASSEMBLED {formatUtcTimestamp(asOf)}
          </div>
        </div>
      </div>

      {/* Sharp-Bordered Print Section Navigation Bar */}
      <nav
        aria-label="Edition sections"
        className="flex flex-wrap items-center justify-between gap-2 border-b border-[#141413] py-2 font-mono text-[11px]"
      >
        <div className="flex flex-wrap items-center gap-1.5">
          <a
            href="#lead-edition"
            className="border border-[#141413] bg-[#141413] px-3 py-1 font-semibold uppercase text-[#F4F0E6] transition-colors hover:bg-[#A62B20] hover:border-[#A62B20]"
          >
            Front Page
          </a>
          <a
            href="#supporting-research"
            className="border border-[#141413] bg-[#F4F0E6] px-3 py-1 font-semibold uppercase text-[#141413] transition-colors hover:bg-[#EAE3D2]"
          >
            Supporting Briefs
          </a>
          <a
            href="#market-dispatches"
            className="border border-[#141413] bg-[#F4F0E6] px-3 py-1 font-semibold uppercase text-[#141413] transition-colors hover:bg-[#EAE3D2]"
          >
            Wire Dispatches
          </a>
          <a
            href="#ecosystem-wire"
            className="border border-[#141413] bg-[#F4F0E6] px-3 py-1 font-semibold uppercase text-[#141413] transition-colors hover:bg-[#EAE3D2]"
          >
            Ecosystem Wire
          </a>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <Link
            href="/reports"
            className="border border-[#A62B20] bg-[#F4F0E6] px-3 py-1 font-semibold uppercase text-[#A62B20] transition-colors hover:bg-[#A62B20] hover:text-[#F4F0E6]"
          >
            Archive →
          </Link>
          <Link
            href="/markets"
            className="border border-[#141413] bg-[#F4F0E6] px-2.5 py-1 font-semibold uppercase text-[#141413] transition-colors hover:bg-[#EAE3D2]"
          >
            Markets
          </Link>
          <button
            type="button"
            onClick={onRefresh}
            disabled={refreshing}
            className="inline-flex items-center gap-1 border border-[#141413] bg-[#EAE3D2]/60 px-2.5 py-1 font-semibold uppercase text-[#141413] transition-colors hover:bg-[#141413] hover:text-[#F4F0E6] disabled:opacity-50"
          >
            <RefreshCw
              className={`h-3 w-3 ${refreshing ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
            Refresh
          </button>
        </div>
      </nav>

      {/* Double-Ruled Timestamped Market Tape (real API data only) */}
      <div className="double-rule-b flex flex-wrap items-center justify-between gap-x-5 gap-y-1.5 bg-[#F4F0E6] px-2 py-1.5 font-mono text-[11px] tabular-nums">
        {snapData ? (
          <>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
              <span className="font-semibold uppercase text-[#A62B20]">
                Market Tape
                {snapshot.as_of ? ` (${formatUtcTimestamp(snapshot.as_of)})` : ""}:
              </span>
              <span>
                <span className="font-semibold text-[#141413]">SOL</span>{" "}
                {snapData.sol_price_usd ? (
                  formatUsdPrice(snapData.sol_price_usd)
                ) : (
                  <UnavailableValue />
                )}
                {snapData.sol_price_change_24h_pct && (
                  <span
                    className={
                      solDelta.direction === "up"
                        ? "ml-1 font-semibold text-[#185A3B]"
                        : solDelta.direction === "down"
                          ? "ml-1 font-semibold text-[#A62B20]"
                          : "ml-1 text-[#4A4740]"
                    }
                  >
                    {solDelta.text}
                  </span>
                )}
              </span>
              <span className="text-[#C9C1B0]" aria-hidden="true">
                |
              </span>
              <span>
                <span className="text-[#4A4740]">SOL 24H VOL</span>{" "}
                <strong className="font-semibold text-[#141413]">
                  {formatUsdCompact(snapData.sol_volume_24h_usd)}
                </strong>
              </span>
              <span className="text-[#C9C1B0]" aria-hidden="true">
                |
              </span>
              <span>
                <span className="text-[#4A4740]">BREADTH</span>{" "}
                <span className="font-semibold text-[#185A3B]">
                  {formatInteger(snapData.breadth_advancing)}▲
                </span>{" "}
                <span className="font-semibold text-[#A62B20]">
                  {formatInteger(snapData.breadth_declining)}▼
                </span>{" "}
                <span className="text-[#4A4740]">
                  / {formatInteger(snapData.tracked_assets_count)}
                </span>
              </span>
              <span className="text-[#C9C1B0]" aria-hidden="true">
                |
              </span>
              <span>
                <span className="text-[#4A4740]">POOLS</span>{" "}
                <strong className="font-semibold text-[#141413]">
                  {formatInteger(snapData.monitored_pools_count)}
                </strong>{" "}
                <span className="text-[#4A4740]">
                  ({formatInteger(snapData.eligible_pools_count)} eligible)
                </span>
              </span>
            </div>
            {snapshot.section_status === "stale" && (
              <span className="font-semibold uppercase text-amber-800">Stale Tape</span>
            )}
          </>
        ) : (
          <span className="text-[#4A4740]">
            {snapshot.status_reason ?? "Market tape observations are currently unavailable."}
          </span>
        )}
      </div>

      {coverageNote && (
        <p className="pt-2 font-mono text-[10px] leading-relaxed text-[#4A4740]">{coverageNote}</p>
      )}
    </header>
  );
}
