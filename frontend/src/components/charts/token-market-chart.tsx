"use client";

import * as React from "react";
import {
  AreaSeries,
  ColorType,
  HistogramSeries,
  createChart,
  type AreaData,
  type HistogramData,
  type UTCTimestamp,
} from "lightweight-charts";
import { useTheme } from "@/components/theme/theme-provider";
import { parseDecimalNumber } from "@/lib/format";
import type { TokenMarketSnapshot } from "@/types/api";

function resolvePriceFormat(prices: number[]): { type: "price"; precision: number; minMove: number } {
  const positives = prices.filter((p) => p > 0);
  if (positives.length === 0) {
    return { type: "price", precision: 2, minMove: 0.01 };
  }
  const minPrice = Math.min(...positives);
  if (minPrice < 0.0001) return { type: "price", precision: 8, minMove: 0.00000001 };
  if (minPrice < 0.01) return { type: "price", precision: 6, minMove: 0.000001 };
  if (minPrice < 1) return { type: "price", precision: 4, minMove: 0.0001 };
  return { type: "price", precision: 2, minMove: 0.01 };
}

/**
 * Editorial-styled TradingView Lightweight Charts area + volume chart for
 * aggregated token market snapshots (`GET /api/v1/assets/{mint}/market`).
 *
 * Strictly separate from pool-specific DEX OHLCV candles.
 * Converts Decimal strings to numbers only at the presentation boundary,
 * sorts ascending by `observed_at`, and deduplicates UTC timestamps.
 */
export function TokenMarketChart({
  snapshots,
  height = 280,
}: {
  snapshots: TokenMarketSnapshot[];
  height?: number;
}) {
  const containerRef = React.useRef<HTMLDivElement | null>(null);
  const { theme } = useTheme();
  const isDark = theme === "dark";

  const seriesData = React.useMemo(() => {
    const byTime = new Map<
      number,
      { price: AreaData<UTCTimestamp>; volume: HistogramData<UTCTimestamp> | null }
    >();

    for (const row of snapshots) {
      const ms = Date.parse(row.observed_at);
      const price = parseDecimalNumber(row.aggregated_price_usd);
      if (!Number.isFinite(ms) || price === null) {
        continue;
      }
      const time = Math.floor(ms / 1000) as UTCTimestamp;
      const vol = parseDecimalNumber(row.aggregated_volume_24h_usd);
      byTime.set(time, {
        price: { time, value: price },
        volume:
          vol !== null
            ? {
                time,
                value: vol,
                color: isDark ? "rgba(168, 161, 148, 0.22)" : "rgba(120, 113, 108, 0.22)",
              }
            : null,
      });
    }

    const sorted = Array.from(byTime.entries()).sort((a, b) => a[0] - b[0]);
    const prices = sorted.map(([, v]) => v.price);
    const volumes = sorted
      .map(([, v]) => v.volume)
      .filter((v): v is HistogramData<UTCTimestamp> => v !== null);
    return {
      prices,
      volumes,
      priceFormat: resolvePriceFormat(prices.map((p) => p.value)),
    };
  }, [snapshots, isDark]);

  React.useEffect(() => {
    const container = containerRef.current;
    if (!container || seriesData.prices.length === 0) return;

    const chart = createChart(container, {
      width: container.clientWidth || 600,
      height,
      layout: {
        background: { type: ColorType.Solid, color: isDark ? "#1C1A17" : "#FFFFFF" },
        textColor: isDark ? "#A8A194" : "#57534E",
        fontFamily: "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace",
        fontSize: 11,
      },
      grid: {
        vertLines: { color: isDark ? "#2A2722" : "#F5F5F4" },
        horzLines: { color: isDark ? "#3A3630" : "#E7E5E4" },
      },
      crosshair: {
        vertLine: { color: isDark ? "#78716C" : "#A8A29E", width: 1, style: 2 },
        horzLine: { color: isDark ? "#78716C" : "#A8A29E", width: 1, style: 2 },
      },
      rightPriceScale: {
        borderColor: isDark ? "#3A3630" : "#E7E5E4",
      },
      timeScale: {
        borderColor: isDark ? "#3A3630" : "#E7E5E4",
        timeVisible: true,
        secondsVisible: false,
      },
    });

    const priceSeries = chart.addSeries(AreaSeries, {
      lineColor: isDark ? "#45B880" : "#0F766E",
      topColor: isDark ? "rgba(69, 184, 128, 0.28)" : "rgba(15, 118, 110, 0.22)",
      bottomColor: isDark ? "rgba(69, 184, 128, 0.02)" : "rgba(15, 118, 110, 0.02)",
      lineWidth: 2,
      priceFormat: seriesData.priceFormat,
    });
    priceSeries.setData(seriesData.prices);

    if (seriesData.volumes.length > 0) {
      const volumeSeries = chart.addSeries(HistogramSeries, {
        priceFormat: { type: "volume" },
        priceScaleId: "",
      });
      volumeSeries.priceScale().applyOptions({
        scaleMargins: { top: 0.8, bottom: 0 },
      });
      volumeSeries.setData(seriesData.volumes);
    }

    chart.timeScale().fitContent();

    const resizeObserver = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (entry && entry.contentRect.width > 0) {
        chart.applyOptions({ width: Math.floor(entry.contentRect.width) });
      }
    });
    resizeObserver.observe(container);

    return () => {
      resizeObserver.disconnect();
      chart.remove();
    };
  }, [seriesData, height, isDark]);

  if (seriesData.prices.length === 0) {
    return (
      <div
        className="flex w-full items-center justify-center rounded-md border border-stone-200/80 bg-[var(--editorial-surface)] px-4 text-center text-xs text-stone-500"
        style={{ height }}
      >
        No valid numeric price observations available to plot.
      </div>
    );
  }

  return (
    <div
      ref={containerRef}
      className="w-full overflow-hidden rounded-md border border-stone-200/80 bg-[var(--editorial-surface)]"
      style={{ height }}
      aria-label="Aggregated token market price and 24h volume chart"
    />
  );
}
