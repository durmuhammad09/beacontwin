import type { Permissions } from "@/lib/auth/user";

export type NavGroup = "Monitor" | "Plan" | "Analyze" | "Settings";

export const NAV_GROUPS: NavGroup[] = ["Monitor", "Plan", "Analyze", "Settings"];

export interface NavItem {
  href: string;
  label: string;
  icon: string;
  group: NavGroup;
  /** Which global filters the page uses (the top bar only shows these). */
  filters: { location: boolean; dates: boolean };
  visible: (p: Permissions) => boolean;
}

const always = () => true;
const none = { location: false, dates: false };

export const NAV_ITEMS: NavItem[] = [
  { href: "/overview", label: "Overview", icon: "layout-dashboard", group: "Monitor", filters: { location: true, dates: true }, visible: always },
  { href: "/alerts", label: "Alerts", icon: "bell", group: "Monitor", filters: none, visible: always },
  { href: "/inventory-risk", label: "Inventory Risk", icon: "boxes", group: "Monitor", filters: { location: true, dates: false }, visible: always },
  { href: "/supplier-risk", label: "Supplier Risk", icon: "truck", group: "Monitor", filters: none, visible: always },
  { href: "/expiry-risk", label: "Expiry Risk", icon: "hourglass", group: "Monitor", filters: { location: true, dates: false }, visible: always },
  { href: "/network", label: "Supply Network", icon: "network", group: "Monitor", filters: none, visible: always },
  { href: "/signals", label: "External Signals", icon: "radar", group: "Monitor", filters: none, visible: always },
  { href: "/forecast", label: "Forecast", icon: "chart-line", group: "Plan", filters: { location: true, dates: true }, visible: always },
  { href: "/forecast-accuracy", label: "Forecast Accuracy", icon: "target", group: "Plan", filters: { location: true, dates: false }, visible: always },
  { href: "/replenishment", label: "Replenishment", icon: "package-plus", group: "Plan", filters: { location: true, dates: false }, visible: always },
  { href: "/purchasing", label: "Purchasing", icon: "shopping-cart", group: "Plan", filters: none, visible: always },
  { href: "/bom", label: "Bill of Materials", icon: "layers", group: "Plan", filters: { location: true, dates: false }, visible: always },
  { href: "/simulator", label: "Simulator", icon: "flask-conical", group: "Plan", filters: { location: true, dates: false }, visible: always },
  { href: "/scenarios", label: "Scenarios", icon: "git-compare", group: "Plan", filters: none, visible: always },
  { href: "/alternative-suppliers", label: "Alternative Suppliers", icon: "split", group: "Plan", filters: { location: true, dates: false }, visible: always },
  { href: "/ai-analyst", label: "AI Analyst", icon: "bot", group: "Analyze", filters: none, visible: always },
  { href: "/landed-cost", label: "Landed Cost & Tariffs", icon: "calculator", group: "Analyze", filters: { location: true, dates: false }, visible: always },
  { href: "/esg", label: "ESG & Emissions", icon: "leaf", group: "Analyze", filters: none, visible: always },
  { href: "/roi", label: "Executive ROI", icon: "trending-up", group: "Analyze", filters: none, visible: always },
  { href: "/data", label: "Data Management", icon: "database", group: "Settings", filters: none, visible: always },
  { href: "/integrations", label: "Integrations", icon: "plug", group: "Settings", filters: none, visible: always },
  { href: "/admin", label: "Administration", icon: "settings", group: "Settings", filters: { location: false, dates: true }, visible: (p) => p.canAdmin },
  { href: "/billing", label: "Billing", icon: "credit-card", group: "Settings", filters: none, visible: (p) => p.canOwn },
  { href: "/account", label: "My account", icon: "user-cog", group: "Settings", filters: none, visible: always },
];

export function isActive(item: NavItem, pathname: string): boolean {
  return pathname === item.href || pathname.startsWith(`${item.href}/`);
}

export function navFor(pathname: string): NavItem | undefined {
  return NAV_ITEMS.find((item) => isActive(item, pathname));
}
