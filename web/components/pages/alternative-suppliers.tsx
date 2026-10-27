"use client";

import { useQuery } from "@tanstack/react-query";
import { CircleCheck, CircleX } from "lucide-react";
import { useId, useState } from "react";
import { DataTable, type Column } from "@/components/data-table";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { ProductPicker, useProducts } from "@/components/product-picker";
import { RiskBadge } from "@/components/risk-badge";
import { EmptyState, ErrorState, PageSkeleton } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import { useFilters } from "@/hooks/use-filters";
import { post } from "@/lib/api/client";
import type { AlternativeSuppliersResult, SupplierOption } from "@/lib/api/types";
import { usePermissions } from "@/lib/auth/user";
import { formatMoney, formatNumber, formatPercent, num } from "@/lib/utils";
import { riskRank } from "@/lib/risk";

function delta(value: SupplierOption["unit_cost_vs_current"]): string {
  const n = num(value);
  if (n === null) return "\u2014";
  return `${n > 0 ? "+" : ""}${formatNumber(n, 2)}`;
}

export function AlternativeSuppliersPage() {
  const { filters } = useFilters();
  const { canAdmin } = usePermissions();
  const products = useProducts();
  const ids = { lead: useId(), leadOn: useId(), rel: useId(), relOn: useId() };
  const [productId, setProductId] = useState<number | null>(null);
  const [limitLead, setLimitLead] = useState(false);
  const [maxLead, setMaxLead] = useState(7);
  const [limitRel, setLimitRel] = useState(false);
  const [minRel, setMinRel] = useState(0.9);

  const payload = {
    product_id: productId,
    location_id: filters.locationId,
    ...(limitLead ? { max_lead_time: maxLead } : {}),
    ...(limitRel ? { min_reliability: minRel } : {}),
  };

  const query = useQuery({
    queryKey: ["alternative-suppliers", payload],
    queryFn: () => post<AlternativeSuppliersResult>("/find-alternative-suppliers", payload),
    enabled: productId !== null,
  });

  const base = query.data?.base_currency ?? "";
  const columns: Column<SupplierOption>[] = [
    { key: "s", header: "Supplier", cell: (r) => r.supplier_name, sort: (r) => r.supplier_name },
    { key: "sku", header: "Supplier SKU", cell: (r) => r.supplier_sku ?? "\u2014" },
    { key: "uc", header: "Unit cost", align: "right", cell: (r) => formatMoney(r.unit_cost, r.currency), sort: (r) => num(r.unit_cost) },
    { key: "lc", header: `Landed unit cost (${base})`, align: "right", cell: (r) => formatNumber(r.effective_unit_cost, 2), sort: (r) => num(r.effective_unit_cost) },
    { key: "dc", header: `Cost vs current (${base})`, align: "right", cell: (r) => delta(r.unit_cost_vs_current), sort: (r) => num(r.unit_cost_vs_current) },
    { key: "moq", header: "MOQ", align: "right", cell: (r) => formatNumber(r.moq) },
    { key: "mul", header: "Multiple", align: "right", cell: (r) => formatNumber(r.order_multiple) },
    { key: "lt", header: "Lead time", align: "right", cell: (r) => formatNumber(r.lead_time, 1), sort: (r) => num(r.lead_time) },
    { key: "dl", header: "Lead time vs current", align: "right", cell: (r) => delta(r.lead_time_vs_current), sort: (r) => num(r.lead_time_vs_current) },
    {
      key: "rel",
      header: "Reliability",
      cell: (r) => (
        <div className="flex min-w-32 items-center gap-2">
          <Progress value={(num(r.reliability) ?? 0) * 100} label={`Reliability of ${r.supplier_name}`} className="w-16" />
          <span className="tabular-nums">{formatPercent(r.reliability)}</span>
        </div>
      ),
      sort: (r) => num(r.reliability),
    },
    { key: "risk", header: "Risk", cell: (r) => <RiskBadge risk={r.risk} />, sort: (r) => riskRank(r.risk) },
    { key: "score", header: "Score", align: "right", cell: (r) => formatNumber(r.score, 0), sort: (r) => num(r.score) },
    {
      key: "arr",
      header: "Arrives before stockout",
      cell: (r) =>
        r.arrives_before_stockout ? (
          <span className="inline-flex items-center gap-1">
            <CircleCheck className="size-4 text-[var(--chart-low)]" aria-hidden="true" />
            Yes
          </span>
        ) : (
          <span className="inline-flex items-center gap-1">
            <CircleX className="size-4 text-[var(--chart-high)]" aria-hidden="true" />
            No
          </span>
        ),
      sort: (r) => (r.arrives_before_stockout ? 1 : 0),
    },
  ];

  const current = query.data?.current_supplier;
  const coverage = query.data?.coverage_days;

  return (
    <>
      <PageHeader title="Alternative suppliers" description="Other suppliers with an active offer for a product, ranked by reliability, speed and landed cost." />
      {products.isPending ? (
        <PageSkeleton kpis={0} blocks={1} />
      ) : products.isError ? (
        <ErrorState error={products.error} onRetry={() => products.refetch()} />
      ) : products.data.length === 0 ? (
        <EmptyState title="No products yet" description="Add products in Data Management first." />
      ) : (
        <div className="space-y-6">
          <Card>
            <CardContent className="space-y-5 pt-5">
              <ProductPicker products={products.data} value={productId} onChange={setProductId} />
              <div className="grid gap-5 md:grid-cols-2">
                <div className="space-y-2">
                  <label htmlFor={ids.leadOn} className="flex items-center gap-2 text-sm font-medium">
                    <input id={ids.leadOn} type="checkbox" className="size-4 accent-[var(--primary)]" checked={limitLead} onChange={(e) => setLimitLead(e.target.checked)} />
                    Limit lead time
                  </label>
                  <Label htmlFor={ids.lead}>Max lead time (days)</Label>
                  <Input id={ids.lead} type="number" min={0} step={0.5} disabled={!limitLead} value={maxLead} onChange={(e) => setMaxLead(Math.max(0, Number(e.target.value) || 0))} />
                </div>
                <div className="space-y-2">
                  <label htmlFor={ids.relOn} className="flex items-center gap-2 text-sm font-medium">
                    <input id={ids.relOn} type="checkbox" className="size-4 accent-[var(--primary)]" checked={limitRel} onChange={(e) => setLimitRel(e.target.checked)} />
                    Require minimum reliability
                  </label>
                  <Label htmlFor={ids.rel}>Minimum reliability: {formatPercent(minRel)}</Label>
                  <input id={ids.rel} type="range" min={0} max={1} step={0.01} disabled={!limitRel} value={minRel} onChange={(e) => setMinRel(Number(e.target.value))} className="w-full accent-[var(--primary)]" />
                </div>
              </div>
            </CardContent>
          </Card>

          {productId === null && <EmptyState title="Choose a product" description="Pick a product to see who else can supply it." />}
          {productId !== null && query.isPending && <PageSkeleton kpis={3} blocks={1} />}
          {query.isError && <ErrorState error={query.error} onRetry={() => query.refetch()} />}

          {query.data && (
            <div className="space-y-6">
              <section aria-label="Current supplier" className="grid gap-4 sm:grid-cols-3">
                <KpiCard label="Current supplier" value={current ? current.supplier_name : "None assigned"} />
                <KpiCard label={`Current unit cost${base ? ` (${base})` : ""}`} value={current ? formatNumber(current.unit_cost_base, 2) : "\u2014"} hint={current?.cost_note ?? undefined} />
                <KpiCard label="Stock coverage" value={coverage !== null && coverage !== undefined ? `${coverage.toFixed(1)} days` : "No demand"} />
              </section>
              {current && (
                <p className="text-sm text-muted-foreground">
                  Current: {formatNumber(current.lead_time, 1)}-day lead time, {formatPercent(current.reliability)} reliability
                  {num(current.moq) ? `, MOQ ${formatNumber(current.moq)}` : ""}
                  {num(current.order_multiple) ? `, multiple of ${formatNumber(current.order_multiple)}` : ""}.
                </p>
              )}
              {query.data.alternative_suppliers.length === 0 ? (
                <EmptyState
                  title="No other supplier matches"
                  description={query.data.message ?? "No other supplier matches these criteria."}
                  action={canAdmin ? <p className="text-sm text-muted-foreground">Add offers in Data Management, or import them in bulk.</p> : undefined}
                />
              ) : (
                <>
                  <DataTable caption="Alternative suppliers" columns={columns} rows={query.data.alternative_suppliers} rowKey={(r, i) => r.supplier_id ?? `${r.supplier_name}-${i}`} />
                  <Alert variant="info">
                    <AlertDescription className="mt-0">
                      Score = 50% reliability + 30% speed + 20% landed cost. Landed unit cost is the cost of the order you would actually place (after MOQ and order-multiple rounding) divided by the quantity needed, converted to the base currency with the rates in Administration. Offers without a cost or exchange rate score 0 on cost.
                    </AlertDescription>
                  </Alert>
                </>
              )}
            </div>
          )}
        </div>
      )}
    </>
  );
}