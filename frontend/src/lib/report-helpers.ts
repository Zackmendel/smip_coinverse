/**
 * Presentation helpers for AI research reports, approval status badges,
 * evidence referencing, and deterministic copy-to-clipboard distribution drafts.
 *
 * All distribution drafts are formatted strictly from the persisted report's
 * own validated fields — no metrics, predictions, or claims are invented.
 */

import { formatUtcTimestamp } from "@/lib/format";
import type { AiReportDetail, ReportEvidence } from "@/types/api";

export type BadgeVariant =
  | "default"
  | "secondary"
  | "outline"
  | "positive"
  | "negative"
  | "warning"
  | "muted";

export function getStatusMeta(status: string): { label: string; variant: BadgeVariant } {
  switch (status) {
    case "draft":
      return { label: "Draft", variant: "secondary" };
    case "in_review":
      return { label: "In Review", variant: "warning" };
    case "approved":
      return { label: "Approved", variant: "positive" };
    case "rejected":
      return { label: "Rejected", variant: "negative" };
    case "published":
      return { label: "Published", variant: "default" };
    default:
      return { label: status, variant: "outline" };
  }
}

export function getReportTypeMeta(reportType: string | undefined): {
  label: string;
  tier: "Primary" | "Secondary" | "Legacy";
  variant: BadgeVariant;
} {
  switch (reportType) {
    case "daily_brief":
      return { label: "Daily Brief", tier: "Primary", variant: "default" };
    case "market_update_6h":
      return { label: "6h Market Update", tier: "Primary", variant: "default" };
    case "weekly_review":
      return { label: "Weekly Review", tier: "Primary", variant: "default" };
    case "volume_anomalies":
      return { label: "Volume Anomalies", tier: "Secondary", variant: "secondary" };
    case "liquidity_watch":
      return { label: "Liquidity Watch", tier: "Secondary", variant: "secondary" };
    case "market_movers":
      return { label: "Market Movers", tier: "Secondary", variant: "secondary" };
    case "emerging_tokens":
      return { label: "Emerging Tokens", tier: "Secondary", variant: "secondary" };
    case "price_movement":
      return { label: "Price Movement", tier: "Secondary", variant: "warning" };
    case "onchain_activity":
      return { label: "On-chain Activity", tier: "Secondary", variant: "secondary" };
    case "token_research":
      return { label: "Token Research", tier: "Secondary", variant: "outline" };
    case "legacy_v1":
    default:
      return { label: "Legacy Brief", tier: "Legacy", variant: "muted" };
  }
}

export function getPublicationLifecycleMeta(
  publicationStatus: string | undefined,
  visibility: string | undefined
): { label: string; variant: BadgeVariant } {
  if (publicationStatus === "published" && visibility === "public") {
    return { label: "Published Public", variant: "positive" };
  }
  if (publicationStatus === "withheld") {
    return { label: "Withheld (Validation)", variant: "negative" };
  }
  if (visibility === "private") {
    return { label: "Private Draft", variant: "secondary" };
  }
  return { label: "Internal Draft", variant: "muted" };
}

export function getReportHref(report: { id: string; slug?: string | null }): string {
  const ref = report.slug && report.slug.trim().length > 0 ? report.slug.trim() : report.id;
  return `/reports/${encodeURIComponent(ref)}`;
}

export function getFreshnessMeta(freshness: string | undefined): {
  label: string;
  variant: BadgeVariant;
} {
  if (freshness === "current") {
    return { label: "Current Window", variant: "positive" };
  }
  if (freshness === "historical_stale") {
    return { label: "Historical (Stale)", variant: "warning" };
  }
  return { label: "Freshness Unspecified", variant: "muted" };
}

export function getConfidenceMeta(confidence: string | undefined): {
  label: string;
  variant: BadgeVariant;
} {
  if (confidence === "high") return { label: "High Confidence", variant: "positive" };
  if (confidence === "medium") return { label: "Medium Confidence", variant: "secondary" };
  if (confidence === "low") return { label: "Low Confidence", variant: "warning" };
  return { label: "Confidence Unspecified", variant: "muted" };
}

export function getDecisionMeta(decision: string): { label: string; variant: BadgeVariant } {
  switch (decision) {
    case "approved":
      return { label: "Approved", variant: "positive" };
    case "changes_requested":
      return { label: "Changes Requested", variant: "warning" };
    case "rejected":
      return { label: "Rejected", variant: "negative" };
    default:
      return { label: decision, variant: "outline" };
  }
}

export function getEvidenceTag(evidence: ReportEvidence): string {
  const raw = evidence.evidence_snapshot?.evidence_id;
  if (typeof raw === "string" && raw.trim().length > 0) {
    return raw.trim();
  }
  return `REC-${evidence.id}`;
}

export function isEvidenceCited(evidence: ReportEvidence): boolean | null {
  const raw = evidence.evidence_snapshot?.cited_in_report;
  return typeof raw === "boolean" ? raw : null;
}

/**
 * Deterministically build copy-ready social drafts from an APPROVED report's
 * persisted content. Does not invent numbers or alter factual caveats.
 */
export function buildDistributionDrafts(report: AiReportDetail): {
  xPost: string;
  linkedInPost: string;
  telegramPreview: string;
} {
  const content = report.report_json;
  const title = content.title || report.title;
  const asOf = content.as_of ? formatUtcTimestamp(content.as_of) : formatUtcTimestamp(report.generated_at);
  const freshnessNote =
    content.report_freshness === "historical_stale"
      ? "Note: Based on historical snapshot data (outside live freshness SLA)."
      : `As of ${asOf}.`;
  const summary = (content.executive_summary ?? "").trim();
  const facts = (content.key_observations ?? [])
    .filter((o) => o.classification === "fact")
    .slice(0, 3)
    .map((o) => o.statement.trim());
  const firstLimitation = (content.limitations ?? [])[0]?.trim();

  // X (concise, factual, bounded length)
  const xLines = [
    `SMIP Research | ${title}`,
    "",
    summary.length > 180 ? `${summary.slice(0, 177).trimEnd()}…` : summary,
    "",
    freshnessNote,
    "#Solana #SMIP",
  ].filter((line, idx, arr) => !(line === "" && arr[idx - 1] === ""));
  const xPost = xLines.join("\n");

  // LinkedIn (editorial brief with key measured observations & caveat)
  const liLines = [
    `${title}`,
    `Scope: ${report.scope_type.toUpperCase()} | Data window: ${asOf} | Confidence: ${(content.confidence ?? "unspecified").toUpperCase()}`,
    "",
    summary,
  ];
  if (facts.length > 0) {
    liLines.push("", "Key Measured Observations:");
    for (const f of facts) {
      liLines.push(`• ${f}`);
    }
  }
  if (firstLimitation) {
    liLines.push("", `Scope & Limitations: ${firstLimitation}`);
  }
  liLines.push("", "Prepared via SMIP (Solana Market Intelligence Platform) — evidence-backed, human-reviewed research.");
  const linkedInPost = liLines.join("\n");

  // Telegram preview (structured markdown-friendly brief; publishing backend not yet implemented)
  const tgLines = [
    `*SMIP Research Brief — ${title}*`,
    `Scope: ${report.scope_type} | As of: ${asOf} | Confidence: ${content.confidence ?? "unspecified"}`,
    "",
    summary,
  ];
  if (facts.length > 0) {
    tgLines.push("", "*Key Observations:*");
    for (const f of facts) {
      tgLines.push(`- ${f}`);
    }
  }
  if (firstLimitation) {
    tgLines.push("", `_Caveat: ${firstLimitation}_`);
  }
  const telegramPreview = tgLines.join("\n");

  return { xPost, linkedInPost, telegramPreview };
}
