import type { Permissions } from "@/lib/auth/user";

export interface NavItem {
  href: string;
  label: string;
  icon: string;
  /** Which global filters the page uses (the top bar only shows these). */
  filters: { location: boolean; dates: boolean };
  visible: (p: Permissions) => boolean;
}

const always = () => true;

export const NAV_ITEMS: NavItem[] = [
  { href: "/", label: "Overview", icon: "layout-dashboard", filters: { location: true, dates: true }, visible: always },
  { href: "/inventory-risk", label: "Inventory Risk", icon: "boxes", filters: { location: true, dates: false }, visible: always },
  { href: "/supplier-risk", label: "Supplier Risk", icon: "truck", filters: { location: false, dates: false }, visible: always },
  { href: "/forecast", label: "Forecast", icon: "chart-line", filters: { location: true, dates: true }, visible: always },
  { href: "/replenishment", label: "Replenishment", icon: "package-plus", filters: { location: true, dates: false }, visible: always },
  { href: "/simulator", label: "Simulator", icon: "flask-conical", filters: { location: true, dates: false }, visible: always },
  { href: "/alternative-suppliers", label: "Alternative Suppliers", icon: "split", filters: { location: true, dates: false }, visible: always },
  { href: "/ai-analyst", label: "AI Analyst", icon: "bot", filters: { location: false, dates: false }, visible: always },
  { href: "/data", label: "Data Management", icon: "database", filters: { location: false, dates: false }, visible: always },
  { href: "/admin", label: "Administration", icon: "settings", filters: { location: false, dates: true }, visible: (p) => p.canAdmin },
  { href: "/billing", label: "Billing", icon: "credit-card", filters: { location: false, dates: false }, visible: (p) => p.canOwn },
];

export function navFor(pathname: string): NavItem | undefined {
  return NAV_ITEMS.find((item) => (item.href === "/" ? pathname === "/" : pathname === item.href || pathname.startsWith(`${item.href}/`)));
}