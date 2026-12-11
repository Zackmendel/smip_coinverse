"use client";

import * as React from "react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Copy,
  Loader2,
  Lock,
  Send,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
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
  fetchTelegramPublishingStatus,
  publishReportToTelegram,
} from "@/lib/api";
import { formatUtcTimestamp } from "@/lib/format";
import { buildDistributionDrafts } from "@/lib/report-helpers";
import type { AiReportDetail, TelegramStatusResponse } from "@/types/api";

function CopyBlock({
  title,
  subtitle,
  text,
  badge,
}: {
  title: string;
  subtitle: string;
  text: string;
  badge: string;
}) {
  const [copied, setCopied] = React.useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard may be unavailable in restricted contexts.
    }
  };

  return (
    <div className="space-y-2 rounded-md border border-stone-200 bg-stone-50/50 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="flex items-center gap-2">
            <h4 className="text-xs font-semibold text-stone-900">{title}</h4>
            <Badge variant="outline" className="text-[10px]">
              {badge}
            </Badge>
          </div>
          <p className="mt-0.5 text-[11px] text-stone-500">{subtitle}</p>
        </div>
        <Button variant="outline" size="sm" onClick={handleCopy}>
          {copied ? (
            <>
              <Check className="h-3.5 w-3.5 text-teal-700" aria-hidden="true" />
              Copied
            </>
          ) : (
            <>
              <Copy className="h-3.5 w-3.5" aria-hidden="true" />
              Copy Text
            </>
          )}
        </Button>
      </div>
      <pre className="max-h-52 overflow-y-auto whitespace-pre-wrap rounded border border-stone-200/80 bg-white p-3 font-mono text-[11px] leading-relaxed text-stone-800">
        {text}
      </pre>
    </div>
  );
}

function publicationBadgeVariant(status: string): "positive" | "warning" | "negative" | "outline" {
  if (status === "published") return "positive";
  if (status === "pending") return "warning";
  if (status === "failed") return "negative";
  return "outline";
}

export function DistributionPrep({
  report,
  onReportUpdated,
}: {
  report: AiReportDetail;
  onReportUpdated?: (updated: AiReportDetail) => void;
}) {
  const isEligible = report.status === "approved" || report.status === "published";
  const [tgStatus, setTgStatus] = React.useState<TelegramStatusResponse | null>(null);
  const [statusLoading, setStatusLoading] = React.useState(isEligible);
  const [publishing, setPublishing] = React.useState(false);
  const [publishError, setPublishError] = React.useState<string | null>(null);
  const [publishSuccess, setPublishSuccess] = React.useState<string | null>(null);

  React.useEffect(() => {
    if (!isEligible) return;
    const controller = new AbortController();
    let active = true;

    async function loadStatus() {
      try {
        const res = await fetchTelegramPublishingStatus(controller.signal);
        if (!active) return;
        setTgStatus(res);
      } catch {
        if (!active) return;
        setTgStatus(null);
      } finally {
        if (active) setStatusLoading(false);
      }
    }

    void loadStatus();
    return () => {
      active = false;
      controller.abort();
    };
  }, [isEligible]);

  if (!isEligible) {
    return (
      <Card>
        <CardHeader>
          <div className="flex items-center gap-2">
            <Lock className="h-4 w-4 text-stone-400" aria-hidden="true" />
            <CardTitle>Distribution Preparation</CardTitle>
          </div>
          <CardDescription>
            {report.status === "rejected"
              ? "Rejected reports are permanently ineligible for publishing or social distribution."
              : "Distribution and Telegram publishing unlock only after a report has been approved in the Review Desk. Human approval remains strictly separate from publishing."}
          </CardDescription>
        </CardHeader>
      </Card>
    );
  }

  const drafts = buildDistributionDrafts(report);
  const publications = report.publications ?? [];
  const telegramPubs = publications.filter((p) => p.channel === "telegram");
  const hasPublishedTelegram = telegramPubs.some((p) => p.status === "published");
  const hasPendingTelegram = telegramPubs.some((p) => p.status === "pending");

  const canPublishTelegram =
    report.status === "approved" &&
    Boolean(tgStatus?.configured) &&
    !hasPublishedTelegram &&
    !hasPendingTelegram &&
    !publishing;

  const handlePublishTelegram = async () => {
    if (!canPublishTelegram) return;
    setPublishing(true);
    setPublishError(null);
    setPublishSuccess(null);

    try {
      const res = await publishReportToTelegram(report.id);
      setPublishSuccess(
        `Published to Telegram (${res.publication.external_ref ?? "confirmed"}).`
      );
      onReportUpdated?.(res.report);
    } catch (err) {
      if (err instanceof ApiError) {
        setPublishError(err.message);
      } else {
        setPublishError("An unexpected error occurred while publishing to Telegram.");
      }
    } finally {
      setPublishing(false);
    }
  };

  return (
    <Card>
      <CardHeader className="border-b border-stone-100">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle>Distribution &amp; Telegram Publishing</CardTitle>
            <CardDescription>
              Telegram is the only direct publishing integration. X and LinkedIn remain manual
              copy-to-clipboard drafts.
            </CardDescription>
          </div>
          <Badge variant={report.status === "published" ? "default" : "positive"} className="font-mono text-[10px]">
            {report.status === "published" ? "PUBLISHED" : "APPROVED FOR DISTRIBUTION"}
          </Badge>
        </div>
      </CardHeader>
      <CardContent className="space-y-4 pt-4">
        {/* Telegram Direct Publishing */}
        <div className="space-y-3 rounded-md border border-stone-200 bg-white p-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <h4 className="text-xs font-semibold text-stone-900">Telegram Channel</h4>
                {statusLoading ? (
                  <Badge variant="muted" className="text-[10px]">
                    Checking configuration…
                  </Badge>
                ) : tgStatus?.configured ? (
                  <Badge variant="positive" className="text-[10px]">
                    Backend Configured
                  </Badge>
                ) : (
                  <Badge variant="warning" className="text-[10px]">
                    Backend Not Configured
                  </Badge>
                )}
                {hasPublishedTelegram && (
                  <Badge variant="default" className="text-[10px]">
                    Delivered
                  </Badge>
                )}
                {hasPendingTelegram && (
                  <Badge variant="warning" className="text-[10px]">
                    Pending Verification
                  </Badge>
                )}
              </div>
              <p className="text-[11px] leading-relaxed text-stone-500">
                {tgStatus && !tgStatus.configured
                  ? !tgStatus.bot_token_configured
                    ? "TELEGRAM_BOT_TOKEN is not configured on the backend."
                    : "TELEGRAM_CHANNEL_CHAT_ID is not configured on the backend."
                  : hasPublishedTelegram
                    ? "This report has already been published to Telegram. Duplicate submissions are blocked."
                    : hasPendingTelegram
                      ? "A Telegram publication attempt is pending or timed out. Verify the channel before taking further action."
                      : "Sends the validated report summary via the backend Telegram Bot API and records delivery in report_publications."}
              </p>
            </div>

            <Button
              size="sm"
              onClick={() => void handlePublishTelegram()}
              disabled={!canPublishTelegram}
              className="shrink-0"
            >
              {publishing ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                  Publishing…
                </>
              ) : hasPublishedTelegram ? (
                <>
                  <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                  Published to Telegram
                </>
              ) : (
                <>
                  <Send className="h-3.5 w-3.5" aria-hidden="true" />
                  Publish to Telegram
                </>
              )}
            </Button>
          </div>

          {publishError && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-900"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red-700" aria-hidden="true" />
              <span>{publishError}</span>
            </div>
          )}

          {publishSuccess && (
            <div
              role="status"
              className="flex items-start gap-2 rounded-md border border-teal-200 bg-teal-50 px-3 py-2 text-xs text-teal-900"
            >
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-teal-700" aria-hidden="true" />
              <span>{publishSuccess}</span>
            </div>
          )}

          <pre className="max-h-48 overflow-y-auto whitespace-pre-wrap rounded border border-stone-200/80 bg-stone-50 p-3 font-mono text-[11px] leading-relaxed text-stone-800">
            {drafts.telegramPreview}
          </pre>

          {/* Publication History */}
          {publications.length > 0 && (
            <div className="pt-2">
              <p className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-stone-500">
                Publication History ({publications.length})
              </p>
              <div className="rounded-md border border-stone-200">
                <Table>
                  <TableHeader>
                    <TableRow className="hover:bg-transparent">
                      <TableHead>Channel</TableHead>
                      <TableHead>Status</TableHead>
                      <TableHead>Reference / Error</TableHead>
                      <TableHead className="text-right">Timestamp (UTC)</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {publications.map((pub) => (
                      <TableRow key={pub.id}>
                        <TableCell className="font-mono text-xs capitalize">
                          {pub.channel}
                        </TableCell>
                        <TableCell>
                          <Badge variant={publicationBadgeVariant(pub.status)} className="text-[10px]">
                            {pub.status}
                          </Badge>
                        </TableCell>
                        <TableCell className="font-mono text-[11px] text-stone-700">
                          {pub.external_ref ?? pub.error_message ?? "—"}
                        </TableCell>
                        <TableCell className="text-right font-mono text-[11px] text-stone-500">
                          {formatUtcTimestamp(pub.published_at ?? pub.created_at)}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            </div>
          )}
        </div>

        {/* Copy-to-clipboard channels (no direct publishing or OAuth) */}
        <CopyBlock
          title="X (Twitter) Post Draft"
          subtitle="Manual copy-to-clipboard only. No X OAuth or direct publishing integration."
          badge="Copy Only"
          text={drafts.xPost}
        />

        <CopyBlock
          title="LinkedIn Research Brief Draft"
          subtitle="Manual copy-to-clipboard only. No LinkedIn OAuth or direct publishing integration."
          badge="Copy Only"
          text={drafts.linkedInPost}
        />
      </CardContent>
    </Card>
  );
}
