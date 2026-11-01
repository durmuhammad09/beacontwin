"use client";

import {
  Bell, Bot, Boxes, Calculator, ChartLine, ClipboardList, CreditCard, Database, FlaskConical, GitCompareArrows, Hourglass, Layers,
  LayoutDashboard, Leaf, Network, PackagePlus, Plug, Radar, Settings, ShoppingCart, Split, Target, TrendingUp, Truck, UserCog,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { Logo } from "@/components/brand/logo";
import { permissionsFor } from "@/lib/auth/user";
import { filterQuery, parseFilters } from "@/lib/filters";
import { APP_HOME } from "@/lib/safe-redirect";
import { NAV_GROUPS, NAV_ITEMS, isActive } from "@/lib/nav";
import { cn } from "@/lib/utils";

const ICONS: Record<string, LucideIcon> = {
  "layout-dashboard": LayoutDashboard,
  bell: Bell,
  boxes: Boxes,
  truck: Truck,
  hourglass: Hourglass,
  network: Network,
  radar: Radar,
  "chart-line": ChartLine,
  target: Target,
  "package-plus": PackagePlus,
  "shopping-cart": ShoppingCart,
  layers: Layers,
  "flask-conical": FlaskConical,
  "git-compare": GitCompareArrows,
  split: Split,
  bot: Bot,
  calculator: Calculator,
  leaf: Leaf,
  "trending-up": TrendingUp,
  database: Database,
  plug: Plug,
  "clipboard-list": ClipboardList,
  settings: Settings,
  "user-cog": UserCog,
  "credit-card": CreditCard,
};

export function Brand() {
  return (
    <div className="px-5 pb-2 pt-5">
      <Link href={APP_HOME} className="inline-flex rounded-md" aria-label="BeaconTwin home">
        <Logo />
      </Link>
    </div>
  );
}

/** The role-aware navigation, in groups. Links keep the global filters so a view survives navigation. */
export function SidebarNav({ role, onNavigate }: { role: string; onNavigate?: () => void }) {
  const pathname = usePathname();
  const search = useSearchParams();
  const permissions = permissionsFor(role);
  const query = filterQuery(parseFilters(search));
  const visible = NAV_ITEMS.filter((item) => item.visible(permissions));

  return (
    <nav aria-label="Main" className="flex-1 space-y-5 overflow-y-auto px-3 pb-6 pt-3">
      {NAV_GROUPS.map((group) => {
        const items = visible.filter((item) => item.group === group);
        if (!items.length) return null;
        const headingId = `nav-${group.toLowerCase()}`;
        return (
          <section key={group} aria-labelledby={headingId}>
            <h2 id={headingId} className="px-3 pb-1.5 text-[11px] font-bold uppercase tracking-[0.1em] text-muted-foreground">
              {group}
            </h2>
            <ul className="space-y-0.5">
              {items.map((item) => {
                const Icon = ICONS[item.icon] ?? LayoutDashboard;
                const active = isActive(item, pathname);
                return (
                  <li key={item.href}>
                    <Link
                      href={`${item.href}${item.filters.location || item.filters.dates ? query : ""}`}
                      onClick={onNavigate}
                      aria-current={active ? "page" : undefined}
                      className={cn(
                        "flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium text-foreground/80 transition-colors hover:bg-accent hover:text-accent-foreground",
                        active && "bg-accent font-bold text-accent-foreground",
                      )}
                    >
                      <Icon className="size-[18px] shrink-0" aria-hidden="true" />
                      {item.label}
                    </Link>
                  </li>
                );
              })}
            </ul>
          </section>
        );
      })}
    </nav>
  );
}
