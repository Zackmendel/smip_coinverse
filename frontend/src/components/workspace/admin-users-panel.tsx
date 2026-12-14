"use client";

import * as React from "react";
import { CheckCircle2, ShieldCheck, UserCheck, UserPlus, UserX } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ApiError,
  createAdminUser,
  deactivateAdminUser,
  fetchAdminUsers,
  reactivateAdminUser,
} from "@/lib/api";
import { formatUtcTimestamp, truncateAddress } from "@/lib/format";
import type { AdminUserRecord } from "@/types/api";

export function AdminUsersPanel() {
  const [users, setUsers] = React.useState<AdminUserRecord[]>([]);
  const [loadingError, setLoadingError] = React.useState<string | null>(null);
  const [walletInput, setWalletInput] = React.useState("");
  const [labelInput, setLabelInput] = React.useState("");
  const [busyKey, setBusyKey] = React.useState<string | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);
  const [actionError, setActionError] = React.useState<string | null>(null);

  const loadUsers = React.useCallback(async (signal?: AbortSignal) => {
    try {
      const res = await fetchAdminUsers({ limit: 200, signal });
      setUsers(res.items);
      setLoadingError(null);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setLoadingError(
        err instanceof ApiError
          ? err.message
          : "Unable to load allowlisted users."
      );
    }
  }, []);

  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;
    const run = async () => {
      await loadUsers(controller.signal);
      if (!active) return;
    };
    void run();
    return () => {
      active = false;
      controller.abort();
    };
  }, [loadUsers]);

  const handleAddSubscriber = async (e: React.FormEvent) => {
    e.preventDefault();
    setActionError(null);
    setNotice(null);
    if (!walletInput.trim()) {
      setActionError("Enter a valid Solana wallet address (Base58).");
      return;
    }
    setBusyKey("add-user");
    try {
      await createAdminUser({
        walletAddress: walletInput.trim(),
        displayLabel: labelInput.trim() || undefined,
        role: "subscriber",
      });
      setWalletInput("");
      setLabelInput("");
      setNotice("Added subscriber wallet to the SMIP allowlist.");
      await loadUsers();
    } catch (err) {
      setActionError(
        err instanceof ApiError ? err.message : "Failed to add subscriber wallet."
      );
    } finally {
      setBusyKey(null);
    }
  };

  const handleToggleActive = async (user: AdminUserRecord) => {
    setActionError(null);
    setNotice(null);
    setBusyKey(`toggle-${user.id}`);
    try {
      if (user.is_active) {
        await deactivateAdminUser(user.id);
        setNotice(
          `Deactivated ${truncateAddress(user.wallet_address, 6, 4)} and revoked active sessions immediately.`
        );
      } else {
        await reactivateAdminUser(user.id);
        setNotice(
          `Reactivated ${truncateAddress(user.wallet_address, 6, 4)}.`
        );
      }
      await loadUsers();
    } catch (err) {
      setActionError(
        err instanceof ApiError ? err.message : "Failed to update user status."
      );
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <section className="grid gap-6 lg:grid-cols-3">
      <Card className="border-stone-200 bg-white lg:col-span-1">
        <CardHeader>
          <CardTitle className="font-serif text-lg">
            Allowlist Subscriber Wallet
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <p className="text-xs leading-relaxed text-stone-600">
            SMIP uses an administrator-managed Solana wallet allowlist. No
            public self-registration or private-key custody is permitted.
          </p>

          {actionError && (
            <div
              role="alert"
              className="rounded border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-900"
            >
              {actionError}
            </div>
          )}
          {notice && (
            <div
              role="status"
              className="flex items-start gap-2 rounded border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-900"
            >
              <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span>{notice}</span>
            </div>
          )}

          <form onSubmit={(e) => void handleAddSubscriber(e)} className="space-y-3.5">
            <div className="space-y-1">
              <label
                htmlFor="admin-wallet-address"
                className="block font-mono text-xs text-stone-600"
              >
                Solana Wallet Address (Base58)
              </label>
              <input
                id="admin-wallet-address"
                type="text"
                value={walletInput}
                onChange={(e) => setWalletInput(e.target.value)}
                placeholder="e.g. 7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
                className="w-full rounded border border-stone-300 bg-white px-2.5 py-2 font-mono text-xs text-stone-900"
              />
            </div>

            <div className="space-y-1">
              <label
                htmlFor="admin-display-label"
                className="block font-mono text-xs text-stone-600"
              >
                Display Label (optional)
              </label>
              <input
                id="admin-display-label"
                type="text"
                maxLength={120}
                value={labelInput}
                onChange={(e) => setLabelInput(e.target.value)}
                placeholder="e.g. Research Desk Analyst"
                className="w-full rounded border border-stone-300 bg-white px-2.5 py-2 text-xs text-stone-900"
              />
            </div>

            <Button
              type="submit"
              size="sm"
              disabled={busyKey === "add-user"}
              className="w-full"
            >
              <UserPlus className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
              {busyKey === "add-user" ? "Adding…" : "Add Subscriber"}
            </Button>
          </form>
        </CardContent>
      </Card>

      <Card className="border-stone-200 bg-white lg:col-span-2">
        <CardHeader>
          <CardTitle className="font-serif text-lg">
            Allowlisted Users ({users.length})
          </CardTitle>
        </CardHeader>
        <CardContent>
          {loadingError && (
            <div
              role="alert"
              className="mb-3 rounded border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-900"
            >
              {loadingError}
            </div>
          )}

          {users.length === 0 ? (
            <p className="py-6 text-center text-sm text-stone-500">
              No users found.
            </p>
          ) : (
            <ul className="divide-y divide-stone-200">
              {users.map((u) => (
                <li
                  key={u.id}
                  className="flex flex-col gap-3 py-3 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant={u.role === "admin" ? "positive" : "secondary"}>
                        <ShieldCheck className="mr-1 h-3 w-3" aria-hidden="true" />
                        {u.role}
                      </Badge>
                      <Badge variant={u.is_active ? "outline" : "negative"}>
                        {u.is_active ? "Active" : "Deactivated"}
                      </Badge>
                      {u.is_bootstrap_admin && (
                        <Badge variant="muted" className="font-mono text-[10px]">
                          Bootstrap Admin
                        </Badge>
                      )}
                    </div>
                    <p
                      title={u.wallet_address}
                      className="font-mono text-xs font-medium text-stone-900"
                    >
                      {u.display_label ? `${u.display_label} · ` : ""}
                      {truncateAddress(u.wallet_address, 8, 6)}
                    </p>
                    <p className="font-mono text-[11px] text-stone-400">
                      Added {formatUtcTimestamp(u.created_at)}
                      {u.deactivated_at
                        ? ` · Deactivated ${formatUtcTimestamp(u.deactivated_at)}`
                        : ""}
                    </p>
                  </div>

                  {!u.is_bootstrap_admin && (
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={busyKey === `toggle-${u.id}`}
                      onClick={() => void handleToggleActive(u)}
                    >
                      {u.is_active ? (
                        <>
                          <UserX className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                          Deactivate
                        </>
                      ) : (
                        <>
                          <UserCheck className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                          Reactivate
                        </>
                      )}
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </section>
  );
}
