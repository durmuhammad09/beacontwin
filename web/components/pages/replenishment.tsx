"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleCheck } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { DataTable, type Column } from "@/components/data-table";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { ActionError, EmptyState, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/input";
import { useFilters } from "@/hooks/use-filters";
import { ApiError } from "@/lib/api/errors";
import { get, post } from "@/lib/api/client";
import type { ReplenishmentPlan, ReplenishmentRow } from "@/lib/api/types";
import { usePermissions } from "@/lib/auth/user";
import { formatNumber, num } from "@/lib/utils";

const ACTIONS: Record<string, { label: string; variant: "high" | "unknown" | "low" | "default" }> = {
  REORDER_NOW: { label: "Reorder now", variant: "high" },
  ASSIGN_SUPPLIER: { label: "Assign supplier", variant: "unknown" },
  OK: { label: "OK", variant: "low" },
  NO_DEMAND: { label: "No demand", variant: "default" },
};

const RULES: Array<[string, string]> = [
  ["", "Company setting"],
  ["PREFERRED", "Preferred supplier"],
  ["CHEAPEST", "Cheapest landed cost"],
  ["FASTEST", "Fastest delivery"],
  ["BEST_SCORE", "Best score (reliability 50%, speed 30%, cost 20%)"],
];

export interface PlannedOrder {
  key: string;
  row: ReplenishmentRow;
  locationId: number;
  locationCode: string;
  plan: ReplenishmentPlan;
}

/** One order per product-location at its reorder point (network view: one per site; location view: the row itself). */
export function ordersToPlace(rows: ReplenishmentRow[], locationFiltered: boolean): PlannedOrder[] {
  if (locationFiltered) {
    return rows
      .filter((r) => r.action === "REORDER_NOW" && r.location_id !== undefined)
      .map((r) => ({ key: `${r.product_id}-${r.location_id}`, row: r, locationId: r.location_id as number, locationCode: r.location_code ?? "", plan: r }));
  }
  return rows.flatMap((r) =>
    (r.locations ?? [])
      .filter((site) => site.action === "REORDER_NOW" && site.location_id !== undefined)
      .map((site) => ({ key: `${r.product_id}-${site.location_id}`, row: r, locationId: site.location_id as number, locationCode: site.location_code ?? "", plan: site })),
  );
}

function describe(plan: ReplenishmentPlan): string {
  let text = `${formatNumber(plan.recommended_order_qty)} ${plan.base_uom ?? ""}`.trim();
  if (plan.purchase_uom && plan.purchase_uom !== plan.base_uom) text += ` = ${formatNumber(plan.recommended_purchase_qty)} ${plan.purchase_uom}`;
  return text;
}

function CreateOrders({ orders }: { orders: PlannedOrder[] }) {
  const queryClient = useQueryClient();
  const [chosen, setChosen] = useState<Set<string>>(() => new Set(orders.slice(0, 10).map((o) => o.key)));
  const [confirm, setConfirm] = useState(false);
  const [outcome, setOutcome] = useState<{ created: number; failed: string[]; readOnly: string | null } | null>(null);

  const create = useMutation({
    mutationFn: async (selected: PlannedOrder[]) => {
      let created = 0;
      const failed: string[] = [];
      let readOnly: string | null = null;
      for (const order of selected) {
        try {
          await post("/purchase-orders", {
            product_id: order.row.product_id,
            location_id: order.locationId,
            quantity: String(order.plan.recommended_order_qty),
            ...(order.plan.supplier_id ? { supplier_id: order.plan.supplier_id } : {}),
          });
          created += 1;
        } catch (cause) {
          const message = cause instanceof ApiError ? cause.message : "Failed.";
          failed.push(`${order.row.product_code} at ${order.locationCode}: ${message}`);
          if (cause instanceof ApiError && cause.isPaymentRequired) {
            readOnly = cause.message;
            break; // every further write would be refused too
          }
        }
      }
      return { created, failed, readOnly };
    },
    onSuccess: (result) => {
      setOutcome(result);
      void queryClient.invalidateQueries({ queryKey: ["replenishment"] });
    },
  });

  const selected = orders.filter((o) => chosen.has(o.key));
  const toggle = (key: string) =>
    setChosen((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  return (
    <Card>
      <CardHeader>
        <CardTitle>Create purchase orders</CardTitle>
        <CardDescription>One order per product and location, from the supplier the plan chose, rounded to its MOQ and multiple.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <fieldset>
          <legend className="sr-only">Orders to create</legend>
          <ul className="max-h-80 space-y-1 overflow-auto rounded-md border p-2">
            {orders.map((o) => (
              <li key={o.key}>
                <label className="flex cursor-pointer items-start gap-2 rounded p-1.5 text-sm hover:bg-muted">
                  <input type="checkbox" className="mt-0.5 size-4 accent-[var(--primary)]" checked={chosen.has(o.key)} onChange={() => toggle(o.key)} />
                  <span>
                    <strong>{o.row.product_code}</strong> at {o.locationCode}: {describe(o.plan)} from {o.plan.supplier_name ?? "no supplier"}
                  </span>
                </label>
              </li>
            ))}
          </ul>
        </fieldset>
        <div className="flex flex-wrap items-center gap-3">
          <Button onClick={() => setConfirm(true)} disabled={selected.length === 0 || create.isPending}>
            {create.isPending ? "Creating..." : `Create ${selected.length} purchase order${selected.length === 1 ? "" : "s"}`}
          </Button>
          <Button variant="ghost" onClick={() => setChosen(new Set(chosen.size === orders.length ? [] : orders.map((o) => o.key)))}>
            {chosen.size === orders.length ? "Select none" : "Select all"}
          </Button>
        </div>

        {outcome && (
          <div className="space-y-2" aria-live="polite">
            {outcome.created > 0 && (
              <Alert variant="success">
                <CircleCheck aria-hidden="true" />
                <AlertDescription className="mt-0">Created {outcome.created} purchase order(s). They now count as stock on order at their location.</AlertDescription>
              </Alert>
            )}
            {outcome.readOnly && (
              <Alert variant="warning">
                <AlertDescription className="mt-0">{outcome.readOnly}</AlertDescription>
              </Alert>
            )}
            {outcome.failed.map((message) => (
              <Alert key={message} variant="destructive">
                <AlertDescription className="mt-0">{message}</AlertDescription>
              </Alert>
            ))}
          </div>
        )}
        <ActionError error={create.error} />
      </CardContent>

      <Dialog open={confirm} onOpenChange={setConfirm}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Create {selected.length} purchase order(s)?</DialogTitle>
            <DialogDescription>The orders are created as drafts of the order workflow and count as stock on order straight away.</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirm(false)}>
              Cancel
            </Button>
            <Button
              onClick={() => {
                setConfirm(false);
                create.mutate(selected);
              }}
            >
              Create orders
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  );
}

export function ReplenishmentPage() {
  const { filters } = useFilters();
  const { canPurchase } = usePermissions();
  const showAllId = useId();
  const ruleId = useId();
  const [showAll, setShowAll] = useState(false);
  const [rule, setRule] = useState("");

  const query = useQuery({
    queryKey: ["replenishment", filters.locationId, showAll, rule],
    queryFn: () => get<ReplenishmentRow[]>("/replenishment", { actionable_only: !showAll, location_id: filters.locationId, rule: rule || undefined }),
  });

  const networkView = filters.locationId === null;
  const columns: Column<ReplenishmentRow>[] = useMemo(
    () => [
      { key: "code", header: "Code", cell: (r) => r.product_code, sort: (r) => r.product_code },
      { key: "name", header: "Product", cell: (r) => r.product_name, sort: (r) => r.product_name },
      { key: "sup", header: "Supplier", cell: (r) => r.supplier_name ?? "\u2014", sort: (r) => r.supplier_name },
      { key: "why", header: "Why this supplier", cell: (r) => r.selection_reason ?? "", className: "min-w-48" },
      { key: "av", header: "Available", align: "right", cell: (r) => formatNumber(r.available), sort: (r) => num(r.available) },
      { key: "oo", header: "On order", align: "right", cell: (r) => formatNumber(r.on_order), sort: (r) => num(r.on_order) },
      { key: "dd", header: "Daily demand", align: "right", cell: (r) => formatNumber(r.daily_demand, 1), sort: (r) => num(r.daily_demand) },
      { key: "lt", header: "Lead time", align: "right", cell: (r) => formatNumber(r.lead_time, 1), sort: (r) => num(r.lead_time) },
      { key: "ss", header: "Safety stock", align: "right", cell: (r) => formatNumber(r.safety_stock), sort: (r) => num(r.safety_stock) },
      { key: "rp", header: "Reorder point", align: "right", cell: (r) => formatNumber(r.reorder_point), sort: (r) => num(r.reorder_point) },
      { key: "need", header: "Needed", align: "right", cell: (r) => formatNumber(r.unrounded_order_qty), sort: (r) => num(r.unrounded_order_qty) },
      { key: "qty", header: "Order qty", align: "right", cell: (r) => `${formatNumber(r.recommended_order_qty)} ${r.base_uom ?? ""}`, sort: (r) => num(r.recommended_order_qty) },
      { key: "pq", header: "Purchase qty", align: "right", cell: (r) => (r.purchase_uom ? `${formatNumber(r.recommended_purchase_qty)} ${r.purchase_uom}` : "\u2014") },
      { key: "rr", header: "Rounding (MOQ / multiple)", cell: (r) => r.rounding_reason ?? "", className: "min-w-40" },
      { key: "cost", header: `Est. cost${query.data?.[0]?.base_currency ? ` (${query.data[0].base_currency})` : ""}`, align: "right", cell: (r) => formatNumber(r.estimated_order_cost), sort: (r) => num(r.estimated_order_cost) },
      ...(networkView ? [{ key: "sites", header: "Sites to reorder", align: "right" as const, cell: (r: ReplenishmentRow) => formatNumber(r.locations_to_reorder), sort: (r: ReplenishmentRow) => num(r.locations_to_reorder) }] : []),
      {
        key: "action",
        header: "Action",
        cell: (r) => {
          const a = ACTIONS[r.action] ?? { label: r.action, variant: "default" as const };
          return <Badge variant={a.variant}>{a.label}</Badge>;
        },
        sort: (r) => r.action,
      },
    ],
    [networkView, query.data],
  );

  return (
    <>
      <PageHeader title="Replenishment" description="Safety stock, reorder point and recommended order quantity (service level and review period are set in Administration)." />
      <div className="mb-5 flex flex-wrap items-end gap-6">
        <label htmlFor={showAllId} className="flex items-center gap-2 text-sm font-medium">
          <input id={showAllId} type="checkbox" className="size-4 accent-[var(--primary)]" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} />
          Show all products
        </label>
        <div className="space-y-1.5">
          <Label htmlFor={ruleId}>Choose supplier by</Label>
          <Select id={ruleId} value={rule} onChange={(e) => setRule(e.target.value)} className="w-72 max-w-full">
            {RULES.map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </Select>
        </div>
      </div>

      <QueryBoundary query={query}>
        {(rows) => {
          if (rows.length === 0) {
            return <EmptyState title="Nothing needs to be reordered right now" description="Turn on 'Show all products' to see every product's reorder point." icon={<CircleCheck className="size-8" />} />;
          }
          const orders = ordersToPlace(rows, !networkView);
          const base = rows[0]?.base_currency ?? "";
          const estimated = orders.filter((o) => o.plan.order_cost_basis === "price").length;
          const notes = [...new Set(rows.flatMap((r) => r.assumptions ?? []))].sort();
          return (
            <div className="space-y-6">
              <section aria-label="Key figures" className="grid gap-4 sm:grid-cols-3">
                <KpiCard label="Orders to place" value={formatNumber(orders.length)} hint="Product-location combinations at their reorder point" />
                <KpiCard label="Units to order" value={formatNumber(orders.reduce((s, o) => s + (num(o.plan.recommended_order_qty) ?? 0), 0))} />
                <KpiCard
                  label={`Estimated cost${base ? ` (${base})` : ""}`}
                  value={formatNumber(orders.reduce((s, o) => s + (num(o.plan.estimated_order_cost) ?? 0), 0))}
                  hint={estimated ? `${estimated} order(s) have no supplier cost and use the product price` : "Supplier unit cost in the base currency"}
                />
              </section>

              <DataTable caption="Replenishment plan by product" columns={columns} rows={rows} rowKey={(r) => r.product_id} maxHeightClass="max-h-[32rem]" />

              {notes.length > 0 && (
                <details className="text-sm">
                  <summary className="cursor-pointer font-medium text-primary">Assumptions</summary>
                  <ul className="mt-2 list-disc space-y-1 pl-5">
                    {notes.map((n) => (
                      <li key={n}>{n}</li>
                    ))}
                    <li>Upload demand history per location (Data Management) to replace estimated demand and assumed variability with measured values.</li>
                  </ul>
                </details>
              )}

              {orders.length > 0 &&
                (canPurchase ? (
                  <CreateOrders orders={orders} key={orders.map((o) => o.key).join("|")} />
                ) : (
                  <Alert variant="info">
                    <AlertDescription className="mt-0">You have read-only access. Ask an owner, admin or buyer to create these purchase orders.</AlertDescription>
                  </Alert>
                ))}
            </div>
          );
        }}
      </QueryBoundary>
    </>
  );
}