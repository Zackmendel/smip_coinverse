"use client";

import * as React from "react";
import { AlertTriangle, Check, Copy, Inbox, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { UNAVAILABLE_LABEL, truncateAddress } from "@/lib/format";
import { cn } from "@/lib/utils";

export function UnavailableValue({
  reason = "Unavailable from data provider",
  className,
}: {
  reason?: string;
  className?: string;
}) {
  return (
    <span
      title={reason}
      aria-label={reason}
      className={cn("font-mono text-stone-400 select-none", className)}
    >
      {UNAVAILABLE_LABEL}
    </span>
  );
}

export function CopyableAddress({
  address,
  label,
}: {
  address: string;
  label?: string;
}) {
  const [copied, setCopied] = React.useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(address);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // Clipboard may be unavailable in insecure contexts.
    }
  };

  return (
    <button
      type="button"
      onClick={handleCopy}
      title={`Copy ${label ?? "address"}: ${address}`}
      className="inline-flex items-center gap-1 rounded px-1 py-0.5 font-mono text-[11px] text-stone-500 transition-colors hover:bg-stone-100 hover:text-stone-800"
    >
      <span>{truncateAddress(address, 4, 4)}</span>
      {copied ? (
        <Check className="h-3 w-3 text-teal-700" aria-hidden="true" />
      ) : (
        <Copy className="h-3 w-3 opacity-60" aria-hidden="true" />
      )}
    </button>
  );
}

export function ErrorState({
  title = "Unable to load market data",
  message,
  onRetry,
}: {
  title?: string;
  message: string;
  onRetry?: () => void;
}) {
  return (
    <div
      role="alert"
      className="flex flex-col items-start justify-between gap-4 rounded-lg border border-red-200 bg-red-50/60 p-5 sm:flex-row sm:items-center"
    >
      <div className="flex items-start gap-3">
        <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-red-700" aria-hidden="true" />
        <div className="space-y-1">
          <h3 className="text-sm font-semibold text-red-950">{title}</h3>
          <p className="text-xs leading-relaxed text-red-800/90">{message}</p>
        </div>
      </div>
      {onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry} className="shrink-0 border-red-200 bg-white text-red-900 hover:bg-red-50">
          <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
          Retry
        </Button>
      )}
    </div>
  );
}

export function EmptyState({
  title,
  description,
  icon,
}: {
  title: string;
  description: string;
  icon?: React.ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center rounded-md border border-dashed border-stone-200 bg-stone-50/50 px-6 py-10 text-center">
      <div className="mb-2.5 flex h-9 w-9 items-center justify-center rounded-full border border-stone-200 bg-white text-stone-400">
        {icon ?? <Inbox className="h-4 w-4" aria-hidden="true" />}
      </div>
      <p className="text-sm font-medium text-stone-800">{title}</p>
      <p className="mt-1 max-w-md text-xs leading-relaxed text-stone-500">{description}</p>
    </div>
  );
}
