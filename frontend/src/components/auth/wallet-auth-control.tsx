"use client";

import * as React from "react";
import { LogOut, ShieldCheck, Wallet, X } from "lucide-react";
import { useAuth } from "@/components/auth/auth-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { formatUtcTimestamp, truncateAddress } from "@/lib/format";

export function WalletAuthControl() {
  const {
    isAuthenticated,
    isAdmin,
    walletAddress,
    displayLabel,
    expiresAt,
    loading,
    authenticating,
    error,
    loginWithPhantom,
    logout,
    clearError,
  } = useAuth();

  if (loading) {
    return (
      <span className="font-mono text-[11px] text-stone-400">Checking session…</span>
    );
  }

  const walletTooltip = walletAddress
    ? [
        displayLabel ? `${displayLabel}` : null,
        walletAddress,
        expiresAt ? `Session expires ${formatUtcTimestamp(expiresAt)}` : null,
      ]
        .filter(Boolean)
        .join(" · ")
    : undefined;

  return (
    <div className="relative flex items-center gap-2">
      {isAuthenticated && walletAddress ? (
        <>
          <Badge
            variant={isAdmin ? "positive" : "secondary"}
            className="hidden items-center gap-1 text-[10px] sm:inline-flex"
          >
            <ShieldCheck className="h-3 w-3" aria-hidden="true" />
            {isAdmin ? "Admin" : "Subscriber"}
          </Badge>
          <span
            title={walletTooltip}
            className="rounded border border-stone-200 bg-white px-2 py-1 font-mono text-[11px] text-stone-700"
          >
            {displayLabel ? `${displayLabel} · ` : ""}
            {truncateAddress(walletAddress, 4, 4)}
          </span>
          <Button
            variant="outline"
            size="sm"
            onClick={() => void logout()}
            className="h-7 px-2.5 text-[11px]"
          >
            <LogOut className="mr-1 h-3 w-3" aria-hidden="true" />
            Sign Out
          </Button>
        </>
      ) : (
        <Button
          variant="outline"
          size="sm"
          onClick={() => void loginWithPhantom()}
          disabled={authenticating}
          className="h-7 px-2.5 text-[11px]"
        >
          <Wallet className="mr-1.5 h-3 w-3" aria-hidden="true" />
          {authenticating ? "Signing in…" : "Connect Wallet"}
        </Button>
      )}

      {error && (
        <div
          role="alert"
          className="absolute right-0 top-10 z-50 flex w-80 max-w-[90vw] items-start gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-900 shadow-md"
        >
          <span className="flex-1 leading-relaxed">{error}</span>
          <button
            type="button"
            aria-label="Dismiss authentication message"
            onClick={clearError}
            className="shrink-0 text-red-700 hover:text-red-950"
          >
            <X className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        </div>
      )}
    </div>
  );
}
