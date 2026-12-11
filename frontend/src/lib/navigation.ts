export interface NavItem {
  href: string;
  label: string;
  shortDescription: string;
  icon: "overview" | "markets" | "intelligence" | "reports" | "review";
  status: "active" | "planned";
  phaseLabel?: string;
}

export const NAV_ITEMS: NavItem[] = [
  {
    href: "/",
    label: "Overview",
    shortDescription: "Solana market & liquidity snapshot",
    icon: "overview",
    status: "active",
  },
  {
    href: "/markets",
    label: "Markets",
    shortDescription: "Token & pool intelligence",
    icon: "markets",
    status: "active",
  },
  {
    href: "/intelligence",
    label: "Intelligence Feed",
    shortDescription: "Deterministic signals & news",
    icon: "intelligence",
    status: "active",
  },
  {
    href: "/reports",
    label: "Research Reports",
    shortDescription: "Evidence-backed AI briefs",
    icon: "reports",
    status: "active",
  },
  {
    href: "/review",
    label: "Review Desk",
    shortDescription: "Human approval & Telegram prep",
    icon: "review",
    status: "active",
  },
];
