"use client";

import * as React from "react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Copy,
  Loader2,
  Lock,
  MessageSquare,
  Radio,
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
  fetchReportDetail,
  fetchTelegramPublishingStatus,
  publishReportToTelegram,
} from "@/lib/api";
import { formatUtcTimestamp } from "@/lib/format";
import { buildDistributionDrafts } from "@/lib/report-helpers";
import type {
  AiReportDetail,
  TelegramDestination,
  TelegramStatusResponse,
} from "@/types/api";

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

function destinationLabel(destination: string): string {
  if (destination === "channel") return "Channel";
  if (destination === "private_chat") return "Private Chat";
  return destination;
}

interface DestinationFeedback {
  loading: boolean;
  error: string | null;
  success: string | null;
}

const INITIAL_FEEDBACK: Record<TelegramDestination, DestinationFeedback> = {
  channel: { loading: false, error: null, success: null },
  private_chat: { loading: false, error: null, success: null },
};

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
  const [feedback, setFeedback] = React.useState<
    Record<TelegramDestination, DestinationFeedback>
  >(INITIAL_FEEDBACK);
  const [publishingBoth, setPublishingBoth] = React.useState(false);
  const [bothSummary, setBothSummary] = React.useState<{
    kind: "success" | "partial" | "error";
    message: string;
  } | null>(null);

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

  const getDestState = (dest: TelegramDestination) => {
    const pubs = telegramPubs.filter((p) => (p.destination || "channel") === dest);
    const published = pubs.some((p) => p.status === "published");
    const pending = pubs.some((p) => p.status === "pending");
    const configured =
      dest === "channel"
        ? Boolean(tgStatus?.channel_configured)
        : Boolean(tgStatus?.private_chat_configured);
    const busy = feedback[dest].loading || publishingBoth;
    const canPublish = isEligible && configured && !published && !pending && !busy;
    return { published, pending, configured, busy, canPublish };
  };

  const channelState = getDestState("channel");
  const privateState = getDestState("private_chat");
  const canPublishBoth = channelState.canPublish && privateState.canPublish;

  const refreshLatestReport = async () => {
    try {
      const latest = await fetchReportDetail(report.id);
      onReportUpdated?.(latest);
    } catch {
      // Non-fatal; individual error banner already displayed.
    }
  };

  const publishSingle = async (dest: TelegramDestination): Promise<boolean> => {
    setBothSummary(null);
    setFeedback((prev) => ({
      ...prev,
      [dest]: { loading: true, error: null, success: null },
    }));

    try {
      const res = await publishReportToTelegram(report.id, dest);
      setFeedback((prev) => ({
        ...prev,
        [dest]: {
          loading: false,
          error: null,
          success: `Delivered to ${destinationLabel(dest)} (${res.publication.external_ref ?? "confirmed"}).`,
        },
      }));
      onReportUpdated?.(res.report);
      return true;
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? err.message
          : `An unexpected error occurred while publishing to ${destinationLabel(dest)}.`;
      setFeedback((prev) => ({
        ...prev,
        [dest]: { loading: false, error: msg, success: null },
      }));
      await refreshLatestReport();
      return false;
    }
  };

  const handlePublishBoth = async () => {
    if (!canPublishBoth) return;
    setPublishingBoth(true);
    setBothSummary(null);

    const channelOk = await publishSingle("channel");
    const privateOk = await publishSingle("private_chat");

    if (channelOk && privateOk) {
      setBothSummary({
        kind: "success",
        message: "Delivered to both Telegram Channel and Telegram Private Chat.",
      });
    } else if (channelOk || privateOk) {
      const succeeded = channelOk ? "Telegram Channel" : "Telegram Private Chat";
      const failed = channelOk ? "Telegram Private Chat" : "Telegram Channel";
      setBothSummary({
        kind: "partial",
        message: `Partial delivery: ${succeeded} succeeded, but ${failed} failed. Review the error below before retrying the failed destination.`,
      });
    } else {
      setBothSummary({
        kind: "error",
        message: "Both Telegram destinations failed. Review each destination's error below.",
      });
    }
    setPublishingBoth(false);
  };

  const renderDestinationCard = (
    dest: TelegramDestination,
    title: string,
    actionLabel: string,
    icon: React.ReactNode
  ) => {
    const st = dest === "channel" ? channelState : privateState;
    const fb = feedback[dest];

    return (
      <div className="flex flex-col justify-between gap-3 rounded-md border border-stone-200 bg-stone-50/40 p-3.5">
        <div className="space-y-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5">
              {icon}
              <h5 className="text-xs font-semibold text-stone-900">{title}</h5>
            </div>
            <div className="flex flex-wrap items-center gap-1">
              {statusLoading ? (
                <Badge variant="muted" className="text-[10px]">
                  Checking…
                </Badge>
              ) : st.configured ? (
                <Badge variant="positive" className="text-[10px]">
                  Configured
                </Badge>
              ) : (
                <Badge variant="warning" className="text-[10px]">
                  Not Configured
                </Badge>
              )}
              {st.published && (
                <Badge variant="default" className="text-[10px]">
                  Published
                </Badge>
              )}
              {st.pending && (
                <Badge variant="warning" className="text-[10px]">
                  Pending
                </Badge>
              )}
            </div>
          </div>

          <p className="text-[11px] leading-relaxed text-stone-500">
            {!statusLoading && !st.configured
              ? !tgStatus?.bot_token_configured
                ? "TELEGRAM_BOT_TOKEN is not configured on the backend."
                : dest === "channel"
                  ? "TELEGRAM_CHANNEL_CHAT_ID is not configured on the backend."
                  : "TELEGRAM_PRIVATE_CHAT_ID is not configured on the backend."
              : st.published
                ? `Already delivered to ${title.toLowerCase()}. Duplicate delivery is blocked.`
                : st.pending
                  ? "A delivery attempt is pending or timed out. Verify destination before retrying."
                  : `Send validated report brief to the configured ${title.toLowerCase()}.`}
          </p>
        </div>

        {fb.error && (
          <div
            role="alert"
            className="flex items-start gap-1.5 rounded border border-red-200 bg-red-50 px-2.5 py-2 text-[11px] text-red-900"
          >
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-red-700" aria-hidden="true" />
            <span>{fb.error}</span>
          </div>
        )}

        {fb.success && (
          <div
            role="status"
            className="flex items-start gap-1.5 rounded border border-teal-200 bg-teal-50 px-2.5 py-2 text-[11px] text-teal-900"
          >
            <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-teal-700" aria-hidden="true" />
            <span>{fb.success}</span>
          </div>
        )}

        <div>
          <Button
            size="sm"
            variant={dest === "channel" ? "default" : "outline"}
            onClick={() => void publishSingle(dest)}
            disabled={!st.canPublish}
            className="w-full"
          >
            {fb.loading ? (
              <>
                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                Sending…
              </>
            ) : st.published ? (
              <>
                <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                Delivered
              </>
            ) : (
              <>
                <Send className="h-3.5 w-3.5" aria-hidden="true" />
                {actionLabel}
              </>
            )}
          </Button>
        </div>
      </div>
    );
  };

  return (
    <Card>
      <CardHeader className="border-b border-stone-100">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle>Distribution &amp; Telegram Publishing</CardTitle>
            <CardDescription>
              Publish independently to Telegram Channel, Telegram Private Chat, or both. X and
              LinkedIn remain manual copy-to-clipboard drafts.
            </CardDescription>
          </div>
          <Badge
            variant={report.status === "published" ? "default" : "positive"}
            className="font-mono text-[10px]"
          >
            {report.status === "published" ? "PUBLISHED" : "APPROVED FOR DISTRIBUTION"}
          </Badge>
        </div>
      </CardHeader>

      <CardContent className="space-y-4 pt-4">
        {/* Telegram Multi-Destination Panel */}
        <div className="space-y-3 rounded-md border border-stone-200 bg-white p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h4 className="text-xs font-semibold text-stone-900">Telegram Destinations</h4>
              <p className="mt-0.5 text-[11px] text-stone-500">
                Each destination is tracked independently in `report_publications`. Destination IDs
                and bot credentials remain backend-only.
              </p>
            </div>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => void handlePublishBoth()}
              disabled={!canPublishBoth}
            >
              {publishingBoth ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                  Publishing to Both…
                </>
              ) : (
                <>
                  <Send className="h-3.5 w-3.5" aria-hidden="true" />
                  Publish to Both
                </>
              )}
            </Button>
          </div>

          {bothSummary && (
            <div
              role={bothSummary.kind === "success" ? "status" : "alert"}
              className={`flex items-start gap-2 rounded-md border px-3 py-2 text-xs ${
                bothSummary.kind === "success"
                  ? "border-teal-200 bg-teal-50 text-teal-900"
                  : bothSummary.kind === "partial"
                    ? "border-amber-200 bg-amber-50 text-amber-950"
                    : "border-red-200 bg-red-50 text-red-900"
              }`}
            >
              {bothSummary.kind === "success" ? (
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-teal-700" aria-hidden="true" />
              ) : (
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" aria-hidden="true" />
              )}
              <span>{bothSummary.message}</span>
            </div>
          )}

          <div className="grid gap-3 sm:grid-cols-2">
            {renderDestinationCard(
              "channel",
              "Telegram Channel",
              "Publish to Channel",
              <Radio className="h-3.5 w-3.5 text-stone-500" aria-hidden="true" />
            )}
            {renderDestinationCard(
              "private_chat",
              "Telegram Private Chat",
              "Send to Private Chat",
              <MessageSquare className="h-3.5 w-3.5 text-stone-500" aria-hidden="true" />
            )}
          </div>

          <pre className="max-h-44 overflow-y-auto whitespace-pre-wrap rounded border border-stone-200/80 bg-stone-50 p-3 font-mono text-[11px] leading-relaxed text-stone-800">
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
                      <TableHead>Destination</TableHead>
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
                          <Badge variant="outline" className="text-[10px]">
                            {destinationLabel(pub.destination || "channel")}
                          </Badge>
                        </TableCell>
                        <TableCell>
                          <Badge
                            variant={publicationBadgeVariant(pub.status)}
                            className="text-[10px]"
                          >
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
