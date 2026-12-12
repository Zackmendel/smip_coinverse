export interface NavItem {
  href: string;
  label: string;
  shortDescription: string;
  icon: "research" | "markets" | "intelligence" | "reports" | "review" | "workspace";
  status: "active" | "planned";
  phaseLabel?: string;
  adminOnly?: boolean;
}

export const NAV_ITEMS: NavItem[] = [
  {
    href: "/",
    label: "Research",
    shortDescription: "Daily Brief & editorial edition",
    icon: "research",
    status: "active",
  },
  {
    href: "/markets",
    label: "Markets",
    shortDescription: "Token & pool analytics",
    icon: "markets",
    status: "active",
  },
  {
    href: "/intelligence",
    label: "Intelligence",
    shortDescription: "Deterministic signals & news",
    icon: "intelligence",
    status: "active",
  },
  {
    href: "/reports",
    label: "Reports Archive",
    shortDescription: "Published briefs & mini-reports",
    icon: "reports",
    status: "active",
  },
  {
    href: "/review",
    label: "Review Desk",
    shortDescription: "Human approval & Telegram prep",
    icon: "review",
    status: "active",
    adminOnly: true,
  },
  {
    href: "/my-intelligence",
    label: "My Intelligence",
    shortDescription: "Subscriber watchlists & alerts",
    icon: "workspace",
    status: "planned",
    phaseLabel: "V2.6",
  },
];
