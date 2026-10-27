"use client";

import {
  Bot, Boxes, ChartLine, CreditCard, Database, FlaskConical, LayoutDashboard, PackagePlus, Settings, Split, Truck,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { permissionsFor } from "@/lib/auth/user";
import { NAV_ITEMS } from "@/lib/nav";
import { cn } from "@/lib/utils";
import { filterQuery, parseFilters } from "@/lib/filters";
import { useSearchParams } from "next/navigation";

const ICONS: Record<string, LucideIcon> = {
  "layout-dashboard": LayoutDashboard,
  boxes: Boxes,
  truck: Truck,
  "chart-line": ChartLine,
  "package-plus": PackagePlus,
  "flask-conical": FlaskConical,
  split: Split,
  bot: Bot,
  database: Database,
  settings: Settings,
  "credit-card": CreditCard,
};

export function Brand() {
  return (
    <div className="px-4 py-4">
      <p className="text-base font-bold leading-tight">Supply Chain</p>
      <p className="text-xs text-muted-foreground">Digital Twin Control Tower</p>
    </div>
  );
}

/** The role-aware navigation. Links keep the global filters so a view survives navigation. */
export function SidebarNav({ role, onNavigate }: { role: string; onNavigate?: () => void }) {
  const pathname = usePathname();
  const search = useSearchParams();
  const permissions = permissionsFor(role);
  const query = filterQuery(parseFilters(search));

  return (
    <nav aria-label="Main" className="flex-1 overflow-y-auto px-2 pb-4">
      <ul className="space-y-1">
        {NAV_ITEMS.filter((item) => item.visible(permissions)).map((item) => {
          const Icon = ICONS[item.icon] ?? LayoutDashboard;
          const active = item.href === "/" ? pathname === "/" : pathname === item.href || pathname.startsWith(`${item.href}/`);
          return (
            <li key={item.href}>
              <Link
                href={`${item.href}${item.filters.location || item.filters.dates ? query : ""}`}
                onClick={onNavigate}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium hover:bg-accent hover:text-accent-foreground",
                  active && "bg-accent text-accent-foreground",
                )}
              >
                <Icon className="size-4 shrink-0" aria-hidden="true" />
                {item.label}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}