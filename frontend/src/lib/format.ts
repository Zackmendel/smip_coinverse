/**
 * Display formatting utilities for SMIP financial figures and UTC timestamps.
 *
 * Rules:
 * - Missing values (`null` / `undefined` / unparseable) NEVER display as 0.
 *   They return `null` from parsers or `"—"` from formatters so unavailable data
 *   is unmistakably distinct from zero.
 * - All dates are displayed explicitly in UTC.
 */

export const UNAVAILABLE_LABEL = "—";

/** Snapshot age SLA matching SMIP's backend monitoring threshold (60 minutes). */
export const STALE_THRESHOLD_MINUTES = 60;

export function parseDecimalNumber(value: string | null | undefined): number | null {
  if (value === null || value === undefined) return null;
  const trimmed = value.trim();
  if (trimmed.length === 0) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}

export function formatUsdPrice(value: string | null | undefined): string {
  const num = parseDecimalNumber(value);
  if (num === null) return UNAVAILABLE_LABEL;
  const abs = Math.abs(num);
  let maxFractionDigits = 2;
  if (abs > 0 && abs < 0.01) {
    maxFractionDigits = 6;
  } else if (abs >= 0.01 && abs < 2) {
    maxFractionDigits = 4;
  }
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: maxFractionDigits,
  }).format(num);
}

export function formatUsdCompact(value: string | number | null | undefined): string {
  const num = typeof value === "number" ? (Number.isFinite(value) ? value : null) : parseDecimalNumber(value);
  if (num === null) return UNAVAILABLE_LABEL;
  const abs = Math.abs(num);
  if (abs >= 1_000_000_000) {
    return `$${(num / 1_000_000_000).toFixed(2)}B`;
  }
  if (abs >= 1_000_000) {
    return `$${(num / 1_000_000).toFixed(2)}M`;
  }
  if (abs >= 1_000) {
    return `$${(num / 1_000).toFixed(2)}K`;
  }
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(num);
}

export interface FormattedPercent {
  text: string;
  direction: "up" | "down" | "flat" | "unavailable";
}

export function formatPercentChange(value: string | null | undefined): FormattedPercent {
  const num = parseDecimalNumber(value);
  if (num === null) {
    return { text: UNAVAILABLE_LABEL, direction: "unavailable" };
  }
  if (Math.abs(num) < 0.005) {
    return { text: "0.00%", direction: "flat" };
  }
  const sign = num > 0 ? "+" : "";
  return {
    text: `${sign}${num.toFixed(2)}%`,
    direction: num > 0 ? "up" : "down",
  };
}

export function formatFeePercent(value: string | null | undefined): string {
  const num = parseDecimalNumber(value);
  if (num === null) return UNAVAILABLE_LABEL;
  return `${num.toFixed(2)}%`;
}

export function formatDecimalFixed(
  value: string | null | undefined,
  fractionDigits = 2
): string {
  const num = parseDecimalNumber(value);
  if (num === null) return UNAVAILABLE_LABEL;
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: fractionDigits,
    maximumFractionDigits: fractionDigits,
  }).format(num);
}

export function formatRatioPercent(
  value: string | null | undefined,
  fractionDigits = 1
): string {
  const num = parseDecimalNumber(value);
  if (num === null) return UNAVAILABLE_LABEL;
  return `${(num * 100).toFixed(fractionDigits)}%`;
}

export function formatInteger(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return UNAVAILABLE_LABEL;
  }
  return new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 }).format(value);
}

export function truncateAddress(address: string, prefix = 4, suffix = 4): string {
  if (address.length <= prefix + suffix + 3) return address;
  return `${address.slice(0, prefix)}…${address.slice(-suffix)}`;
}

export function formatUtcTimestamp(iso: string | null | undefined): string {
  if (!iso) return UNAVAILABLE_LABEL;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return UNAVAILABLE_LABEL;
  const year = date.getUTCFullYear();
  const month = String(date.getUTCMonth() + 1).padStart(2, "0");
  const day = String(date.getUTCDate()).padStart(2, "0");
  const hours = String(date.getUTCHours()).padStart(2, "0");
  const minutes = String(date.getUTCMinutes()).padStart(2, "0");
  return `${year}-${month}-${day} ${hours}:${minutes} UTC`;
}

export interface FreshnessSummary {
  ageLabel: string;
  ageMinutes: number | null;
  isStale: boolean;
}

export function evaluateFreshness(
  iso: string | null | undefined,
  now: Date = new Date()
): FreshnessSummary {
  if (!iso) {
    return { ageLabel: "No observations", ageMinutes: null, isStale: true };
  }
  const observed = new Date(iso);
  if (Number.isNaN(observed.getTime())) {
    return { ageLabel: "Invalid timestamp", ageMinutes: null, isStale: true };
  }
  const diffMs = Math.max(0, now.getTime() - observed.getTime());
  const ageMinutes = diffMs / 60_000;
  const isStale = ageMinutes > STALE_THRESHOLD_MINUTES;

  if (ageMinutes < 1) {
    return { ageLabel: "<1m ago", ageMinutes, isStale };
  }
  if (ageMinutes < 60) {
    return { ageLabel: `${Math.round(ageMinutes)}m ago`, ageMinutes, isStale };
  }
  const hours = Math.floor(ageMinutes / 60);
  const remMinutes = Math.round(ageMinutes % 60);
  if (hours < 48) {
    return { ageLabel: `${hours}h ${remMinutes}m ago`, ageMinutes, isStale };
  }
  const days = Math.floor(hours / 24);
  const remHours = hours % 24;
  return { ageLabel: `${days}d ${remHours}h ago`, ageMinutes, isStale };
}

export function sumAvailableDecimals(
  values: Array<string | null | undefined>
): { total: number | null; populatedCount: number; totalCount: number } {
  let sum = 0;
  let populatedCount = 0;
  for (const val of values) {
    const parsed = parseDecimalNumber(val);
    if (parsed !== null) {
      sum += parsed;
      populatedCount += 1;
    }
  }
  return {
    total: populatedCount > 0 ? sum : null,
    populatedCount,
    totalCount: values.length,
  };
}

export function formatTokenQuantity(value: string | null | undefined): string {
  const num = parseDecimalNumber(value);
  if (num === null) return UNAVAILABLE_LABEL;
  const abs = Math.abs(num);
  if (abs >= 1_000_000_000) return `${(num / 1_000_000_000).toFixed(2)}B`;
  if (abs >= 1_000_000) return `${(num / 1_000_000).toFixed(2)}M`;
  if (abs >= 1_000) {
    return new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 }).format(num);
  }
  if (abs > 0 && abs < 0.01) {
    return new Intl.NumberFormat("en-US", { maximumFractionDigits: 6 }).format(num);
  }
  return new Intl.NumberFormat("en-US", { maximumFractionDigits: 4 }).format(num);
}

export function isSafeHttpUrl(url: string | null | undefined): boolean {
  if (!url) return false;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:";
  } catch {
    return false;
  }
}
