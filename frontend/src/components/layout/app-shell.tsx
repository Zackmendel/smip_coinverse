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
  Newspaper,
  X,
} from "lucide-react";
import { useAuth } from "@/components/auth/auth-provider";
import { WalletAuthControl } from "@/components/auth/wallet-auth-control";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { NAV_ITEMS, type NavItem } from "@/lib/navigation";
import { cn } from "@/lib/utils";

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
  onNavigate,
  onClose,
}: {
  pathname: string;
  isAdmin: boolean;
  onNavigate?: () => void;
  onClose?: () => void;
}) {
  const visibleNavItems = NAV_ITEMS.filter((item) => !item.adminOnly || isAdmin);
  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden">
      {/* Editorial Masthead */}
      <div className="flex shrink-0 items-start justify-between gap-2 border-b border-stone-200/90 px-5 py-5">
        <Link href="/" onClick={onNavigate} className="min-w-0 flex-1 space-y-1">
          <div className="flex items-center gap-2">
            <span className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded bg-stone-900 font-serif text-xs font-semibold text-stone-50">
              S
            </span>
            <span className="truncate font-serif text-lg font-medium tracking-tight text-stone-900">
              SMIP
            </span>
          </div>
          <p className="truncate text-[11px] font-medium uppercase tracking-[0.12em] text-stone-500">
            Solana Market Intelligence
          </p>
        </Link>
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
        className="min-h-0 flex-1 space-y-1 overflow-y-auto overflow-x-hidden px-3 py-4"
      >
        <p className="px-2.5 pb-1.5 text-[10px] font-semibold uppercase tracking-[0.12em] text-stone-400">
          Research Desk
        </p>
        {visibleNavItems.map((item) => {
          const isActive =
            item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);
          return (
            <Link
              key={item.href}
              href={item.href}
              onClick={onNavigate}
              className={cn(
                "group flex min-w-0 items-start gap-2.5 rounded-md px-2.5 py-2 transition-colors",
                isActive
                  ? "bg-stone-900 text-stone-50"
                  : "text-stone-700 hover:bg-stone-200/60 hover:text-stone-950"
              )}
            >
              <NavIcon
                name={item.icon}
                className={cn(
                  "mt-0.5 h-4 w-4 shrink-0",
                  isActive ? "text-stone-200" : "text-stone-400 group-hover:text-stone-700"
                )}
              />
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
            </Link>
          );
        })}
      </nav>

      {/* Architectural Provenance Footer */}
      <div className="shrink-0 border-t border-stone-200/90 px-5 py-4">
        <p className="text-[11px] font-medium text-stone-700">Data-First Architecture</p>
        <p className="mt-1 text-[11px] leading-relaxed text-stone-500">
          PostgreSQL source of truth. Deterministic analytics precede AI synthesis.
        </p>
      </div>
    </div>
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { isAdmin } = useAuth();
  const [mobileOpen, setMobileOpen] = React.useState(false);

  const activeNav =
    NAV_ITEMS.find((item) =>
      item.href === "/" ? pathname === "/" : pathname.startsWith(item.href)
    ) ?? NAV_ITEMS[0];

  return (
    <div className="min-h-screen bg-[#F8F7F4] text-stone-900">
      {/* Desktop Sidebar */}
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-64 flex-col overflow-hidden border-r border-stone-200/90 bg-[#F3F2EE] lg:flex">
        <SidebarContent pathname={pathname} isAdmin={isAdmin} />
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
      <div className="flex min-h-screen flex-col lg:pl-64">
        {/* Top Masthead Bar */}
        <header className="sticky top-0 z-20 flex h-14 items-center justify-between border-b border-stone-200/90 bg-[#F8F7F4]/95 px-4 backdrop-blur sm:px-6 lg:px-8">
          <div className="flex items-center gap-3">
            <Button
              variant="ghost"
              size="icon"
              className="lg:hidden"
              aria-label="Open navigation"
              onClick={() => setMobileOpen(true)}
            >
              <Menu className="h-4 w-4" />
            </Button>
            <div className="flex items-baseline gap-2.5">
              <span className="text-sm font-semibold tracking-tight text-stone-900">
                {activeNav.label}
              </span>
              <span className="hidden text-xs text-stone-500 sm:inline">
                {activeNav.shortDescription}
              </span>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <Badge variant="outline" className="hidden font-mono text-[10px] sm:inline-flex">
              SOLANA · MAINNET
            </Badge>
            <WalletAuthControl />
          </div>
        </header>

        {/* Page Container */}
        <main className="flex-1 px-4 py-6 sm:px-6 lg:px-8 lg:py-8">
          <div className="mx-auto max-w-6xl">{children}</div>
        </main>
      </div>
    </div>
  );
}
