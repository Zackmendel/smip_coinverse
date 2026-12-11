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
