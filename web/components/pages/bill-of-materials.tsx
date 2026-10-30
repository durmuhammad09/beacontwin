"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Factory, GitBranch, Layers, Package } from "lucide-react";
import { useId, useState } from "react";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { DataTable, type Column } from "@/components/data-table";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { ProductPicker, type ProductOption } from "@/components/product-picker";
import { RiskBadge } from "@/components/risk-badge";
import { ActionError, EmptyState, ErrorState, PageSkeleton, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useFilters } from "@/hooks/use-filters";
import { del, get, post } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import type { BomRequirement, BomTree, BomTreeLine, WhereUsedReport } from "@/lib/api/types";
import { usePermissions } from "@/lib/auth/user";
import { formatNumber, num, titleCase } from "@/lib/utils";

type BomLine = components["schemas"]["BomLineOut"];
interface TypedProduct extends ProductOption {
  product_type: string;
}

// ------------------------------------------------------------------ pure logic

/** Products that can have a bill of materials (the backend only accepts these as a parent). */
export function isMadeType(type: string | null | undefined): boolean {
  return type === "FINISHED" || type === "COMPONENT";
}

/** Indent (in rem) of a component line in the structure table; level 1 is not indented. */
export function treeIndent(level: number): number {
  return Math.max(level - 1, 0) * 1.25;
}

export function formatPaths(paths: string[][]): string {
  return paths.map((p) => p.join(" → ")).join(" | ");
}

/** Plain-words status of a requirement row (never colour alone). */
export function requirementStatus(row: Pick<BomRequirement, "shortage" | "is_bottleneck">): string {
  const short = num(row.shortage) ?? 0;
  const parts = [short > 0 ? `Short by ${formatNumber(short, 2)}` : "Covered"];
  if (row.is_bottleneck) parts.push("bottleneck");
  return parts.join(", ");
}

export function bottleneckText(codes: string[]): string {
  return codes.length ? codes.join(", ") : "—";
}

export function parseUnits(value: string): number | null {
  const n = Number(value);
  return value.trim() !== "" && Number.isFinite(n) && n > 0 && n <= 1_000_000_000 ? n : null;
}

export interface BomLineForm {
  parentId: number | null;
  componentId: number | null;
  quantity: string;
  scrap: string;
  validFrom: string;
  validTo: string;
}

/** Same rules as the API (BomLineCreate); returns a message or null. */
export function validateBomLine(form: BomLineForm): string | null {
  if (form.parentId === null) return "Choose the product that is made.";
  if (form.componentId === null) return "Choose the component.";
  if (form.parentId === form.componentId) return "A product cannot be a component of itself.";
  const qty = Number(form.quantity);
  if (form.quantity.trim() === "" || !Number.isFinite(qty) || qty <= 0) return "Quantity per parent unit must be above zero.";
  const scrap = form.scrap.trim() === "" ? 0 : Number(form.scrap);
  if (!Number.isFinite(scrap) || scrap < 0 || scrap > 0.99) return "Scrap rate must be between 0 and 0.99.";
  if (form.validFrom && form.validTo && form.validTo < form.validFrom) return "Valid to cannot be before valid from.";
  return null;
}

export function bomLineBody(form: BomLineForm) {
  return {
    parent_product_id: form.parentId,
    component_product_id: form.componentId,
    quantity_per: form.quantity.trim(),
    scrap_rate: form.scrap.trim() || "0",
    valid_from: form.validFrom || null,
    valid_to: form.validTo || null,
  };
}

function useTypedProducts() {
  return useQuery({
    queryKey: ["products", "typed"],
    queryFn: async () => {
      const all: TypedProduct[] = [];
      for (let offset = 0; offset < 50_000; offset += 5000) {
        const page = await get<TypedProduct[]>("/products", { limit: 5000, offset });
        all.push(...page.map((p) => ({ id: p.id, product_code: p.product_code, name: p.name, product_type: p.product_type })));
        if (page.length < 5000) break;
      }
      return all;
    },
    staleTime: 60_000,
  });
}

// ------------------------------------------------------------------ tree

function TreeTab({ products }: { products: TypedProduct[] }) {
  const { filters } = useFilters();
  const unitsId = useId();
  const makes = products.filter((p) => isMadeType(p.product_type));
  const [productId, setProductId] = useState<number | null>(null);
  const [units, setUnits] = useState("1");
  const quantity = parseUnits(units);

  const tree = useQuery({
    queryKey: ["bom", "tree", productId, quantity, filters.locationId],
    queryFn: () => get<BomTree>(`/products/${productId}/bom`, { quantity: quantity ?? 1, location_id: filters.locationId }),
    enabled: productId !== null && quantity !== null,
  });

  if (makes.length === 0) {
    return <EmptyState title="No finished or component products yet" description="Set a product's type to Finished or Component in Data Management, then build its bill of materials." icon={<Layers className="size-8" />} />;
  }

  const lineColumns: Column<BomTreeLine>[] = [
    {
      key: "component",
      header: "Component",
      className: "min-w-44",
      cell: (l) => (
        <span style={{ paddingLeft: `${treeIndent(l.level)}rem` }} className="inline-block">
          {l.level > 1 && <span aria-hidden="true">{"└ "}</span>}
          <span className="font-medium">{l.product_code}</span>
        </span>
      ),
    },
    { key: "name", header: "Name", cell: (l) => l.product_name },
    { key: "type", header: "Type", cell: (l) => titleCase(l.product_type.toLowerCase()) },
    { key: "level", header: "Level", align: "right", cell: (l) => l.level },
    { key: "per", header: "Qty per", align: "right", cell: (l) => formatNumber(l.quantity_per, 4) },
    { key: "scrap", header: "Scrap", align: "right", cell: (l) => formatNumber(l.scrap_rate, 4) },
    { key: "gross", header: "Gross per parent", align: "right", cell: (l) => formatNumber(l.gross_quantity, 4) },
    { key: "ext", header: `For ${quantity ?? "?"} unit(s)`, align: "right", cell: (l) => formatNumber(l.extended_quantity, 4) },
    { key: "uom", header: "Unit", cell: (l) => l.base_uom ?? "—" },
  ];

  const reqColumns: Column<BomRequirement>[] = [
    { key: "code", header: "Code", cell: (r) => r.product_code, sort: (r) => r.product_code },
    { key: "name", header: "Name", cell: (r) => r.product_name },
    { key: "levels", header: "Levels", cell: (r) => r.levels.join(", ") },
    { key: "needed", header: "Needed", align: "right", cell: (r) => formatNumber(r.total_quantity, 4), sort: (r) => num(r.total_quantity) },
    { key: "avail", header: "Available", align: "right", cell: (r) => formatNumber(r.available, 4), sort: (r) => num(r.available) },
    { key: "short", header: "Short", align: "right", cell: (r) => formatNumber(r.shortage, 4), sort: (r) => num(r.shortage) },
    { key: "build", header: "Buildable", align: "right", cell: (r) => formatNumber(r.buildable_units, 2), sort: (r) => num(r.buildable_units) },
    {
      key: "status",
      header: "Status",
      cell: (r) => <Badge variant={r.is_bottleneck ? "high" : (num(r.shortage) ?? 0) > 0 ? "medium" : "low"}>{requirementStatus(r)}</Badge>,
    },
  ];

  return (
    <div className="space-y-5">
      <Card>
        <CardContent className="space-y-4 pt-5">
          <ProductPicker products={makes} value={productId} onChange={setProductId} label="Product to explode" />
          <div className="max-w-48 space-y-1.5">
            <Label htmlFor={unitsId}>Units to make</Label>
            <Input id={unitsId} inputMode="decimal" value={units} onChange={(e) => setUnits(e.target.value)} aria-invalid={quantity === null || undefined} />
            {quantity === null && <p className="text-xs text-destructive">Enter a number above zero.</p>}
          </div>
        </CardContent>
      </Card>

      {productId === null ? (
        <p className="text-sm text-muted-foreground">Choose a product to see what it is made of.</p>
      ) : tree.isPending && tree.fetchStatus === "idle" ? null : (
        <QueryBoundary query={tree}>
          {(t) =>
            !t.has_bom ? (
              <EmptyState title="No bill of materials valid today" description="Add lines in the BOM lines tab, or import them in Data Management." icon={<Layers className="size-8" />} />
            ) : (
              <div className="space-y-5">
                <section aria-label="Key figures" className="grid gap-4 sm:grid-cols-3">
                  <KpiCard label="Levels" value={formatNumber(t.depth)} icon={<GitBranch />} />
                  <KpiCard label="Buildable from stock" value={formatNumber(t.buildable_units, 0)} hint="Units the direct components on hand allow (sub-assemblies count their own stock only)." icon={<Factory />} />
                  <KpiCard label="Bottleneck" value={<span className="text-2xl">{bottleneckText(t.bottlenecks)}</span>} hint="The component that limits how many you can build." icon={<Package />} />
                </section>
                {t.truncated && (
                  <Alert variant="warning">
                    <AlertDescription className="mt-0">The tree was cut short (too many lines or levels).</AlertDescription>
                  </Alert>
                )}
                <section className="space-y-2">
                  <h2 className="text-lg font-bold">Structure</h2>
                  <DataTable caption={`Structure of ${t.product_code}`} columns={lineColumns} rows={t.lines} rowKey={(l, i) => `${l.line_id}-${i}`} pageSize={50} maxHeightClass="max-h-[28rem]" />
                </section>
                <section className="space-y-2">
                  <h2 className="text-lg font-bold">Requirements vs stock</h2>
                  <DataTable caption={`Requirements for ${t.product_code}`} columns={reqColumns} rows={t.requirements} rowKey={(r) => r.product_id} pageSize={50} maxHeightClass="max-h-[28rem]" />
                  <p className="text-xs text-muted-foreground">Gross requirements: stock of sub-assemblies is not netted off their components.</p>
                </section>
              </div>
            )
          }
        </QueryBoundary>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ where used

function WhereUsedTab({ products }: { products: TypedProduct[] }) {
  const modeId = useId();
  const finishedId = useId();
  const supplierId = useId();
  const [mode, setMode] = useState<"component" | "supplier">("component");
  const [finishedOnly, setFinishedOnly] = useState(false);
  const [componentId, setComponentId] = useState<number | null>(null);
  const [supplier, setSupplier] = useState("");
  const suppliers = useQuery({ queryKey: ["suppliers", "options"], queryFn: () => get<Array<{ id: number; name: string }>>("/suppliers", { limit: 5000 }), staleTime: 60_000, enabled: mode === "supplier" });
  const targetId = mode === "component" ? componentId : supplier ? Number(supplier) : null;

  const report = useQuery({
    queryKey: ["bom", "where-used", mode, targetId, finishedOnly],
    queryFn: () => get<WhereUsedReport>("/boms/where-used", { ...(mode === "component" ? { component_id: targetId } : { supplier_id: targetId }), finished_only: finishedOnly }),
    enabled: targetId !== null,
  });

  return (
    <div className="space-y-5">
      <Card>
        <CardContent className="space-y-4 pt-5">
          <div className="flex flex-wrap items-end gap-6">
            <div className="space-y-1.5">
              <Label htmlFor={modeId}>Where used by</Label>
              <Select id={modeId} value={mode} onChange={(e) => setMode(e.target.value as "component" | "supplier")} className="w-48">
                <option value="component">Component</option>
                <option value="supplier">Supplier</option>
              </Select>
            </div>
            <label htmlFor={finishedId} className="flex items-center gap-2 pb-2 text-sm font-medium">
              <input id={finishedId} type="checkbox" className="size-4 accent-[var(--primary)]" checked={finishedOnly} onChange={(e) => setFinishedOnly(e.target.checked)} />
              Finished products only
            </label>
          </div>
          {mode === "component" ? (
            products.length === 0 ? (
              <p className="text-sm text-muted-foreground">No products yet.</p>
            ) : (
              <ProductPicker products={products} value={componentId} onChange={setComponentId} label="Component" />
            )
          ) : suppliers.isPending ? (
            <p className="text-sm text-muted-foreground">Loading suppliers...</p>
          ) : suppliers.isError ? (
            <ErrorState error={suppliers.error} onRetry={() => suppliers.refetch()} />
          ) : suppliers.data.length === 0 ? (
            <p className="text-sm text-muted-foreground">No suppliers yet.</p>
          ) : (
            <div className="max-w-md space-y-1.5">
              <Label htmlFor={supplierId}>Supplier</Label>
              <Select id={supplierId} value={supplier} onChange={(e) => setSupplier(e.target.value)}>
                <option value="">Select a supplier...</option>
                {suppliers.data.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </Select>
            </div>
          )}
        </CardContent>
      </Card>

      {targetId === null ? (
        <p className="text-sm text-muted-foreground">Choose a {mode} to see which products depend on it.</p>
      ) : (
        <QueryBoundary query={report}>{(r) => <WhereUsedResult report={r} />}</QueryBoundary>
      )}
    </div>
  );
}

function WhereUsedResult({ report }: { report: WhereUsedReport }) {
  if (report.mode === "component") {
    const c = report.component;
    return (
      <div className="space-y-5">
        <Alert variant="info">
          <AlertDescription className="mt-0">{report.summary}</AlertDescription>
        </Alert>
        <section aria-label="Component figures" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <KpiCard label="Component risk" value={<RiskBadge risk={c.overall_risk} />} />
          <KpiCard label="Available" value={formatNumber(c.available)} />
          <KpiCard label="Daily demand" value={formatNumber(c.daily_demand, 1)} hint={`Own ${formatNumber(c.independent_demand, 1)} + from BOMs ${formatNumber(c.dependent_demand, 1)}`} />
          <KpiCard label="Coverage" value={num(c.coverage_days) === null ? "—" : `${formatNumber(c.coverage_days, 1)} days`} />
        </section>
        {report.used_in.length === 0 ? (
          <EmptyState title="Not used in any bill of materials" description="No bill of materials valid today needs this component." icon={<Layers className="size-8" />} />
        ) : (
          <section className="space-y-2">
            <h2 className="text-lg font-bold">Affected products</h2>
            <DataTable
              caption="Products that use this component"
              rows={report.used_in}
              rowKey={(r) => r.product_id}
              columns={[
                { key: "risk", header: "At risk", cell: (r) => <Badge variant={r.at_risk ? "high" : "low"}>{r.at_risk ? "At risk" : "No"}</Badge>, sort: (r) => (r.at_risk ? 0 : 1) },
                { key: "code", header: "Code", cell: (r) => r.product_code, sort: (r) => r.product_code },
                { key: "name", header: "Name", cell: (r) => r.product_name },
                { key: "type", header: "Type", cell: (r) => titleCase(r.product_type.toLowerCase()) },
                { key: "level", header: "Level", align: "right", cell: (r) => r.level, sort: (r) => r.level },
                { key: "per", header: "Qty per unit", align: "right", cell: (r) => formatNumber(r.quantity_per_unit, 4) },
                { key: "cover", header: "Covered by stock", align: "right", cell: (r) => formatNumber(r.component_buildable_units, 1) },
                { key: "paths", header: "Paths", cell: (r) => formatPaths(r.paths), className: "min-w-48" },
                { key: "own", header: "Own risk", cell: (r) => <RiskBadge risk={r.risk} /> },
                { key: "days", header: "Coverage (days)", align: "right", cell: (r) => formatNumber(r.coverage_days, 1) },
              ]}
            />
          </section>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-5">
      <Alert variant="info">
        <AlertDescription className="mt-0">{report.summary}</AlertDescription>
      </Alert>
      <section aria-label="Supplier figures" className="grid gap-4 sm:grid-cols-3">
        <KpiCard label="Supplier risk" value={<RiskBadge risk={report.supplier.risk} />} />
        <KpiCard label="Lead time" value={`${formatNumber(report.supplier.lead_time, 1)} d`} />
        <KpiCard label="Reliability" value={`${formatNumber(report.supplier.reliability * 100, 0)}%`} />
      </section>
      {report.components.length > 0 && (
        <section className="space-y-2">
          <h2 className="text-lg font-bold">Components from this supplier</h2>
          <DataTable
            caption="Components bought from this supplier"
            rows={report.components}
            rowKey={(c) => c.product_id}
            columns={[
              { key: "code", header: "Code", cell: (c) => c.product_code },
              { key: "name", header: "Name", cell: (c) => c.product_name },
              { key: "single", header: "Single source", cell: (c) => (c.single_source ? "Yes" : "No") },
              { key: "exp", header: "Exposure", cell: (c) => <RiskBadge risk={c.exposure_risk} /> },
              { key: "avail", header: "Available", align: "right", cell: (c) => formatNumber(c.available) },
              { key: "dd", header: "Daily demand", align: "right", cell: (c) => formatNumber(c.daily_demand, 1) },
              { key: "cov", header: "Coverage (days)", align: "right", cell: (c) => formatNumber(c.coverage_days, 1) },
            ]}
          />
        </section>
      )}
      {report.products.length === 0 ? (
        <EmptyState title="No affected products" description="None of this supplier's components goes into a bill of materials." icon={<Layers className="size-8" />} />
      ) : (
        <section className="space-y-2">
          <h2 className="text-lg font-bold">Affected products</h2>
          <DataTable
            caption="Products that depend on this supplier"
            rows={report.products}
            rowKey={(p) => p.product_id}
            columns={[
              { key: "risk", header: "At risk", cell: (p) => <Badge variant={p.at_risk ? "high" : "low"}>{p.at_risk ? "At risk" : "No"}</Badge>, sort: (p) => (p.at_risk ? 0 : 1) },
              { key: "code", header: "Code", cell: (p) => p.product_code },
              { key: "name", header: "Name", cell: (p) => p.product_name },
              { key: "type", header: "Type", cell: (p) => titleCase(p.product_type.toLowerCase()) },
              { key: "via", header: "Via", cell: (p) => p.via.join(", ") },
              { key: "own", header: "Own risk", cell: (p) => <RiskBadge risk={p.risk} /> },
              { key: "cov", header: "Coverage (days)", align: "right", cell: (p) => formatNumber(p.coverage_days, 1) },
            ]}
          />
        </section>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ lines

const EMPTY_FORM: BomLineForm = { parentId: null, componentId: null, quantity: "1", scrap: "0", validFrom: "", validTo: "" };

function LinesTab({ products }: { products: TypedProduct[] }) {
  const { canAdmin } = usePermissions();
  const queryClient = useQueryClient();
  const qtyId = useId();
  const scrapId = useId();
  const fromId = useId();
  const toId = useId();
  const [form, setForm] = useState<BomLineForm>(EMPTY_FORM);
  const [formError, setFormError] = useState<string | null>(null);
  const [added, setAdded] = useState(false);
  const [deleting, setDeleting] = useState<BomLine | null>(null);
  const lines = useQuery({ queryKey: ["bom", "lines"], queryFn: () => get<BomLine[]>("/boms", { limit: 5000 }) });
  const makes = products.filter((p) => isMadeType(p.product_type));

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["bom"] });
  };
  const add = useMutation({
    mutationFn: () => post("/boms", bomLineBody(form)),
    onSuccess: () => {
      setAdded(true);
      setForm(EMPTY_FORM);
      refresh();
    },
  });
  const remove = useMutation({
    mutationFn: (line: BomLine) => del(`/boms/${line.id}`),
    onSuccess: () => {
      setDeleting(null);
      refresh();
    },
  });

  const columns: Column<BomLine>[] = [
    { key: "parent", header: "Parent", cell: (l) => l.parent_code, sort: (l) => l.parent_code },
    { key: "component", header: "Component", cell: (l) => l.component_code, sort: (l) => l.component_code },
    { key: "per", header: "Qty per", align: "right", cell: (l) => formatNumber(l.quantity_per, 4) },
    { key: "scrap", header: "Scrap", align: "right", cell: (l) => formatNumber(l.scrap_rate, 4) },
    { key: "gross", header: "Gross", align: "right", cell: (l) => formatNumber(l.gross_quantity, 4) },
    { key: "uom", header: "Unit", cell: (l) => l.component_uom },
    { key: "from", header: "Valid from", cell: (l) => l.valid_from ?? "—" },
    { key: "to", header: "Valid to", cell: (l) => l.valid_to ?? "—" },
    { key: "active", header: "Active", cell: (l) => <Badge variant={l.is_active ? "low" : "default"}>{l.is_active ? "Active" : "Not valid today"}</Badge> },
    ...(canAdmin
      ? [
          {
            key: "del",
            header: "Actions",
            cell: (l: BomLine) => (
              <Button size="sm" variant="outline" onClick={() => setDeleting(l)} aria-label={`Delete line ${l.parent_code} to ${l.component_code}`}>
                Delete
              </Button>
            ),
          },
        ]
      : []),
  ];

  return (
    <div className="space-y-5">
      <QueryBoundary query={lines}>
        {(list) =>
          list.length === 0 ? (
            <EmptyState title="No bill-of-materials lines yet" description={canAdmin ? "Add a component below, or import a file in Data Management." : "An owner or admin adds bill-of-materials lines."} icon={<Layers className="size-8" />} />
          ) : (
            <DataTable caption="Bill of materials lines" columns={columns} rows={list} rowKey={(l) => l.id} pageSize={25} />
          )
        }
      </QueryBoundary>
      <ActionError error={remove.error} />

      {canAdmin && (
        <Card>
          <CardHeader>
            <CardTitle>Add a component</CardTitle>
            <CardDescription>The parent must be a Finished or Component product.</CardDescription>
          </CardHeader>
          <CardContent>
            {makes.length === 0 ? (
              <p className="text-sm text-muted-foreground">Set a product&apos;s type to Finished or Component first.</p>
            ) : (
              <form
                className="space-y-4"
                onSubmit={(e) => {
                  e.preventDefault();
                  const problem = validateBomLine(form);
                  setFormError(problem);
                  setAdded(false);
                  if (!problem) add.mutate();
                }}
              >
                <ProductPicker products={makes} value={form.parentId} onChange={(id) => setForm({ ...form, parentId: id })} label="Parent (made product)" />
                <ProductPicker products={products} value={form.componentId} onChange={(id) => setForm({ ...form, componentId: id })} label="Component" />
                <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                  <div className="space-y-1.5">
                    <Label htmlFor={qtyId}>Quantity per parent unit</Label>
                    <Input id={qtyId} inputMode="decimal" value={form.quantity} onChange={(e) => setForm({ ...form, quantity: e.target.value })} />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor={scrapId}>Scrap rate (0 to 0.99)</Label>
                    <Input id={scrapId} inputMode="decimal" value={form.scrap} onChange={(e) => setForm({ ...form, scrap: e.target.value })} />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor={fromId}>Valid from</Label>
                    <Input id={fromId} type="date" value={form.validFrom} onChange={(e) => setForm({ ...form, validFrom: e.target.value })} />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor={toId}>Valid to</Label>
                    <Input id={toId} type="date" value={form.validTo} onChange={(e) => setForm({ ...form, validTo: e.target.value })} />
                  </div>
                </div>
                {formError && (
                  <p role="alert" className="text-sm text-destructive">
                    {formError}
                  </p>
                )}
                <Button type="submit" disabled={add.isPending}>
                  {add.isPending ? "Adding..." : "Add line"}
                </Button>
                <div aria-live="polite">
                  {added && (
                    <Alert variant="success">
                      <AlertDescription className="mt-0">Line added.</AlertDescription>
                    </Alert>
                  )}
                </div>
                <ActionError error={add.error} />
              </form>
            )}
          </CardContent>
        </Card>
      )}

      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title="Delete this line?"
        description={deleting ? `${deleting.component_code} is removed from the bill of materials of ${deleting.parent_code}.` : ""}
        confirmLabel="Delete line"
        pending={remove.isPending}
        onConfirm={() => deleting && remove.mutate(deleting)}
      />
    </div>
  );
}

// ------------------------------------------------------------------ page

export function BillOfMaterialsPage() {
  const products = useTypedProducts();
  return (
    <>
      <PageHeader
        title="Bill of Materials"
        description="What finished goods are made of, what each component is needed for, and which products are at risk when a component or supplier is short. Component demand from production is added to their own demand in every report."
      />
      {products.isPending ? (
        <PageSkeleton kpis={0} blocks={2} />
      ) : products.isError ? (
        <ErrorState error={products.error} onRetry={() => products.refetch()} />
      ) : (
        <Tabs defaultValue="tree">
          <TabsList aria-label="Bill of materials sections">
            <TabsTrigger value="tree">Tree</TabsTrigger>
            <TabsTrigger value="where-used">Where used</TabsTrigger>
            <TabsTrigger value="lines">BOM lines</TabsTrigger>
          </TabsList>
          <TabsContent value="tree">
            <TreeTab products={products.data} />
          </TabsContent>
          <TabsContent value="where-used">
            <WhereUsedTab products={products.data} />
          </TabsContent>
          <TabsContent value="lines">
            <LinesTab products={products.data} />
          </TabsContent>
        </Tabs>
      )}
    </>
  );
}
