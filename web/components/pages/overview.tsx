"use client";

import { useQuery } from "@tanstack/react-query";
import { Boxes, CalendarClock, Landmark, PackagePlus, ShieldAlert, ShoppingCart, Truck, Wallet } from "lucide-react";
import { RiskBarChart } from "@/components/charts/risk-bar-chart";
import { RiskTrendChart } from "@/components/charts/trend-chart";
import { DataTable, type Column } from "@/components/data-table";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { RiskBadge } from "@/components/risk-badge";
import { EmptyState, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { useFilters } from "@/hooks/use-filters";
import { get } from "@/lib/api/client";
import type { BiLocationRow, BusinessIntelligence, HighRiskSupplierRow, SnapshotSummaryPoint, TopRiskRow } from "@/lib/api/types";
import { inRange, rangeDays } from "@/lib/filters";
import { riskRank } from "@/lib/risk";
import { formatMoney, formatNumber, formatPercent, num } from "@/lib/utils";

const topRiskColumns: Column<TopRiskRow>[] = [
  { key: "code", header: "Code", cell: (r) => r.product_code, sort: (r) => r.product_code },
  { key: "name", header: "Product", cell: (r) => r.product_name, sort: (r) => r.product_name },
  { key: "inv", header: "Inventory", align: "right", cell: (r) => formatNumber(r.inventory), sort: (r) => num(r.inventory) },
  { key: "dd", header: "Daily demand", align: "right", cell: (r) => formatNumber(r.daily_demand, 1), sort: (r) => num(r.daily_demand) },
  { key: "cov", header: "Coverage (days)", align: "right", cell: (r) => formatNumber(r.coverage_days, 1), sort: (r) => num(r.coverage_days) },
  { key: "sup", header: "Supplier", cell: (r) => r.supplier_name ?? "\u2014", sort: (r) => r.supplier_name },
  { key: "lt", header: "Lead time", align: "right", cell: (r) => formatNumber(r.lead_time, 1), sort: (r) => num(r.lead_time) },
  { key: "risk", header: "Risk", cell: (r) => <RiskBadge risk={r.overall_risk} />, sort: (r) => riskRank(r.overall_risk) },
  { key: "why", header: "Why", cell: (r) => r.stockout_reason ?? "", className: "min-w-64" },
];

const supplierColumns: Column<HighRiskSupplierRow>[] = [
  { key: "name", header: "Supplier", cell: (r) => r.supplier_name, sort: (r) => r.supplier_name },
  { key: "loc", header: "Location", cell: (r) => r.location ?? "\u2014" },
  { key: "lt", header: "Lead time", align: "right", cell: (r) => formatNumber(r.lead_time, 1), sort: (r) => num(r.lead_time) },
  {
    key: "rel",
    header: "Reliability",
    cell: (r) => (
      <div className="flex min-w-32 items-center gap-2">
        <Progress value={(num(r.reliability) ?? 0) * 100} label={`Reliability of ${r.supplier_name}`} className="w-20" />
        <span className="tabular-nums">{formatPercent(r.reliability)}</span>
      </div>
    ),
    sort: (r) => num(r.reliability),
  },
  { key: "prod", header: "Products", align: "right", cell: (r) => formatNumber(r.products_supplied), sort: (r) => num(r.products_supplied) },
  { key: "why", header: "Why", cell: (r) => r.reason ?? "", className: "min-w-64" },
];

const locationColumns: Column<BiLocationRow>[] = [
  { key: "code", header: "Code", cell: (r) => `${r.location_code}${r.is_default ? " (default)" : ""}`, sort: (r) => r.location_code },
  { key: "name", header: "Location", cell: (r) => r.location_name },
  { key: "type", header: "Type", cell: (r) => r.type },
  { key: "city", header: "City", cell: (r) => [r.city, r.country].filter(Boolean).join(", ") || "\u2014" },
  { key: "products", header: "Products", align: "right", cell: (r) => formatNumber(r.products), sort: (r) => num(r.products) },
  { key: "units", header: "Units", align: "right", cell: (r) => formatNumber(r.on_hand_units), sort: (r) => num(r.on_hand_units) },
  { key: "value", header: "Stock value", align: "right", cell: (r) => formatNumber(r.stock_value), sort: (r) => num(r.stock_value) },
  { key: "so", header: "Stockout high", align: "right", cell: (r) => formatNumber(r.stockout_high), sort: (r) => num(r.stockout_high) },
  { key: "cv", header: "Low coverage", align: "right", cell: (r) => formatNumber(r.coverage_high), sort: (r) => num(r.coverage_high) },
  { key: "ro", header: "Reorder now", align: "right", cell: (r) => formatNumber(r.reorder_now), sort: (r) => num(r.reorder_now) },
];

function Overview({ bi }: { bi: BusinessIntelligence }) {
  const { filters } = useFilters();
  const trend = useQuery({
    queryKey: ["risk-trend", rangeDays(filters)],
    queryFn: () => get<SnapshotSummaryPoint[]>("/risk-snapshots/summary", { days: rangeDays(filters) }),
  });

  const k = bi.kpis;
  const base = k.base_currency ?? "";
  const units = num(k.total_inventory_units);
  const demand = num(k.total_daily_demand);
  const coverage = units !== null && demand ? units / demand : null;
  const estimated = (k.products_valued_at_price ?? 0) + (k.open_orders_cost_estimated ?? 0);
  const points = (trend.data ?? []).filter((p) => inRange(p.snapshot_date, filters));

  if (k.products === 0) {
    return <EmptyState title="No products yet" description="Add suppliers and products in Data Management to get started." />;
  }

  return (
    <div className="space-y-6">
      <section aria-label="Key figures" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard label="Overall risk" value={<RiskBadge risk={bi.overall_risk} />} icon={<ShieldAlert />} />
        <KpiCard label="Products" value={formatNumber(k.products)} icon={<Boxes />} />
        <KpiCard label={`Stock value at cost${base ? ` (${base})` : ""}`} value={formatNumber(k.total_inventory_value)} hint={`At selling price: ${formatNumber(k.total_inventory_value_at_price)} ${base}`} icon={<Wallet />} />
        <KpiCard
          label={`Working capital${base ? ` (${base})` : ""}`}
          value={formatNumber(k.working_capital)}
          hint={`Stock plus open orders (${formatMoney(k.open_order_value, base)})${estimated ? `; ${estimated} item(s) have no recorded cost and are estimated` : ""}`}
          icon={<Landmark />}
        />
        <KpiCard label="Suppliers" value={formatNumber(k.suppliers)} icon={<Truck />} />
        <KpiCard label="Average coverage" value={coverage !== null ? `${coverage.toFixed(1)} days` : "\u2014"} icon={<CalendarClock />} />
        <KpiCard label="Reorder now" value={formatNumber(k.reorder_now)} icon={<PackagePlus />} />
        <KpiCard label="Open purchase orders" value={formatNumber(k.open_purchase_orders)} icon={<ShoppingCart />} />
        {bi.scope === "network" && (k.locations ?? 1) > 1 && (
          <>
            <KpiCard label="Locations" value={formatNumber(k.locations)} />
            <KpiCard label="Short at a location" value={formatNumber(k.imbalanced_products)} hint="Enough stock network-wide but HIGH risk at some location" />
          </>
        )}
      </section>

      <Alert variant="info">
        <AlertDescription className="mt-0">{bi.summary}</AlertDescription>
      </Alert>

      {bi.by_location && bi.by_location.length > 1 && (
        <Card>
          <CardHeader>
            <CardTitle>By location</CardTitle>
          </CardHeader>
          <CardContent>
            <DataTable caption="Inventory position by location" columns={locationColumns} rows={bi.by_location} rowKey={(r) => r.location_code} />
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Recommended actions</CardTitle>
        </CardHeader>
        <CardContent>
          {bi.recommendations.length ? (
            <ul className="list-disc space-y-1 pl-5 text-sm">
              {bi.recommendations.map((r, i) => (
                <li key={i}>{r}</li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-muted-foreground">No actions needed right now.</p>
          )}
        </CardContent>
      </Card>

      <section aria-label="Risk distributions" className="grid gap-4 lg:grid-cols-3">
        <RiskBarChart title="Inventory coverage risk" counts={bi.distributions.inventory_risk} />
        <RiskBarChart title="Stockout before replenishment" counts={bi.distributions.stockout_risk} />
        <RiskBarChart title="Supplier risk" counts={bi.distributions.supplier_risk} />
      </section>

      {trend.isPending ? (
        <div className="h-72 animate-pulse rounded-lg bg-muted" aria-hidden="true" />
      ) : points.length > 1 ? (
        <RiskTrendChart points={points} />
      ) : (
        <Card>
          <CardHeader>
            <CardTitle>Risk over time</CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-sm text-muted-foreground">
              {trend.isError ? "The history could not be loaded." : "Not enough nightly snapshots in this date range yet. Snapshots are taken every night."}
            </p>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Most urgent products</CardTitle>
        </CardHeader>
        <CardContent>
          {bi.top_risks.length === 0 ? (
            <Alert variant="success">
              <AlertDescription className="mt-0">No products at risk.</AlertDescription>
            </Alert>
          ) : (
            <DataTable caption="Most urgent products" columns={topRiskColumns} rows={bi.top_risks} rowKey={(r) => r.product_code} />
          )}
        </CardContent>
      </Card>

      {bi.high_risk_suppliers.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>High-risk suppliers</CardTitle>
          </CardHeader>
          <CardContent>
            <DataTable caption="High-risk suppliers" columns={supplierColumns} rows={bi.high_risk_suppliers} rowKey={(r) => r.supplier_name} />
          </CardContent>
        </Card>
      )}
    </div>
  );
}

export function OverviewPage() {
  const { filters } = useFilters();
  const query = useQuery({
    queryKey: ["business-intelligence", filters.locationId],
    queryFn: () => get<BusinessIntelligence>("/business-intelligence", { location_id: filters.locationId }),
  });

  return (
    <>
      <PageHeader title="Executive overview" description="Inventory, supplier and replenishment position." />
      <QueryBoundary query={query}>{(bi) => <Overview bi={bi} />}</QueryBoundary>
    </>
  );
}