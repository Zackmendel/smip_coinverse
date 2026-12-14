"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  BarChart3,
  Bookmark,
  CheckSquare,
  FileText,
  Menu,
  Moon,
  Newspaper,
  PanelLeftClose,
  PanelLeftOpen,
  Sun,
  X,
} from "lucide-react";
import { useAuth } from "@/components/auth/auth-provider";
import { WalletAuthControl } from "@/components/auth/wallet-auth-control";
import { useTheme } from "@/components/theme/theme-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { NAV_ITEMS, type NavItem } from "@/lib/navigation";
import { cn } from "@/lib/utils";

const SIDEBAR_STORAGE_KEY = "smip_sidebar_collapsed";
const SIDEBAR_CHANGE_EVENT = "smip:sidebar-change";

function subscribeSidebarState(callback: () => void) {
  if (typeof window === "undefined") return () => {};
  window.addEventListener("storage", callback);
  window.addEventListener(SIDEBAR_CHANGE_EVENT, callback);
  return () => {
    window.removeEventListener("storage", callback);
    window.removeEventListener(SIDEBAR_CHANGE_EVENT, callback);
  };
}

function getSidebarCollapsedSnapshot(): boolean {
  try {
    return window.localStorage.getItem(SIDEBAR_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function getSidebarCollapsedServerSnapshot(): boolean {
  return false;
}

function setSidebarCollapsed(next: boolean) {
  try {
    window.localStorage.setItem(SIDEBAR_STORAGE_KEY, next ? "1" : "0");
  } catch {
    // ignore storage errors
  }
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(SIDEBAR_CHANGE_EVENT));
  }
}

function NavIcon({ name, className }: { name: NavItem["icon"]; className?: string }) {
  switch (name) {
    case "research":
      return <Newspaper className={className} aria-hidden="true" />;
    case "markets":
      return <BarChart3 className={className} aria-hidden="true" />;
    case "intelligence":
      return <Activity className={className} aria-hidden="true" />;
    case "reports":
      return <FileText className={className} aria-hidden="true" />;
    case "review":
      return <CheckSquare className={className} aria-hidden="true" />;
    case "workspace":
      return <Bookmark className={className} aria-hidden="true" />;
  }
}

function SidebarContent({
  pathname,
  isAdmin,
  collapsed = false,
  onToggleCollapse,
  onNavigate,
  onClose,
}: {
  pathname: string;
  isAdmin: boolean;
  collapsed?: boolean;
  onToggleCollapse?: () => void;
  onNavigate?: () => void;
  onClose?: () => void;
}) {
  const visibleNavItems = NAV_ITEMS.filter((item) => !item.adminOnly || isAdmin);
  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden">
      {/* Editorial Masthead */}
      <div
        className={cn(
          "flex shrink-0 items-center border-b border-stone-200/90 py-4",
          collapsed ? "flex-col gap-2 px-2" : "justify-between gap-2 px-4"
        )}
      >
        <Link
          href="/"
          onClick={onNavigate}
          title={collapsed ? "SMIP — Solana Market Intelligence" : undefined}
          className={cn(
            "min-w-0",
            collapsed ? "flex items-center justify-center" : "flex-1 space-y-0.5"
          )}
        >
          <div className="flex items-center gap-2">
            <span className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded bg-stone-900 font-serif text-xs font-semibold text-stone-50">
              S
            </span>
            {!collapsed && (
              <span className="truncate font-serif text-lg font-medium tracking-tight text-stone-900">
                SMIP
              </span>
            )}
          </div>
          {!collapsed && (
            <p className="truncate text-[10px] font-medium uppercase tracking-[0.12em] text-stone-500">
              Solana Market Intelligence
            </p>
          )}
        </Link>
        {onToggleCollapse && (
          <Button
            variant="ghost"
            size="icon"
            className="h-7 w-7 shrink-0 text-stone-500 hover:text-stone-900"
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            aria-expanded={!collapsed}
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            onClick={onToggleCollapse}
          >
            {collapsed ? (
              <PanelLeftOpen className="h-4 w-4" aria-hidden="true" />
            ) : (
              <PanelLeftClose className="h-4 w-4" aria-hidden="true" />
            )}
          </Button>
        )}
        {onClose && (
          <Button
            variant="ghost"
            size="icon"
            className="shrink-0"
            aria-label="Close navigation"
            onClick={onClose}
          >
            <X className="h-4 w-4" />
          </Button>
        )}
      </div>

      {/* Primary Navigation */}
      <nav
        aria-label="Primary navigation"
        className={cn(
          "min-h-0 flex-1 space-y-1 overflow-y-auto overflow-x-hidden py-4",
          collapsed ? "px-2" : "px-3"
        )}
      >
        {!collapsed && (
          <p className="px-2.5 pb-1.5 text-[10px] font-semibold uppercase tracking-[0.12em] text-stone-400">
            Research Desk
          </p>
        )}
        {visibleNavItems.map((item) => {
          const isActive =
            item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);
          return (
            <Link
              key={item.href}
              href={item.href}
              onClick={onNavigate}
              title={collapsed ? `${item.label} — ${item.shortDescription}` : undefined}
              aria-label={collapsed ? item.label : undefined}
              className={cn(
                "group flex min-w-0 rounded-md transition-colors",
                collapsed
                  ? "items-center justify-center p-2.5"
                  : "items-start gap-2.5 px-2.5 py-2",
                isActive
                  ? "bg-stone-900 text-stone-50"
                  : "text-stone-700 hover:bg-stone-200/60 hover:text-stone-950"
              )}
            >
              <NavIcon
                name={item.icon}
                className={cn(
                  "h-4 w-4 shrink-0",
                  !collapsed && "mt-0.5",
                  isActive ? "text-stone-200" : "text-stone-400 group-hover:text-stone-700"
                )}
              />
              {!collapsed && (
                <div className="min-w-0 flex-1">
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate text-xs font-medium leading-tight">
                      {item.label}
                    </span>
                    {item.status === "planned" && item.phaseLabel && (
                      <Badge
                        variant={isActive ? "outline" : "muted"}
                        className={cn(
                          "shrink-0 whitespace-nowrap px-1.5 py-0 text-[10px]",
                          isActive && "border-stone-600 text-stone-300"
                        )}
                      >
                        {item.phaseLabel}
                      </Badge>
                    )}
                  </div>
                  <p
                    className={cn(
                      "mt-0.5 truncate text-[11px]",
                      isActive ? "text-stone-300" : "text-stone-500"
                    )}
                  >
                    {item.shortDescription}
                  </p>
                </div>
              )}
            </Link>
          );
        })}
      </nav>

      {/* Architectural Provenance Footer */}
      {!collapsed && (
        <div className="shrink-0 border-t border-stone-200/90 px-4 py-3.5">
          <p className="text-[11px] font-medium text-stone-700">Data-First Architecture</p>
          <p className="mt-1 text-[11px] leading-relaxed text-stone-500">
            PostgreSQL source of truth. Deterministic analytics precede AI synthesis.
          </p>
        </div>
      )}
    </div>
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { isAdmin } = useAuth();
  const { theme, toggleTheme } = useTheme();
  const [mobileOpen, setMobileOpen] = React.useState(false);
  const collapsed = React.useSyncExternalStore(
    subscribeSidebarState,
    getSidebarCollapsedSnapshot,
    getSidebarCollapsedServerSnapshot
  );

  const activeNav =
    NAV_ITEMS.find((item) =>
      item.href === "/" ? pathname === "/" : pathname.startsWith(item.href)
    ) ?? NAV_ITEMS[0];

  const isDark = theme === "dark";

  return (
    <div className="min-h-screen overflow-x-hidden bg-[#F8F7F4] text-stone-900">
      {/* Desktop Sidebar */}
      <aside
        className={cn(
          "fixed inset-y-0 left-0 z-30 hidden flex-col overflow-hidden border-r border-stone-200/90 bg-[#F3F2EE] transition-[width] duration-200 ease-out lg:flex",
          collapsed ? "w-16" : "w-64"
        )}
      >
        <SidebarContent
          pathname={pathname}
          isAdmin={isAdmin}
          collapsed={collapsed}
          onToggleCollapse={() => setSidebarCollapsed(!collapsed)}
        />
      </aside>

      {/* Mobile Drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 lg:hidden" role="dialog" aria-modal="true">
          <div
            className="fixed inset-0 bg-stone-950/35 backdrop-blur-[1px]"
            onClick={() => setMobileOpen(false)}
          />
          <div className="fixed inset-y-0 left-0 flex w-72 max-w-[85vw] flex-col overflow-hidden border-r border-stone-200 bg-[#F3F2EE] shadow-xl">
            <SidebarContent
              pathname={pathname}
              isAdmin={isAdmin}
              onNavigate={() => setMobileOpen(false)}
              onClose={() => setMobileOpen(false)}
            />
          </div>
        </div>
      )}

      {/* Main Content Column */}
      <div
        className={cn(
          "flex min-h-screen min-w-0 flex-col transition-[padding] duration-200 ease-out",
          collapsed ? "lg:pl-16" : "lg:pl-64"
        )}
      >
        {/* Top Masthead Bar */}
        <header className="sticky top-0 z-20 flex h-14 items-center justify-between gap-2 border-b border-stone-200/90 bg-[#F8F7F4]/95 px-4 backdrop-blur sm:px-6 lg:px-8">
          <div className="flex min-w-0 items-center gap-2.5">
            <Button
              variant="ghost"
              size="icon"
              className="shrink-0 lg:hidden"
              aria-label="Open navigation"
              onClick={() => setMobileOpen(true)}
            >
              <Menu className="h-4 w-4" />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              className="hidden h-8 w-8 shrink-0 text-stone-500 hover:text-stone-900 lg:inline-flex"
              aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
              aria-expanded={!collapsed}
              title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
              onClick={() => setSidebarCollapsed(!collapsed)}
            >
              {collapsed ? (
                <PanelLeftOpen className="h-4 w-4" aria-hidden="true" />
              ) : (
                <PanelLeftClose className="h-4 w-4" aria-hidden="true" />
              )}
            </Button>
            <div className="flex min-w-0 items-baseline gap-2.5">
              <span className="truncate text-sm font-semibold tracking-tight text-stone-900">
                {activeNav.label}
              </span>
              <span className="hidden truncate text-xs text-stone-500 sm:inline">
                {activeNav.shortDescription}
              </span>
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            <Badge variant="outline" className="hidden font-mono text-[10px] md:inline-flex">
              SOLANA · MAINNET
            </Badge>
            <Button
              variant="outline"
              size="sm"
              className="h-8 gap-1.5 px-2.5 text-xs font-medium"
              onClick={toggleTheme}
              aria-label={isDark ? "Switch to light theme" : "Switch to dark theme"}
              aria-pressed={isDark}
              title={isDark ? "Switch to light theme" : "Switch to dark theme"}
            >
              {isDark ? (
                <Sun className="h-3.5 w-3.5" aria-hidden="true" />
              ) : (
                <Moon className="h-3.5 w-3.5" aria-hidden="true" />
              )}
              <span className="hidden sm:inline">{isDark ? "Light" : "Dark"}</span>
            </Button>
            <WalletAuthControl />
          </div>
        </header>

        {/* Page Container */}
        <main className="min-w-0 flex-1 px-4 py-6 sm:px-6 lg:px-8 lg:py-8">
          <div className="mx-auto min-w-0 max-w-6xl">{children}</div>
        </main>
      </div>
    </div>
  );
}
