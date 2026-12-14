"use client";

import * as React from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Bell,
  Bookmark,
  Check,
  CheckCircle2,
  Plus,
  RefreshCw,
  ShieldCheck,
  Trash2,
  Wallet,
} from "lucide-react";
import { useAuth } from "@/components/auth/auth-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { AdminUsersPanel } from "@/components/workspace/admin-users-panel";
import {
  PrivateReportsReviewPanel,
  ResearchRequestsPanel,
} from "@/components/workspace/research-and-review-panels";
import {
  ApiError,
  acknowledgeWorkspaceAlertDelivery,
  addWorkspaceWatchlistItem,
  createWorkspaceAlertRule,
  deleteWorkspaceAlertRule,
  deleteWorkspaceWatchlistItem,
  fetchAssets,
  fetchPools,
  fetchWorkspaceAlertDeliveries,
  fetchWorkspaceAlertRules,
  fetchWorkspaceFeed,
  fetchWorkspacePrivateReports,
  fetchWorkspaceResearchRequests,
  fetchWorkspaceWatchlist,
  updateWorkspaceAlertRule,
} from "@/lib/api";
import {
  formatDecimalFixed,
  formatUtcTimestamp,
  truncateAddress,
} from "@/lib/format";
import {
  SUPPORTED_INTELLIGENCE_EVENT_TYPES,
  type AiReportSummary,
  type AlertDelivery,
  type AlertRule,
  type AssetSummary,
  type IntelligenceEvent,
  type IntelligenceSeverity,
  type PoolSummary,
  type ResearchRequest,
  type WatchlistItem,
} from "@/types/api";

type WorkspaceTab =
  | "feed"
  | "watchlist"
  | "rules"
  | "deliveries"
  | "research"
  | "reports"
  | "admin_users";

function severityBadgeVariant(
  severity: string
): "negative" | "warning" | "secondary" {
  if (severity === "critical") return "negative";
  if (severity === "warning") return "warning";
  return "secondary";
}

function formatEventTypeLabel(eventType: string): string {
  return eventType
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

export function MyIntelligenceWorkspace() {
  const {
    isAuthenticated,
    isAdmin,
    walletAddress,
    displayLabel,
    loading: authLoading,
    authenticating,
    error: authError,
    loginWithPhantom,
  } = useAuth();

  const [activeTab, setActiveTab] = React.useState<WorkspaceTab>("feed");

  // Workspace data state
  const [watchlist, setWatchlist] = React.useState<WatchlistItem[]>([]);
  const [feedEvents, setFeedEvents] = React.useState<IntelligenceEvent[]>([]);
  const [feedTotal, setFeedTotal] = React.useState(0);
  const [watchedTargetsCount, setWatchedTargetsCount] = React.useState(0);
  const [feedSeverity, setFeedSeverity] = React.useState<IntelligenceSeverity | "">("");

  const [rules, setRules] = React.useState<AlertRule[]>([]);
  const [deliveries, setDeliveries] = React.useState<AlertDelivery[]>([]);
  const [deliveryFilter, setDeliveryFilter] = React.useState<"all" | "unacknowledged">("all");

  // V2.6-C3 Research Requests & Private Reports state
  const [researchRequests, setResearchRequests] = React.useState<ResearchRequest[]>([]);
  const [dailyQuota, setDailyQuota] = React.useState(5);
  const [usedTodayUtc, setUsedTodayUtc] = React.useState(0);
  const [remainingTodayUtc, setRemainingTodayUtc] = React.useState(5);
  const [privateReports, setPrivateReports] = React.useState<AiReportSummary[]>([]);
  const [selectedPrivateReportId, setSelectedPrivateReportId] = React.useState<string | null>(null);

  // Lookup catalogs for adding watchlist items and scoped rules
  const [assetsCatalog, setAssetsCatalog] = React.useState<AssetSummary[]>([]);
  const [poolsCatalog, setPoolsCatalog] = React.useState<PoolSummary[]>([]);

  // Loading / feedback states
  const [dataLoading, setDataLoading] = React.useState(false);
  const [dataError, setDataError] = React.useState<string | null>(null);
  const [actionNotice, setActionNotice] = React.useState<string | null>(null);
  const [actionError, setActionError] = React.useState<string | null>(null);
  const [busyKey, setBusyKey] = React.useState<string | null>(null);

  // Add watchlist form state
  const [watchTargetKind, setWatchTargetKind] = React.useState<"asset" | "pool">("asset");
  const [selectedAssetId, setSelectedAssetId] = React.useState("");
  const [selectedPoolId, setSelectedPoolId] = React.useState("");
  const [watchNotes, setWatchNotes] = React.useState("");

  // Create alert rule form state
  const [ruleTargetScope, setRuleTargetScope] = React.useState<"watchlist" | "asset" | "pool">("watchlist");
  const [ruleAssetId, setRuleAssetId] = React.useState("");
  const [rulePoolId, setRulePoolId] = React.useState("");
  const [ruleEventTypes, setRuleEventTypes] = React.useState<string[]>([]);
  const [ruleMinSeverity, setRuleMinSeverity] = React.useState<IntelligenceSeverity>("warning");
  const [ruleMinSignificance, setRuleMinSignificance] = React.useState("");

  const loadWorkspaceData = React.useCallback(
    async (signal?: AbortSignal) => {
      if (!isAuthenticated) return;
      try {
        const unacknowledgedOnly = deliveryFilter === "unacknowledged";
        const [
          wlRes,
          feedRes,
          rulesRes,
          delivRes,
          reqRes,
          privRepRes,
          assetsRes,
          poolsRes,
        ] = await Promise.all([
          fetchWorkspaceWatchlist({ limit: 200, signal }),
          fetchWorkspaceFeed({
            minSeverity: feedSeverity,
            limit: 50,
            signal,
          }),
          fetchWorkspaceAlertRules({ limit: 100, signal }),
          fetchWorkspaceAlertDeliveries({
            unacknowledgedOnly,
            limit: 50,
            signal,
          }),
          fetchWorkspaceResearchRequests({ limit: 50, signal }),
          fetchWorkspacePrivateReports({ limit: 50, signal }),
          fetchAssets({ activeOnly: true, limit: 200, signal }),
          fetchPools({ limit: 200, signal }),
        ]);

        setWatchlist(wlRes.items);
        setFeedEvents(feedRes.items);
        setFeedTotal(feedRes.pagination.total);
        setWatchedTargetsCount(feedRes.watched_targets_count);
        setRules(rulesRes.items);
        setDeliveries(delivRes.items);
        setResearchRequests(reqRes.items);
        setDailyQuota(reqRes.daily_quota);
        setUsedTodayUtc(reqRes.used_today_utc);
        setRemainingTodayUtc(reqRes.remaining_today_utc);
        setPrivateReports(privRepRes.items);
        setAssetsCatalog(assetsRes.items);
        setPoolsCatalog(poolsRes.items);
        setDataError(null);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setDataError(
          err instanceof ApiError
            ? err.message
            : "Unable to load workspace data from the SMIP API."
        );
      } finally {
        setDataLoading(false);
      }
    },
    [isAuthenticated, feedSeverity, deliveryFilter]
  );

  React.useEffect(() => {
    if (!isAuthenticated) return;
    const controller = new AbortController();
    let active = true;

    const run = async () => {
      await loadWorkspaceData(controller.signal);
      if (!active) return;
    };
    void run();

    return () => {
      active = false;
      controller.abort();
    };
  }, [isAuthenticated, loadWorkspaceData]);

  const handleRefresh = async () => {
    setActionError(null);
    setActionNotice(null);
    setDataLoading(true);
    await loadWorkspaceData();
  };

  const handleAddWatchlist = async (e: React.FormEvent) => {
    e.preventDefault();
    setActionError(null);
    setActionNotice(null);

    if (watchTargetKind === "asset" && !selectedAssetId) {
      setActionError("Select a Solana asset to add to your watchlist.");
      return;
    }
    if (watchTargetKind === "pool" && !selectedPoolId) {
      setActionError("Select a Solana DEX pool to add to your watchlist.");
      return;
    }

    setBusyKey("add-watchlist");
    try {
      await addWorkspaceWatchlistItem({
        assetId: watchTargetKind === "asset" ? selectedAssetId : undefined,
        poolId: watchTargetKind === "pool" ? selectedPoolId : undefined,
        notes: watchNotes,
      });
      setSelectedAssetId("");
      setSelectedPoolId("");
      setWatchNotes("");
      setActionNotice("Added target to your personal watchlist.");
      await loadWorkspaceData();
    } catch (err) {
      setActionError(
        err instanceof ApiError ? err.message : "Failed to add watchlist target."
      );
    } finally {
      setBusyKey(null);
    }
  };

  const handleRemoveWatchlist = async (watchlistId: string) => {
    setActionError(null);
    setActionNotice(null);
    setBusyKey(`rm-wl-${watchlistId}`);
    try {
      await deleteWorkspaceWatchlistItem(watchlistId);
      setActionNotice("Removed target from your personal watchlist.");
      await loadWorkspaceData();
    } catch (err) {
      setActionError(
        err instanceof ApiError ? err.message : "Failed to remove watchlist target."
      );
    } finally {
      setBusyKey(null);
    }
  };

  const toggleRuleEventType = (eventType: string) => {
    setRuleEventTypes((prev) =>
      prev.includes(eventType)
        ? prev.filter((t) => t !== eventType)
        : [...prev, eventType]
    );
  };

  const handleCreateRule = async (e: React.FormEvent) => {
    e.preventDefault();
    setActionError(null);
    setActionNotice(null);

    if (ruleTargetScope === "asset" && !ruleAssetId) {
      setActionError("Select an asset for this asset-scoped alert rule.");
      return;
    }
    if (ruleTargetScope === "pool" && !rulePoolId) {
      setActionError("Select a pool for this pool-scoped alert rule.");
      return;
    }

    setBusyKey("create-rule");
    try {
      await createWorkspaceAlertRule({
        assetId: ruleTargetScope === "asset" ? ruleAssetId : null,
        poolId: ruleTargetScope === "pool" ? rulePoolId : null,
        eventTypes: ruleEventTypes,
        minSeverity: ruleMinSeverity,
        minSignificanceScore: ruleMinSignificance || null,
        isEnabled: true,
      });
      setRuleAssetId("");
      setRulePoolId("");
      setRuleEventTypes([]);
      setRuleMinSignificance("");
      setActionNotice("Created personal alert rule.");
      await loadWorkspaceData();
    } catch (err) {
      setActionError(
        err instanceof ApiError ? err.message : "Failed to create alert rule."
      );
    } finally {
      setBusyKey(null);
    }
  };

  const handleToggleRule = async (rule: AlertRule) => {
    setActionError(null);
    setActionNotice(null);
    setBusyKey(`toggle-rule-${rule.id}`);
    try {
      await updateWorkspaceAlertRule(rule.id, { isEnabled: !rule.is_enabled });
      setActionNotice(
        rule.is_enabled ? "Alert rule disabled." : "Alert rule enabled."
      );
      await loadWorkspaceData();
    } catch (err) {
      setActionError(
        err instanceof ApiError ? err.message : "Failed to update alert rule."
      );
    } finally {
      setBusyKey(null);
    }
  };

  const handleDeleteRule = async (ruleId: string) => {
    setActionError(null);
    setActionNotice(null);
    setBusyKey(`del-rule-${ruleId}`);
    try {
      const res = await deleteWorkspaceAlertRule(ruleId);
      setActionNotice(
        res.outcome === "disabled"
          ? "Rule has historical deliveries and was soft-disabled to preserve audit history."
          : "Alert rule deleted."
      );
      await loadWorkspaceData();
    } catch (err) {
      setActionError(
        err instanceof ApiError ? err.message : "Failed to delete alert rule."
      );
    } finally {
      setBusyKey(null);
    }
  };

  const handleAcknowledgeDelivery = async (deliveryId: number) => {
    setActionError(null);
    setActionNotice(null);
    setBusyKey(`ack-${deliveryId}`);
    try {
      const res = await acknowledgeWorkspaceAlertDelivery(deliveryId);
      setActionNotice(
        res.created
          ? "Alert delivery acknowledged."
          : "Alert delivery was already acknowledged."
      );
      await loadWorkspaceData();
    } catch (err) {
      setActionError(
        err instanceof ApiError
          ? err.message
          : "Failed to acknowledge alert delivery."
      );
    } finally {
      setBusyKey(null);
    }
  };

  const assetNameById = React.useMemo(() => {
    const map = new Map<string, string>();
    for (const a of assetsCatalog) {
      map.set(a.id, `${a.symbol} (${a.name})`);
    }
    return map;
  }, [assetsCatalog]);

  const poolNameById = React.useMemo(() => {
    const map = new Map<string, string>();
    for (const p of poolsCatalog) {
      map.set(p.id, `${p.name ?? truncateAddress(p.pool_address, 6, 4)}${p.dex ? ` · ${p.dex.name}` : ""}`);
    }
    return map;
  }, [poolsCatalog]);

  const assetMintById = React.useMemo(() => {
    const map = new Map<string, string>();
    for (const a of assetsCatalog) {
      map.set(a.id, a.mint_address);
    }
    for (const item of watchlist) {
      if (item.asset_id && item.asset_mint_address) {
        map.set(item.asset_id, item.asset_mint_address);
      }
    }
    return map;
  }, [assetsCatalog, watchlist]);

  const poolAddressById = React.useMemo(() => {
    const map = new Map<string, string>();
    for (const p of poolsCatalog) {
      map.set(p.id, p.pool_address);
    }
    for (const item of watchlist) {
      if (item.pool_id && item.pool_address) {
        map.set(item.pool_id, item.pool_address);
      }
    }
    return map;
  }, [poolsCatalog, watchlist]);

  const unacknowledgedCount = React.useMemo(
    () => deliveries.filter((d) => !d.acknowledged).length,
    [deliveries]
  );

  // Loading auth session
  if (authLoading) {
    return (
      <div className="mx-auto max-w-6xl py-10">
        <p className="font-mono text-xs text-stone-500">
          Verifying subscriber session…
        </p>
      </div>
    );
  }

  // Unauthenticated access gate
  if (!isAuthenticated) {
    return (
      <div className="mx-auto max-w-2xl space-y-6 py-8">
        <header className="border-b border-stone-200 pb-5">
          <div className="mb-2 flex items-center gap-2">
            <Badge variant="outline" className="font-mono text-[10px] uppercase tracking-wider">
              Subscriber Workspace
            </Badge>
          </div>
          <h1 className="font-serif text-3xl font-semibold tracking-tight text-stone-950">
            My Intelligence
          </h1>
          <p className="mt-2 text-sm leading-relaxed text-stone-600">
            Sign in with an allowlisted Solana wallet to manage your personal
            watchlist, filtered intelligence feed, alert rules, and alert
            deliveries.
          </p>
        </header>

        <Card className="border-stone-200 bg-white">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 font-serif text-lg">
              <Wallet className="h-4 w-4 text-stone-700" aria-hidden="true" />
              Wallet Authentication Required
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <p className="text-sm text-stone-600">
              SMIP authenticates allowlisted subscriber and administrator
              wallets using a one-time signature challenge. No blockchain
              transaction is sent and no private keys are requested.
            </p>
            {authError && (
              <div
                role="alert"
                className="rounded border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-900"
              >
                {authError}
              </div>
            )}
            <div className="flex flex-wrap items-center gap-3">
              <Button
                onClick={() => void loginWithPhantom()}
                disabled={authenticating}
              >
                <Wallet className="mr-2 h-4 w-4" aria-hidden="true" />
                {authenticating ? "Signing challenge…" : "Connect Phantom Wallet"}
              </Button>
              <Link
                href="/"
                className="text-xs font-medium text-stone-600 underline underline-offset-4 hover:text-stone-950"
              >
                Return to Public Research
              </Link>
            </div>
          </CardContent>
        </Card>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-6xl space-y-6">
      {/* Editorial Workspace Masthead */}
      <header className="flex flex-col gap-4 border-b border-stone-200 pb-5 sm:flex-row sm:items-end sm:justify-between">
        <div className="space-y-1.5">
          <div className="flex flex-wrap items-center gap-2">
            <Badge
              variant={isAdmin ? "positive" : "secondary"}
              className="inline-flex items-center gap-1 font-mono text-[10px] uppercase tracking-wider"
            >
              <ShieldCheck className="h-3 w-3" aria-hidden="true" />
              {isAdmin ? "Administrator" : "Subscriber"}
            </Badge>
            {walletAddress && (
              <span
                title={walletAddress}
                className="font-mono text-xs text-stone-500"
              >
                {displayLabel ? `${displayLabel} · ` : ""}
                {truncateAddress(walletAddress, 6, 4)}
              </span>
            )}
          </div>
          <h1 className="font-serif text-3xl font-semibold tracking-tight text-stone-950">
            My Intelligence Workspace
          </h1>
          <p className="max-w-2xl text-sm text-stone-600">
            Personalised Solana watchlist, filtered deterministic intelligence
            feed, alert rules, and append-only alert delivery history. Watchlist
            selections filter existing observations and do not alter global
            ingestion priority.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={() => void handleRefresh()}
            disabled={dataLoading}
          >
            <RefreshCw
              className={`mr-1.5 h-3.5 w-3.5 ${dataLoading ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
            Refresh
          </Button>
        </div>
      </header>

      {/* Summary Strip */}
      <section className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <div className="rounded-md border border-stone-200 bg-white px-4 py-3">
          <p className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
            Watchlist
          </p>
          <p className="mt-1 font-serif text-2xl font-semibold text-stone-950">
            {watchlist.length}
          </p>
        </div>
        <div className="rounded-md border border-stone-200 bg-white px-4 py-3">
          <p className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
            Feed Events
          </p>
          <p className="mt-1 font-serif text-2xl font-semibold text-stone-950">
            {feedTotal}
          </p>
        </div>
        <div className="rounded-md border border-stone-200 bg-white px-4 py-3">
          <p className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
            Active Rules
          </p>
          <p className="mt-1 font-serif text-2xl font-semibold text-stone-950">
            {rules.filter((r) => r.is_enabled).length}
            <span className="ml-1 font-mono text-xs font-normal text-stone-500">
              / {rules.length}
            </span>
          </p>
        </div>
        <div className="rounded-md border border-stone-200 bg-white px-4 py-3">
          <p className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
            Unread Alerts
          </p>
          <p className="mt-1 font-serif text-2xl font-semibold text-stone-950">
            {unacknowledgedCount}
          </p>
        </div>
        <div className="rounded-md border border-stone-200 bg-white px-4 py-3">
          <p className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
            Daily Quota
          </p>
          <p className="mt-1 font-serif text-2xl font-semibold text-stone-950">
            {remainingTodayUtc}
            <span className="ml-1 font-mono text-xs font-normal text-stone-500">
              / {dailyQuota} left
            </span>
          </p>
        </div>
        <div className="rounded-md border border-stone-200 bg-white px-4 py-3">
          <p className="font-mono text-[11px] uppercase tracking-wider text-stone-500">
            Private Reports
          </p>
          <p className="mt-1 font-serif text-2xl font-semibold text-stone-950">
            {privateReports.length}
          </p>
        </div>
      </section>

      {/* Status / Action Feedback */}
      {dataError && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-md border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-900"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{dataError}</span>
        </div>
      )}
      {actionError && (
        <div
          role="alert"
          className="rounded-md border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-900"
        >
          {actionError}
        </div>
      )}
      {actionNotice && (
        <div
          role="status"
          className="flex items-center gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-900"
        >
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span>{actionNotice}</span>
        </div>
      )}

      {/* Section Tabs */}
      <nav
        aria-label="Workspace sections"
        className="flex flex-wrap gap-2 border-b border-stone-200 pb-3"
      >
        {(
          [
            { id: "feed", label: "Personal Feed", count: feedTotal },
            { id: "watchlist", label: "Watchlist", count: watchlist.length },
            { id: "rules", label: "Alert Rules", count: rules.length },
            {
              id: "deliveries",
              label: "Alert Deliveries",
              count: deliveries.length,
            },
            {
              id: "research",
              label: "Research Requests",
              count: researchRequests.length,
            },
            {
              id: "reports",
              label: "Private Reports",
              count: privateReports.length,
            },
          ] as const
        ).map((tab) => (
          <Button
            key={tab.id}
            variant={activeTab === tab.id ? "default" : "outline"}
            size="sm"
            onClick={() => setActiveTab(tab.id)}
          >
            {tab.label}
            <span className="ml-1.5 font-mono text-[11px] opacity-80">
              ({tab.count})
            </span>
          </Button>
        ))}
        {isAdmin && (
          <Button
            variant={activeTab === "admin_users" ? "default" : "outline"}
            size="sm"
            onClick={() => setActiveTab("admin_users")}
          >
            Subscriber Allowlist
          </Button>
        )}
      </nav>

      {/* TAB 1: PERSONAL INTELLIGENCE FEED */}
      {activeTab === "feed" && (
        <section className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="font-serif text-xl font-semibold text-stone-950">
              Personal Intelligence Feed
            </h2>
            <div className="flex items-center gap-2">
              <label
                htmlFor="feed-severity-filter"
                className="font-mono text-xs text-stone-600"
              >
                Min Severity:
              </label>
              <select
                id="feed-severity-filter"
                value={feedSeverity}
                onChange={(e) =>
                  setFeedSeverity(e.target.value as IntelligenceSeverity | "")
                }
                className="rounded border border-stone-300 bg-white px-2.5 py-1 text-xs text-stone-800"
              >
                <option value="">All severities</option>
                <option value="info">Info+</option>
                <option value="warning">Warning+</option>
                <option value="critical">Critical only</option>
              </select>
            </div>
          </div>

          {watchedTargetsCount === 0 ? (
            <Card className="border-stone-200 bg-white">
              <CardContent className="space-y-3 py-8 text-center">
                <Bookmark
                  className="mx-auto h-6 w-6 text-stone-400"
                  aria-hidden="true"
                />
                <p className="font-serif text-base font-medium text-stone-900">
                  Your personal watchlist is empty
                </p>
                <p className="mx-auto max-w-md text-xs text-stone-600">
                  Add Solana assets or DEX pools to your watchlist to filter
                  deterministic intelligence events into this personal feed.
                </p>
                <Button size="sm" onClick={() => setActiveTab("watchlist")}>
                  Manage Watchlist
                </Button>
              </CardContent>
            </Card>
          ) : feedEvents.length === 0 ? (
            <Card className="border-stone-200 bg-white">
              <CardContent className="py-8 text-center text-sm text-stone-600">
                No intelligence events currently match your {watchedTargetsCount}{" "}
                watched target{watchedTargetsCount === 1 ? "" : "s"}
                {feedSeverity ? ` at severity ${feedSeverity}+` : ""}.
              </CardContent>
            </Card>
          ) : (
            <div className="space-y-3">
              {feedEvents.map((ev) => (
                <Card key={ev.id} className="border-stone-200 bg-white">
                  <CardContent className="space-y-2 py-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant={severityBadgeVariant(ev.severity)}>
                          {ev.severity}
                        </Badge>
                        <Badge variant="outline" className="font-mono text-[11px]">
                          {formatEventTypeLabel(ev.event_type)}
                        </Badge>
                        {ev.significance_tier && (
                          <Badge variant="secondary" className="font-mono text-[11px]">
                            {ev.significance_tier}
                          </Badge>
                        )}
                        {ev.significance_score !== null &&
                          ev.significance_score !== undefined && (
                            <span className="font-mono text-xs text-stone-600">
                              Score {formatDecimalFixed(ev.significance_score, 1)}
                            </span>
                          )}
                      </div>
                      <span className="font-mono text-xs text-stone-500">
                        {formatUtcTimestamp(ev.detected_at)}
                      </span>
                    </div>
                    <h3 className="font-serif text-base font-semibold text-stone-950">
                      {ev.title}
                    </h3>
                    {ev.summary && (
                      <p className="text-sm leading-relaxed text-stone-700">
                        {ev.summary}
                      </p>
                    )}
                    <div className="flex flex-wrap items-center gap-3 pt-1 font-mono text-[11px] text-stone-500">
                      {ev.asset_id &&
                        (() => {
                          const mint = assetMintById.get(ev.asset_id);
                          const label =
                            assetNameById.get(ev.asset_id) ??
                            truncateAddress(ev.asset_id, 6, 4);
                          return mint ? (
                            <Link
                              href={`/markets/${encodeURIComponent(mint)}`}
                              className="underline underline-offset-2 hover:text-stone-900"
                            >
                              Asset: {label}
                            </Link>
                          ) : (
                            <span>Asset: {label}</span>
                          );
                        })()}
                      {ev.pool_id &&
                        (() => {
                          const addr = poolAddressById.get(ev.pool_id);
                          const label =
                            poolNameById.get(ev.pool_id) ??
                            truncateAddress(ev.pool_id, 6, 4);
                          return addr ? (
                            <Link
                              href={`/markets/pools/${encodeURIComponent(addr)}`}
                              className="underline underline-offset-2 hover:text-stone-900"
                            >
                              Pool: {label}
                            </Link>
                          ) : (
                            <span>Pool: {label}</span>
                          );
                        })()}
                    </div>
                  </CardContent>
                </Card>
              ))}
            </div>
          )}
        </section>
      )}

      {/* TAB 2: PERSONAL WATCHLIST */}
      {activeTab === "watchlist" && (
        <section className="grid gap-6 lg:grid-cols-3">
          <Card className="border-stone-200 bg-white lg:col-span-1">
            <CardHeader>
              <CardTitle className="font-serif text-lg">
                Add Watchlist Target
              </CardTitle>
            </CardHeader>
            <CardContent>
              <form onSubmit={(e) => void handleAddWatchlist(e)} className="space-y-4">
                <div className="flex gap-2">
                  <Button
                    type="button"
                    size="sm"
                    variant={watchTargetKind === "asset" ? "default" : "outline"}
                    onClick={() => setWatchTargetKind("asset")}
                    className="flex-1"
                  >
                    Asset
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant={watchTargetKind === "pool" ? "default" : "outline"}
                    onClick={() => setWatchTargetKind("pool")}
                    className="flex-1"
                  >
                    DEX Pool
                  </Button>
                </div>

                {watchTargetKind === "asset" ? (
                  <div className="space-y-1.5">
                    <label
                      htmlFor="watchlist-asset-select"
                      className="block font-mono text-xs text-stone-600"
                    >
                      Tracked Solana Asset
                    </label>
                    <select
                      id="watchlist-asset-select"
                      value={selectedAssetId}
                      onChange={(e) => setSelectedAssetId(e.target.value)}
                      className="w-full rounded border border-stone-300 bg-white px-2.5 py-2 text-xs text-stone-900"
                    >
                      <option value="">Select an asset…</option>
                      {assetsCatalog.map((a) => (
                        <option key={a.id} value={a.id}>
                          {a.symbol} — {a.name}
                        </option>
                      ))}
                    </select>
                  </div>
                ) : (
                  <div className="space-y-1.5">
                    <label
                      htmlFor="watchlist-pool-select"
                      className="block font-mono text-xs text-stone-600"
                    >
                      Tracked DEX Pool
                    </label>
                    <select
                      id="watchlist-pool-select"
                      value={selectedPoolId}
                      onChange={(e) => setSelectedPoolId(e.target.value)}
                      className="w-full rounded border border-stone-300 bg-white px-2.5 py-2 text-xs text-stone-900"
                    >
                      <option value="">Select a pool…</option>
                      {poolsCatalog.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.name ?? truncateAddress(p.pool_address, 6, 4)}
                          {p.dex ? ` (${p.dex.name})` : ""}
                        </option>
                      ))}
                    </select>
                  </div>
                )}

                <div className="space-y-1.5">
                  <label
                    htmlFor="watchlist-notes"
                    className="block font-mono text-xs text-stone-600"
                  >
                    Personal Note (optional)
                  </label>
                  <input
                    id="watchlist-notes"
                    type="text"
                    maxLength={280}
                    value={watchNotes}
                    onChange={(e) => setWatchNotes(e.target.value)}
                    placeholder="e.g. Core SOL liquidity venue"
                    className="w-full rounded border border-stone-300 bg-white px-2.5 py-2 text-xs text-stone-900"
                  />
                </div>

                <Button
                  type="submit"
                  size="sm"
                  disabled={busyKey === "add-watchlist"}
                  className="w-full"
                >
                  <Plus className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                  {busyKey === "add-watchlist" ? "Adding…" : "Add to Watchlist"}
                </Button>
              </form>
            </CardContent>
          </Card>

          <Card className="border-stone-200 bg-white lg:col-span-2">
            <CardHeader>
              <CardTitle className="font-serif text-lg">
                Your Watchlist ({watchlist.length})
              </CardTitle>
            </CardHeader>
            <CardContent>
              {watchlist.length === 0 ? (
                <p className="py-6 text-center text-sm text-stone-500">
                  No assets or pools watched yet.
                </p>
              ) : (
                <ul className="divide-y divide-stone-200">
                  {watchlist.map((item) => (
                    <li
                      key={item.id}
                      className="flex items-start justify-between gap-4 py-3"
                    >
                      <div className="space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge variant="outline" className="font-mono text-[10px] uppercase">
                            {item.target_type}
                          </Badge>
                          {item.target_type === "asset" && item.asset_id ? (
                            item.asset_mint_address ? (
                              <Link
                                href={`/markets/${encodeURIComponent(item.asset_mint_address)}`}
                                className="font-serif text-sm font-semibold text-stone-950 underline-offset-2 hover:underline"
                              >
                                {item.asset_symbol} — {item.asset_name}
                              </Link>
                            ) : (
                              <span className="font-serif text-sm font-semibold text-stone-950">
                                {item.asset_symbol} — {item.asset_name}
                              </span>
                            )
                          ) : item.pool_id ? (
                            item.pool_address ? (
                              <Link
                                href={`/markets/pools/${encodeURIComponent(item.pool_address)}`}
                                className="font-serif text-sm font-semibold text-stone-950 underline-offset-2 hover:underline"
                              >
                                {item.pool_name ?? truncateAddress(item.pool_address, 6, 4)}
                              </Link>
                            ) : (
                              <span className="font-serif text-sm font-semibold text-stone-950">
                                {item.pool_name ?? truncateAddress(item.pool_id, 6, 4)}
                              </span>
                            )
                          ) : null}
                        </div>
                        {item.notes && (
                          <p className="text-xs text-stone-600">{item.notes}</p>
                        )}
                        <p className="font-mono text-[11px] text-stone-400">
                          Added {formatUtcTimestamp(item.created_at)}
                        </p>
                      </div>

                      <Button
                        variant="outline"
                        size="sm"
                        disabled={busyKey === `rm-wl-${item.id}`}
                        onClick={() => void handleRemoveWatchlist(item.id)}
                        aria-label="Remove watchlist item"
                      >
                        <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>
        </section>
      )}

      {/* TAB 3: ALERT RULES */}
      {activeTab === "rules" && (
        <section className="grid gap-6 lg:grid-cols-3">
          <Card className="border-stone-200 bg-white lg:col-span-1">
            <CardHeader>
              <CardTitle className="font-serif text-lg">
                Create Alert Rule
              </CardTitle>
            </CardHeader>
            <CardContent>
              <form onSubmit={(e) => void handleCreateRule(e)} className="space-y-4">
                <div className="space-y-1.5">
                  <label
                    htmlFor="rule-scope-select"
                    className="block font-mono text-xs text-stone-600"
                  >
                    Target Scope
                  </label>
                  <select
                    id="rule-scope-select"
                    value={ruleTargetScope}
                    onChange={(e) =>
                      setRuleTargetScope(
                        e.target.value as "watchlist" | "asset" | "pool"
                      )
                    }
                    className="w-full rounded border border-stone-300 bg-white px-2.5 py-2 text-xs text-stone-900"
                  >
                    <option value="watchlist">All Watched Targets</option>
                    <option value="asset">Specific Asset</option>
                    <option value="pool">Specific Pool</option>
                  </select>
                </div>

                {ruleTargetScope === "asset" && (
                  <div className="space-y-1.5">
                    <label
                      htmlFor="rule-asset-select"
                      className="block font-mono text-xs text-stone-600"
                    >
                      Asset
                    </label>
                    <select
                      id="rule-asset-select"
                      value={ruleAssetId}
                      onChange={(e) => setRuleAssetId(e.target.value)}
                      className="w-full rounded border border-stone-300 bg-white px-2.5 py-2 text-xs text-stone-900"
                    >
                      <option value="">Select an asset…</option>
                      {assetsCatalog.map((a) => (
                        <option key={a.id} value={a.id}>
                          {a.symbol} — {a.name}
                        </option>
                      ))}
                    </select>
                  </div>
                )}

                {ruleTargetScope === "pool" && (
                  <div className="space-y-1.5">
                    <label
                      htmlFor="rule-pool-select"
                      className="block font-mono text-xs text-stone-600"
                    >
                      Pool
                    </label>
                    <select
                      id="rule-pool-select"
                      value={rulePoolId}
                      onChange={(e) => setRulePoolId(e.target.value)}
                      className="w-full rounded border border-stone-300 bg-white px-2.5 py-2 text-xs text-stone-900"
                    >
                      <option value="">Select a pool…</option>
                      {poolsCatalog.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.name ?? truncateAddress(p.pool_address, 6, 4)}
                          {p.dex ? ` (${p.dex.name})` : ""}
                        </option>
                      ))}
                    </select>
                  </div>
                )}

                <div className="grid grid-cols-2 gap-3">
                  <div className="space-y-1.5">
                    <label
                      htmlFor="rule-min-severity"
                      className="block font-mono text-xs text-stone-600"
                    >
                      Min Severity
                    </label>
                    <select
                      id="rule-min-severity"
                      value={ruleMinSeverity}
                      onChange={(e) =>
                        setRuleMinSeverity(
                          e.target.value as IntelligenceSeverity
                        )
                      }
                      className="w-full rounded border border-stone-300 bg-white px-2 py-2 text-xs text-stone-900"
                    >
                      <option value="info">info</option>
                      <option value="warning">warning</option>
                      <option value="critical">critical</option>
                    </select>
                  </div>

                  <div className="space-y-1.5">
                    <label
                      htmlFor="rule-min-significance"
                      className="block font-mono text-xs text-stone-600"
                    >
                      Min Score (0–100)
                    </label>
                    <input
                      id="rule-min-significance"
                      type="number"
                      min={0}
                      max={100}
                      step="0.5"
                      value={ruleMinSignificance}
                      onChange={(e) => setRuleMinSignificance(e.target.value)}
                      placeholder="Optional"
                      className="w-full rounded border border-stone-300 bg-white px-2 py-2 text-xs text-stone-900"
                    />
                  </div>
                </div>

                <fieldset className="space-y-1.5">
                  <legend className="font-mono text-xs text-stone-600">
                    Event Types (leave empty for all)
                  </legend>
                  <div className="max-h-44 space-y-1 overflow-y-auto rounded border border-stone-200 p-2">
                    {SUPPORTED_INTELLIGENCE_EVENT_TYPES.map((evType) => (
                      <label
                        key={evType}
                        className="flex cursor-pointer items-center gap-2 text-xs text-stone-700"
                      >
                        <input
                          type="checkbox"
                          checked={ruleEventTypes.includes(evType)}
                          onChange={() => toggleRuleEventType(evType)}
                        />
                        <span>{formatEventTypeLabel(evType)}</span>
                      </label>
                    ))}
                  </div>
                </fieldset>

                <Button
                  type="submit"
                  size="sm"
                  disabled={busyKey === "create-rule"}
                  className="w-full"
                >
                  <Bell className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                  {busyKey === "create-rule" ? "Saving…" : "Create Alert Rule"}
                </Button>
              </form>
            </CardContent>
          </Card>

          <Card className="border-stone-200 bg-white lg:col-span-2">
            <CardHeader>
              <CardTitle className="font-serif text-lg">
                Configured Alert Rules ({rules.length})
              </CardTitle>
            </CardHeader>
            <CardContent>
              {rules.length === 0 ? (
                <p className="py-6 text-center text-sm text-stone-500">
                  No personal alert rules configured yet.
                </p>
              ) : (
                <ul className="divide-y divide-stone-200">
                  {rules.map((rule) => {
                    const scopeLabel = rule.asset_id
                      ? `Asset: ${assetNameById.get(rule.asset_id) ?? truncateAddress(rule.asset_id, 6, 4)}`
                      : rule.pool_id
                        ? `Pool: ${poolNameById.get(rule.pool_id) ?? truncateAddress(rule.pool_id, 6, 4)}`
                        : "All Watched Targets";

                    return (
                      <li
                        key={rule.id}
                        className="flex flex-col gap-3 py-3 sm:flex-row sm:items-start sm:justify-between"
                      >
                        <div className="space-y-1.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <Badge variant={rule.is_enabled ? "positive" : "secondary"}>
                              {rule.is_enabled ? "Enabled" : "Disabled"}
                            </Badge>
                            <Badge variant={severityBadgeVariant(rule.min_severity)}>
                              {rule.min_severity}+
                            </Badge>
                            {rule.min_significance_score !== null && (
                              <span className="font-mono text-xs text-stone-600">
                                Score ≥ {formatDecimalFixed(rule.min_significance_score, 1)}
                              </span>
                            )}
                          </div>
                          <p className="font-serif text-sm font-semibold text-stone-950">
                            {scopeLabel}
                          </p>
                          <p className="text-xs text-stone-600">
                            {rule.event_types.length === 0
                              ? "Matches all supported intelligence event types."
                              : rule.event_types
                                  .map(formatEventTypeLabel)
                                  .join(", ")}
                          </p>
                          <p className="font-mono text-[11px] text-stone-400">
                            Updated {formatUtcTimestamp(rule.updated_at)}
                          </p>
                        </div>

                        <div className="flex items-center gap-2">
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={busyKey === `toggle-rule-${rule.id}`}
                            onClick={() => void handleToggleRule(rule)}
                          >
                            {rule.is_enabled ? "Disable" : "Enable"}
                          </Button>
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={busyKey === `del-rule-${rule.id}`}
                            onClick={() => void handleDeleteRule(rule.id)}
                            aria-label="Delete or disable alert rule"
                          >
                            <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                          </Button>
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
            </CardContent>
          </Card>
        </section>
      )}

      {/* TAB 4: ALERT DELIVERIES */}
      {activeTab === "deliveries" && (
        <section className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="font-serif text-xl font-semibold text-stone-950">
              Alert Deliveries
            </h2>
            <div className="flex items-center gap-2">
              <label
                htmlFor="delivery-status-filter"
                className="font-mono text-xs text-stone-600"
              >
                Status:
              </label>
              <select
                id="delivery-status-filter"
                value={deliveryFilter}
                onChange={(e) =>
                  setDeliveryFilter(e.target.value as "all" | "unacknowledged")
                }
                className="rounded border border-stone-300 bg-white px-2.5 py-1 text-xs text-stone-800"
              >
                <option value="all">All deliveries</option>
                <option value="unacknowledged">Unacknowledged only</option>
              </select>
            </div>
          </div>

          {deliveries.length === 0 ? (
            <Card className="border-stone-200 bg-white">
              <CardContent className="py-8 text-center text-sm text-stone-600">
                No alert deliveries recorded for the selected filter. Deliveries
                are generated deterministically when the pipeline detects
                intelligence events matching your enabled rules.
              </CardContent>
            </Card>
          ) : (
            <div className="space-y-3">
              {deliveries.map((deliv) => (
                <Card key={deliv.id} className="border-stone-200 bg-white">
                  <CardContent className="flex flex-col gap-3 py-4 sm:flex-row sm:items-start sm:justify-between">
                    <div className="space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant={severityBadgeVariant(deliv.severity)}>
                          {deliv.severity}
                        </Badge>
                        <Badge variant="outline" className="font-mono text-[11px]">
                          {formatEventTypeLabel(deliv.event_type)}
                        </Badge>
                        {deliv.significance_score !== null && (
                          <span className="font-mono text-xs text-stone-600">
                            Score {formatDecimalFixed(deliv.significance_score, 1)}
                          </span>
                        )}
                        {deliv.acknowledged ? (
                          <Badge variant="positive" className="text-[10px]">
                            Acknowledged
                          </Badge>
                        ) : (
                          <Badge variant="warning" className="text-[10px]">
                            Unacknowledged
                          </Badge>
                        )}
                      </div>
                      <h3 className="font-serif text-base font-semibold text-stone-950">
                        {deliv.title}
                      </h3>
                      {deliv.summary && (
                        <p className="text-sm text-stone-700">{deliv.summary}</p>
                      )}
                      <div className="flex flex-wrap gap-4 font-mono text-[11px] text-stone-500">
                        <span>Triggered: {formatUtcTimestamp(deliv.triggered_at)}</span>
                        <span>Detected: {formatUtcTimestamp(deliv.detected_at)}</span>
                        {deliv.acknowledged_at && (
                          <span>
                            Acknowledged: {formatUtcTimestamp(deliv.acknowledged_at)}
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="shrink-0">
                      {deliv.acknowledged ? (
                        <span className="inline-flex items-center gap-1 font-mono text-xs text-emerald-700">
                          <Check className="h-3.5 w-3.5" aria-hidden="true" />
                          Recorded
                        </span>
                      ) : (
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={busyKey === `ack-${deliv.id}`}
                          onClick={() => void handleAcknowledgeDelivery(deliv.id)}
                        >
                          <Check className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                          {busyKey === `ack-${deliv.id}`
                            ? "Recording…"
                            : "Acknowledge"}
                        </Button>
                      )}
                    </div>
                  </CardContent>
                </Card>
              ))}
            </div>
          )}
        </section>
      )}

      {/* TAB 5: PRIVATE RESEARCH REQUESTS */}
      {activeTab === "research" && (
        <ResearchRequestsPanel
          requests={researchRequests}
          dailyQuota={dailyQuota}
          usedTodayUtc={usedTodayUtc}
          remainingTodayUtc={remainingTodayUtc}
          assetsCatalog={assetsCatalog}
          poolsCatalog={poolsCatalog}
          onSubmitted={async () => {
            await loadWorkspaceData();
          }}
          onOpenPrivateReport={(reportId) => {
            setSelectedPrivateReportId(reportId);
            setActiveTab("reports");
          }}
        />
      )}

      {/* TAB 6: PRIVATE REPORTS & SUBSCRIBER REVIEW DESK */}
      {activeTab === "reports" && (
        <PrivateReportsReviewPanel
          reports={privateReports}
          selectedReportId={selectedPrivateReportId}
          onSelectReportId={(id) => setSelectedPrivateReportId(id)}
          onRefreshReports={async () => {
            await loadWorkspaceData();
          }}
        />
      )}

      {/* TAB 7 (ADMIN ONLY): SUBSCRIBER ALLOWLIST MANAGEMENT */}
      {activeTab === "admin_users" && isAdmin && <AdminUsersPanel />}
    </div>
  );
}
