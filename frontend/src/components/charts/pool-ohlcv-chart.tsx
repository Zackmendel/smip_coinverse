"use client";

import * as React from "react";
import {
  CandlestickSeries,
  ColorType,
  HistogramSeries,
  createChart,
  type CandlestickData,
  type HistogramData,
  type UTCTimestamp,
} from "lightweight-charts";
import { useTheme } from "@/components/theme/theme-provider";
import { parseDecimalNumber } from "@/lib/format";
import type { OhlcvCandle } from "@/types/api";

function resolveCandlePriceFormat(
  candles: CandlestickData<UTCTimestamp>[]
): { type: "price"; precision: number; minMove: number } {
  const positives = candles.map((c) => c.close).filter((p) => p > 0);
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
 * Editorial-styled TradingView Lightweight Charts candlestick + volume chart.
 *
 * Strictly renders persisted pool OHLCV candles from `GET /api/v1/pools/{address}/ohlcv`.
 * Sorts ascending by `open_time` and deduplicates timestamps as required by Lightweight Charts.
 * Never fabricates missing intervals.
 */
export function PoolOhlcvChart({
  candles,
  height = 320,
}: {
  candles: OhlcvCandle[];
  height?: number;
}) {
  const containerRef = React.useRef<HTMLDivElement | null>(null);
  const { theme } = useTheme();
  const isDark = theme === "dark";

  const seriesData = React.useMemo(() => {
    const byTime = new Map<
      number,
      { candle: CandlestickData<UTCTimestamp>; volume: HistogramData<UTCTimestamp> }
    >();

    for (const row of candles) {
      const ms = Date.parse(row.open_time);
      const open = parseDecimalNumber(row.open);
      const high = parseDecimalNumber(row.high);
      const low = parseDecimalNumber(row.low);
      const close = parseDecimalNumber(row.close);
      const vol = parseDecimalNumber(row.pool_volume_usd);
      if (
        !Number.isFinite(ms) ||
        open === null ||
        high === null ||
        low === null ||
        close === null ||
        high < low
      ) {
        continue;
      }
      const time = Math.floor(ms / 1000) as UTCTimestamp;
      const isUp = close >= open;
      byTime.set(time, {
        candle: { time, open, high, low, close },
        volume: {
          time,
          value: vol ?? 0,
          color: isUp ? "rgba(15, 118, 110, 0.28)" : "rgba(185, 28, 28, 0.25)",
        },
      });
    }

    const sorted = Array.from(byTime.entries()).sort((a, b) => a[0] - b[0]);
    const candleList = sorted.map(([, v]) => v.candle);
    return {
      candles: candleList,
      volumes: sorted.map(([, v]) => v.volume),
      priceFormat: resolveCandlePriceFormat(candleList),
    };
  }, [candles]);

  React.useEffect(() => {
    const container = containerRef.current;
    if (!container || seriesData.candles.length === 0) return;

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

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: isDark ? "#45B880" : "#0F766E",
      downColor: isDark ? "#E56356" : "#B91C1C",
      borderUpColor: isDark ? "#45B880" : "#0F766E",
      borderDownColor: isDark ? "#E56356" : "#B91C1C",
      wickUpColor: isDark ? "#45B880" : "#0F766E",
      wickDownColor: isDark ? "#E56356" : "#B91C1C",
      priceFormat: seriesData.priceFormat,
    });
    candleSeries.setData(seriesData.candles);

    const volumeSeries = chart.addSeries(HistogramSeries, {
      priceFormat: { type: "volume" },
      priceScaleId: "",
    });
    volumeSeries.priceScale().applyOptions({
      scaleMargins: { top: 0.78, bottom: 0 },
    });
    volumeSeries.setData(seriesData.volumes);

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

  if (seriesData.candles.length === 0) {
    return (
      <div
        className="flex w-full items-center justify-center rounded-md border border-stone-200/80 bg-[var(--editorial-surface)] px-4 text-center text-xs text-stone-500"
        style={{ height }}
      >
        No valid OHLCV candles available to plot.
      </div>
    );
  }

  return (
    <div
      ref={containerRef}
      className="w-full overflow-hidden rounded-md border border-stone-200/80 bg-[var(--editorial-surface)]"
      style={{ height }}
      aria-label="Pool-specific OHLCV price and volume chart"
    />
  );
}
