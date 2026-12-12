"use client";

import * as React from "react";
import { BarChart3, LayoutDashboard } from "lucide-react";
import { MarketsDirectory } from "@/components/markets/markets-directory";
import { MarketOverview } from "@/components/overview/market-overview";

type MarketsTab = "overview" | "explorer";

export function MarketsHub() {
  const [activeTab, setActiveTab] = React.useState<MarketsTab>("overview");

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-stone-200/90 pb-3">
        <div className="inline-flex rounded-md border border-stone-300 bg-stone-100/80 p-0.5 text-xs">
          <button
            type="button"
            onClick={() => setActiveTab("overview")}
            className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 font-medium transition-colors ${
              activeTab === "overview"
                ? "bg-stone-900 text-stone-50"
                : "text-stone-700 hover:text-stone-950"
            }`}
          >
            <LayoutDashboard className="h-3.5 w-3.5" aria-hidden="true" />
            Market Overview
          </button>
          <button
            type="button"
            onClick={() => setActiveTab("explorer")}
            className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 font-medium transition-colors ${
              activeTab === "explorer"
                ? "bg-stone-900 text-stone-50"
                : "text-stone-700 hover:text-stone-950"
            }`}
          >
            <BarChart3 className="h-3.5 w-3.5" aria-hidden="true" />
            Tokens &amp; Pools Explorer
          </button>
        </div>
        <p className="text-[11px] text-stone-500">
          Original Solana market overview dashboard &amp; searchable token/pool directory.
        </p>
      </div>

      {activeTab === "overview" ? <MarketOverview /> : <MarketsDirectory />}
    </div>
  );
}
