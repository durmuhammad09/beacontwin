"use client";

import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { CoverageHistogram } from "@/components/charts/coverage-histogram";
import { RiskBarChart } from "@/components/charts/risk-bar-chart";
import { DataTable, type Column } from "@/components/data-table";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { RiskBadge } from "@/components/risk-badge";
import { EmptyState, QueryBoundary } from "@/components/states";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useFilters } from "@/hooks/use-filters";
import { get } from "@/lib/api/client";
import type { InventoryLocationRisk, InventoryRiskRow } from "@/lib/api/types";
import { normalizeRisk, RISK_ORDER, riskCounts, riskRank } from "@/lib/risk";
import { formatNumber, num } from "@/lib/utils";

const columns = (network: boolean): Column<InventoryRiskRow>[] => [
  { key: "code", header: "Code", cell: (r) => r.product_code, sort: (r) => r.product_code },
  { key: "name", header: "Product", cell: (r) => r.product_name, sort: (r) => r.product_name },
  { key: "oh", header: "On hand", align: "right", cell: (r) => formatNumber(r.on_hand), sort: (r) => num(r.on_hand) },
  { key: "res", header: "Reserved", align: "right", cell: (r) => formatNumber(r.reserved), sort: (r) => num(r.reserved) },
  { key: "av", header: "Available", align: "right", cell: (r) => formatNumber(r.available), sort: (r) => num(r.available) },
  { key: "dd", header: "Daily demand", align: "right", cell: (r) => formatNumber(r.daily_demand, 1), sort: (r) => num(r.daily_demand) },
  { key: "cov", header: "Coverage (days)", align: "right", cell: (r) => formatNumber(r.coverage_days, 1), sort: (r) => num(r.coverage_days) },
  { key: "sup", header: "Supplier", cell: (r) => r.supplier_name ?? "\u2014", sort: (r) => r.supplier_name },
  { key: "lt", header: "Lead time", align: "right", cell: (r) => formatNumber(r.lead_time, 1), sort: (r) => num(r.lead_time) },
  { key: "risk", header: "Coverage risk", cell: (r) => <RiskBadge risk={r.risk} />, sort: (r) => riskRank(r.risk) },
  { key: "so", header: "Stockout risk", cell: (r) => <RiskBadge risk={r.stockout_risk} />, sort: (r) => riskRank(r.stockout_risk) },
  network
    ? { key: "short", header: "Locations at risk", align: "right", cell: (r) => (r.locations_at_risk ? `${r.locations_at_risk}` : ""), sort: (r) => r.locations_at_risk ?? 0 }
    : { key: "est", header: "Demand estimated", cell: (r) => (r.demand_estimated ? "Yes" : "No") },
  { key: "why", header: "Why", cell: (r) => r.stockout_reason ?? "", className: "min-w-64" },
];

interface DetailRow extends InventoryLocationRisk {
  product_code: string;
  product_name: string;
}

const detailColumns: Column<DetailRow>[] = [
  { key: "code", header: "Code", cell: (r) => r.product_code },
  { key: "name", header: "Product", cell: (r) => r.product_name },
  { key: "loc", header: "Location", cell: (r) => r.location_code },
  { key: "av", header: "Available", align: "right", cell: (r) => formatNumber(r.available) },
  { key: "dd", header: "Daily demand", align: "right", cell: (r) => formatNumber(r.daily_demand, 1) },
  { key: "cov", header: "Coverage (days)", align: "right", cell: (r) => formatNumber(r.coverage_days, 1) },
  { key: "so", header: "Stockout risk", cell: (r) => <RiskBadge risk={r.stockout_risk} /> },
  { key: "est", header: "Demand estimated", cell: (r) => (r.demand_estimated ? "Yes" : "No") },
  { key: "why", header: "Why", cell: (r) => r.stockout_reason ?? "", className: "min-w-64" },
];

function InventoryRisk({ rows, network }: { rows: InventoryRiskRow[]; network: boolean }) {
  const stockout = riskCounts(rows, (r) => r.stockout_risk);
  const coverage = riskCounts(rows, (r) => r.risk);
  const [selected, setSelected] = useState<string[] | null>(null);
  const [search, setSearch] = useState("");

  const active = useMemo(
    () => selected ?? (stockout.HIGH + stockout.MEDIUM + stockout.CRITICAL > 0 ? ["CRITICAL", "HIGH", "MEDIUM"] : []),
    [selected, stockout.HIGH, stockout.MEDIUM, stockout.CRITICAL],
  );

  const view = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return rows
      .filter((r) => active.length === 0 || active.includes(normalizeRisk(r.stockout_risk)))
      .filter((r) => !needle || [r.product_code, r.product_name, r.supplier_name ?? ""].some((v) => v.toLowerCase().includes(needle)))
      .sort((a, b) => riskRank(a.stockout_risk) - riskRank(b.stockout_risk) || (num(a.coverage_days) ?? Infinity) - (num(b.coverage_days) ?? Infinity));
  }, [rows, active, search]);

  const details: DetailRow[] = useMemo(
    () =>
      network
        ? view.flatMap((p) =>
            (p.locations ?? [])
              .filter((l) => ["HIGH", "MEDIUM", "CRITICAL"].includes(normalizeRisk(l.overall_risk)))
              .map((l) => ({ ...l, product_code: p.product_code, product_name: p.product_name })),
          )
        : [],
    [view, network],
  );

  const toggle = (level: string) => setSelected(active.includes(level) ? active.filter((l) => l !== level) : [...active, level]);

  return (
    <div className="space-y-6">
      <section aria-label="Key figures" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard label="Stockout risk high" value={formatNumber(stockout.HIGH + stockout.CRITICAL)} />
        <KpiCard label="Stockout risk medium" value={formatNumber(stockout.MEDIUM)} />
        <KpiCard label="Low coverage (high)" value={formatNumber(coverage.HIGH + coverage.CRITICAL)} />
        <KpiCard label="No supplier assigned" value={formatNumber(stockout.UNKNOWN)} />
      </section>

      <section aria-label="Charts" className="grid gap-4 lg:grid-cols-2">
        <RiskBarChart title="Stockout before replenishment" counts={stockout} />
        <CoverageHistogram values={rows.map((r) => num(r.coverage_days)).filter((v): v is number => v !== null)} />
      </section>

      <Card>
        <CardHeader>
          <CardTitle>Products</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex flex-wrap items-end gap-6">
            <fieldset>
              <legend className="mb-2 text-sm font-medium">Stockout risk</legend>
              <div className="flex flex-wrap gap-x-4 gap-y-2">
                {RISK_ORDER.map((level) => (
                  <label key={level} className="flex items-center gap-2 text-sm">
                    <input type="checkbox" className="size-4 accent-[var(--primary)]" checked={active.includes(level)} onChange={() => toggle(level)} />
                    {level.charAt(0) + level.slice(1).toLowerCase()} ({stockout[level]})
                  </label>
                ))}
              </div>
            </fieldset>
            <div className="min-w-60 flex-1 space-y-1.5">
              <Label htmlFor="inv-search">Search product or supplier</Label>
              <Input id="inv-search" type="search" value={search} onChange={(e) => setSearch(e.target.value)} />
            </div>
          </div>
          <p className="text-sm text-muted-foreground" aria-live="polite">
            {view.length.toLocaleString("en-US")} of {rows.length.toLocaleString("en-US")} products
          </p>
          <DataTable caption="Inventory risk by product" columns={columns(network)} rows={view} rowKey={(r) => r.product_id} emptyMessage="No products match these filters." maxHeightClass="max-h-[36rem]" />
        </CardContent>
      </Card>

      {details.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Location detail: {details.length} product-location combination(s) at risk</CardTitle>
          </CardHeader>
          <CardContent>
            <DataTable caption="Product-location combinations at risk" columns={detailColumns} rows={details} rowKey={(r, i) => `${r.product_code}-${r.location_code}-${i}`} />
            <p className="mt-2 text-xs text-muted-foreground">
              Demand estimated: no demand history at that location yet; it receives a share of the product&apos;s unattributed demand, split by on-hand stock.
            </p>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

export function InventoryRiskPage() {
  const { filters } = useFilters();
  const query = useQuery({
    queryKey: ["inventory-risk", filters.locationId],
    queryFn: () => get<InventoryRiskRow[]>("/inventory-risk", { location_id: filters.locationId }),
  });

  return (
    <>
      <PageHeader title="Inventory risk" description="Coverage risk (days of stock) and stockout risk (will stock last until a new order arrives?)." />
      <QueryBoundary query={query}>
        {(rows) =>
          rows.length === 0 ? (
            <EmptyState title="No products to show" description={filters.locationId ? "No products are stocked or sold at this location yet." : "Add products in Data Management first."} />
          ) : (
            <InventoryRisk rows={rows} network={filters.locationId === null} />
          )
        }
      </QueryBoundary>
    </>
  );
}