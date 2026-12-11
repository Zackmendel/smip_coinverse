"use client";

import * as React from "react";
import { Check, Copy, Lock, Send } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { buildDistributionDrafts } from "@/lib/report-helpers";
import type { AiReportDetail } from "@/types/api";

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

export function DistributionPrep({ report }: { report: AiReportDetail }) {
  const isEligible = report.status === "approved" || report.status === "published";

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
              : "Distribution drafts unlock only after a report has been approved in the Review Desk. Human approval remains strictly separate from publishing."}
          </CardDescription>
        </CardHeader>
      </Card>
    );
  }

  const drafts = buildDistributionDrafts(report);

  return (
    <Card>
      <CardHeader className="border-b border-stone-100">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle>Distribution Preparation</CardTitle>
            <CardDescription>
              Formatted strictly from this approved report&apos;s validated content. Approval does
              not automatically publish to any channel.
            </CardDescription>
          </div>
          <Badge variant="positive" className="font-mono text-[10px]">
            APPROVED FOR DISTRIBUTION PREP
          </Badge>
        </div>
      </CardHeader>
      <CardContent className="space-y-4 pt-4">
        {/* Telegram: planned sole real integration */}
        <div className="space-y-2 rounded-md border border-stone-200 bg-white p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h4 className="text-xs font-semibold text-stone-900">Telegram Channel</h4>
                <Badge variant="warning" className="text-[10px]">
                  Backend Integration Pending
                </Badge>
              </div>
              <p className="mt-0.5 text-[11px] text-stone-500">
                Telegram is the only planned direct publishing integration. No Telegram backend
                endpoint is implemented yet; preview text is ready below.
              </p>
            </div>
            <Button variant="outline" size="sm" disabled title="Telegram backend publishing endpoint is not implemented yet">
              <Send className="h-3.5 w-3.5" aria-hidden="true" />
              Publish to Telegram (Not Yet Implemented)
            </Button>
          </div>
          <pre className="max-h-48 overflow-y-auto whitespace-pre-wrap rounded border border-stone-200/80 bg-stone-50 p-3 font-mono text-[11px] leading-relaxed text-stone-800">
            {drafts.telegramPreview}
          </pre>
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
