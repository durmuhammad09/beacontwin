"use client";

import { useQuery } from "@tanstack/react-query";
import { SupplierScatter } from "@/components/charts/supplier-scatter";
import { DataTable, type Column } from "@/components/data-table";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { RiskBadge } from "@/components/risk-badge";
import { ErrorState, EmptyState, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { get } from "@/lib/api/client";
import type { SupplierConcentration, SupplierRiskRow } from "@/lib/api/types";
import { normalizeRisk, riskCounts, riskRank } from "@/lib/risk";
import { formatNumber, formatPercent, num } from "@/lib/utils";

const columns: Column<SupplierRiskRow>[] = [
  { key: "name", header: "Supplier", cell: (r) => r.supplier_name, sort: (r) => r.supplier_name },
  { key: "loc", header: "Location", cell: (r) => r.location ?? "\u2014" },
  { key: "lt", header: "Lead time (days)", align: "right", cell: (r) => formatNumber(r.lead_time, 1), sort: (r) => num(r.lead_time) },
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
  { key: "pref", header: "Preferred for", align: "right", cell: (r) => formatNumber(r.products_supplied), sort: (r) => r.products_supplied },
  { key: "off", header: "Offers", align: "right", cell: (r) => formatNumber(r.products_offered), sort: (r) => num(r.products_offered) },
  { key: "score", header: "Score (0-100)", align: "right", cell: (r) => formatNumber(r.risk_score, 0), sort: (r) => num(r.risk_score) },
  { key: "ext", header: "External risk", align: "right", cell: (r) => formatNumber(r.external_risk_score, 0), sort: (r) => num(r.external_risk_score) },
  { key: "risk", header: "Risk", cell: (r) => <RiskBadge risk={r.risk} />, sort: (r) => riskRank(r.risk) },
  { key: "why", header: "Why", cell: (r) => r.reason ?? "", className: "min-w-64" },
];

function Concentration() {
  const query = useQuery({ queryKey: ["supplier-concentration"], queryFn: () => get<SupplierConcentration>("/supplier-concentration") });
  if (query.isPending) return <div className="h-48 animate-pulse rounded-lg bg-muted" aria-hidden="true" />;
  if (query.isError) return <ErrorState error={query.error} onRetry={() => query.refetch()} />;

  const data = query.data;
  const s = data.summary;
  if (!s.sourced_products) {
    return <EmptyState title="No concentration data" description="No product has a supplier yet." />;
  }

  return (
    <div className="space-y-4">
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard label="Concentration risk" value={<RiskBadge risk={s.concentration_risk} />} />
        <KpiCard
          label="Top supplier share of spend"
          value={formatPercent(s.top_supplier_spend_share)}
          hint={`${s.top_supplier_name ?? ""}. High at ${formatPercent(data.thresholds.high_share)}, medium at ${formatPercent(data.thresholds.medium_share)}.`}
        />
        <KpiCard label="Single-sourced products" value={formatNumber(s.single_source_skus)} hint="Products with only one active supplier offer" />
        <KpiCard label="Spend on single-sourced products" value={formatPercent(s.single_source_spend_share)} hint={`Concentration index (HHI) ${formatNumber(s.hhi)} of 10,000; above 2,500 is usually considered concentrated.`} />
      </div>
      <p className="text-sm text-muted-foreground">
        Estimated annual spend: {formatNumber(s.total_estimated_annual_spend)} {data.base_currency} (daily demand x 365 x unit cost of the supplier each product is bought from).
        {s.products_with_estimated_cost > 0 && ` ${s.products_with_estimated_cost} product(s) have no supplier cost recorded; their spend uses the product price.`}
      </p>

      {data.suppliers.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Share of estimated spend and SKUs by supplier</CardTitle>
          </CardHeader>
          <CardContent>
            <DataTable
              caption="Supplier concentration"
              rows={data.suppliers}
              rowKey={(r) => r.supplier_name}
              columns={[
                { key: "n", header: "Supplier", cell: (r) => r.supplier_name, sort: (r) => r.supplier_name },
                { key: "sp", header: "Share of spend", cell: (r) => <ShareBar label={`Spend share of ${r.supplier_name}`} value={r.spend_share} />, sort: (r) => r.spend_share },
                { key: "sk", header: "Share of SKUs", cell: (r) => <ShareBar label={`SKU share of ${r.supplier_name}`} value={r.sku_share} />, sort: (r) => r.sku_share },
                { key: "r", header: "Concentration risk", cell: (r) => <RiskBadge risk={r.concentration_risk} />, sort: (r) => riskRank(r.concentration_risk) },
              ]}
            />
          </CardContent>
        </Card>
      )}

      {data.single_source_products.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Single-sourced products</CardTitle>
            <CardDescription>Largest spend first. Qualify a second supplier for these in Data Management.</CardDescription>
          </CardHeader>
          <CardContent>
            <DataTable
              caption="Single-sourced products"
              rows={data.single_source_products}
              rowKey={(r) => r.product_code}
              columns={[
                { key: "c", header: "Code", cell: (r) => r.product_code, sort: (r) => r.product_code },
                { key: "p", header: "Product", cell: (r) => r.product_name, sort: (r) => r.product_name },
                { key: "s", header: "Only supplier", cell: (r) => r.supplier_name },
                { key: "e", header: `Est. annual spend (${data.base_currency})`, align: "right", cell: (r) => formatNumber(r.estimated_annual_spend), sort: (r) => num(r.estimated_annual_spend) },
                { key: "b", header: "Spend based on", cell: (r) => (r.cost_estimated ? "Product price" : "Supplier cost") },
              ]}
            />
          </CardContent>
        </Card>
      )}
    </div>
  );
}

function ShareBar({ label, value }: { label: string; value: number }) {
  return (
    <div className="flex min-w-40 items-center gap-2">
      <Progress value={value * 100} label={label} className="w-24" />
      <span className="tabular-nums">{formatPercent(value, 1)}</span>
    </div>
  );
}

export function SupplierRiskPage() {
  const query = useQuery({ queryKey: ["supplier-risk"], queryFn: () => get<SupplierRiskRow[]>("/supplier-risk") });

  return (
    <>
      <PageHeader title="Supplier risk" description="Reliability, lead time, and how much of your spend and product range depends on each supplier. Supplier risk is company-wide; the location filter does not apply." />
      <QueryBoundary query={query}>
        {(rows) => {
          if (rows.length === 0) return <EmptyState title="No suppliers yet" description="Add suppliers in Data Management." />;
          const counts = riskCounts(rows, (r) => r.risk);
          const onHigh = rows.filter((r) => ["HIGH", "CRITICAL"].includes(normalizeRisk(r.risk))).reduce((sum, r) => sum + r.products_supplied, 0);
          const explained = rows.filter((r) => r.explanation);
          return (
            <div className="space-y-6">
              <section aria-label="Key figures" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
                <KpiCard label="High" value={formatNumber(counts.HIGH + counts.CRITICAL)} />
                <KpiCard label="Medium" value={formatNumber(counts.MEDIUM)} />
                <KpiCard label="Low" value={formatNumber(counts.LOW)} />
                <KpiCard label="Products on high-risk suppliers" value={formatNumber(onHigh)} />
              </section>
              <SupplierScatter rows={rows} />
              <Card>
                <CardHeader>
                  <CardTitle>Supplier details</CardTitle>
                </CardHeader>
                <CardContent>
                  <DataTable caption="Supplier risk details" columns={columns} rows={[...rows].sort((a, b) => riskRank(a.risk) - riskRank(b.risk))} rowKey={(r) => r.supplier_name} />
                </CardContent>
              </Card>
              {explained.length > 0 && (
                <Card>
                  <CardHeader>
                    <CardTitle>Why a score changed</CardTitle>
                    <CardDescription>External events (weather, disasters, news) add to the score by the external risk weight.</CardDescription>
                  </CardHeader>
                  <CardContent>
                    <ul className="space-y-1 text-sm">
                      {explained.map((r) => (
                        <li key={r.supplier_name}>
                          <strong>{r.supplier_name}</strong>: {r.explanation}
                        </li>
                      ))}
                    </ul>
                  </CardContent>
                </Card>
              )}
              <section aria-labelledby="conc-h">
                <h2 id="conc-h" className="mb-3 text-lg font-semibold">
                  Concentration
                </h2>
                <Concentration />
              </section>
            </div>
          );
        }}
      </QueryBoundary>
      <Alert variant="info" className="mt-6">
        <AlertDescription className="mt-0">Risk is scored from reliability and lead time using the thresholds set under Administration.</AlertDescription>
      </Alert>
    </>
  );
}