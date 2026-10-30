"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { CircleCheck, Factory, MapPinOff, Network as NetworkIcon, Route, Warehouse } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { DataTable, type Column } from "@/components/data-table";
import { NumberField, SelectField } from "@/components/form-fields";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { RiskBadge } from "@/components/risk-badge";
import { SeverityBadge, severityRank } from "@/components/severity-badge";
import { ActionError, EmptyState, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { get, post } from "@/lib/api/client";
import type { DisruptionResult, GeocodeResult, NetworkEdge, NetworkEvent, NetworkNode, NetworkResponse, NodeDetails, NodeOpenOrder, NodeProduct } from "@/lib/api/types";
import { usePermissions } from "@/lib/auth/user";
import { normalizeRisk, RISK_CHART_COLOR, riskRank } from "@/lib/risk";
import { formatDate, formatNumber, formatPercent, num } from "@/lib/utils";
import { safeExternalUrl } from "./billing";

export const WINDOW_DAYS = [30, 60, 90, 180, 365] as const;
export const MONTE_CARLO_RUNS = [0, 25, 50, 100, 200] as const;

export const MAP_WIDTH = 800;
export const MAP_HEIGHT = 460;
const MAP_PAD = 48;
const MIN_SPAN_DEG = 0.5;
const KM_PER_DEGREE = 111;
const MIN_EDGE = 1.5;
const MAX_EDGE = 7;

export interface MapPoint {
  x: number;
  y: number;
}

export interface MapLayout {
  mode: "geo" | "layered";
  points: Map<string, MapPoint>;
  /** Pixels per kilometre (geo mode), to draw event radii at scale. */
  pxPerKm: number;
  /** Projects any latitude / longitude (geo mode only), e.g. for outside events. */
  project: ((latitude: number, longitude: number) => MapPoint) | null;
}

function hasCoordinates(n: NetworkNode): n is NetworkNode & { latitude: number; longitude: number } {
  return n.has_coordinates && n.latitude !== null && n.longitude !== null && Number.isFinite(n.latitude) && Number.isFinite(n.longitude);
}

/**
 * Where each node goes in the SVG. With coordinates: an equirectangular projection (longitude scaled by the cosine
 * of the middle latitude) fitted to the placed nodes. Without any coordinates: suppliers in a left column and
 * locations in a right column, so the lanes between them are still readable.
 */
export function layoutNetwork(nodes: NetworkNode[], width = MAP_WIDTH, height = MAP_HEIGHT, pad = MAP_PAD): MapLayout {
  const placed = nodes.filter(hasCoordinates);
  const points = new Map<string, MapPoint>();

  if (placed.length === 0) {
    const columns: Array<[NetworkNode["type"], number]> = [
      ["supplier", pad + 40],
      ["location", width - pad - 40],
    ];
    for (const [type, x] of columns) {
      const group = nodes.filter((n) => n.type === type);
      group.forEach((n, i) => points.set(n.id, { x, y: group.length === 1 ? height / 2 : pad + (i * (height - 2 * pad)) / (group.length - 1) }));
    }
    return { mode: "layered", points, pxPerKm: 0, project: null };
  }

  const lats = placed.map((n) => n.latitude);
  const lons = placed.map((n) => n.longitude);
  const midLat = (Math.max(...lats) + Math.min(...lats)) / 2;
  const cos = Math.max(Math.cos((midLat * Math.PI) / 180), 0.2);
  const spanX = Math.max((Math.max(...lons) - Math.min(...lons)) * cos, MIN_SPAN_DEG);
  const spanY = Math.max(Math.max(...lats) - Math.min(...lats), MIN_SPAN_DEG);
  const scale = Math.min((width - 2 * pad) / spanX, (height - 2 * pad) / spanY);
  const midLon = (Math.max(...lons) + Math.min(...lons)) / 2;

  const project = (latitude: number, longitude: number): MapPoint => ({
    x: width / 2 + (longitude - midLon) * cos * scale,
    y: height / 2 - (latitude - midLat) * scale,
  });
  for (const n of placed) points.set(n.id, project(n.latitude, n.longitude));
  return { mode: "geo", points, pxPerKm: scale / KM_PER_DEGREE, project };
}

/** Largest volume per edge kind, to scale line widths within a kind. */
export function edgePeaks(edges: NetworkEdge[]): Record<string, number> {
  const peaks: Record<string, number> = {};
  for (const e of edges) peaks[e.kind] = Math.max(peaks[e.kind] ?? 0, num(e.quantity) ?? 0);
  return peaks;
}

/** Line width grows with the square root of the volume, so one huge lane does not hide the rest. */
export function edgeWidth(edge: NetworkEdge, peaks: Record<string, number>): number {
  if (edge.kind === "potential") return MIN_EDGE;
  const peak = peaks[edge.kind] ?? 0;
  const share = peak > 0 ? Math.sqrt((num(edge.quantity) ?? 0) / peak) : 0;
  return Math.round((MIN_EDGE + (MAX_EDGE - MIN_EDGE) * share) * 100) / 100;
}

export function edgeText(edge: NetworkEdge): string {
  if (edge.kind === "lane") {
    const onTime = edge.on_time_pct;
    const lead = edge.lead_time_actual_days;
    return (
      `${edge.orders ?? 0} orders, ${formatNumber(edge.quantity)} units` +
      (onTime !== null && onTime !== undefined ? `, on time ${onTime.toFixed(0)}%` : "") +
      (lead !== null && lead !== undefined ? `, lead time ${lead} d (promised ${edge.lead_time_promised_days ?? "?"} d)` : "")
    );
  }
  if (edge.kind === "transfer") return `${edge.orders ?? 0} transfers, ${formatNumber(edge.quantity)} units, ${edge.products ?? 0} products`;
  return `Possible lane: ${edge.products ?? 0} products on offer, lead time ${edge.lead_time_days ?? "?"} d`;
}

/** Bigger when more is at stake (open purchase orders). */
export function nodeRadius(node: NetworkNode): number {
  return 9 + Math.min(node.metrics.open_orders ?? 0, 20) * 0.6;
}

const GLYPH: Record<string, string> = { CRITICAL: "C", HIGH: "H", MEDIUM: "M", LOW: "L", UNKNOWN: "?" };
export function riskGlyph(risk: string | null | undefined): string {
  return GLYPH[normalizeRisk(risk)] ?? "?";
}

export function shortName(name: string): string {
  return name.length > 22 ? `${name.slice(0, 21)}…` : name;
}

export type LabelSide = "below" | "above" | "right";
interface Box {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}
const CHAR_WIDTH = 6.2;
const LABEL_HEIGHT = 13;

function labelBox(side: LabelSide, x: number, y: number, r: number, text: string): Box {
  const w = text.length * CHAR_WIDTH;
  if (side === "right") return { x1: x + r + 4, y1: y - LABEL_HEIGHT / 2, x2: x + r + 4 + w, y2: y + LABEL_HEIGHT / 2 };
  const top = side === "below" ? y + r + 3 : y - r - 3 - LABEL_HEIGHT;
  return { x1: x - w / 2, y1: top, x2: x + w / 2, y2: top + LABEL_HEIGHT };
}

const overlaps = (a: Box, b: Box) => a.x1 < b.x2 && b.x1 < a.x2 && a.y1 < b.y2 && b.y1 < a.y2;

/** Puts each name below its node, else above, else to the right, so names of nearby nodes do not overlap each other or a node. */
export function placeLabels(nodes: { id: string; x: number; y: number; r: number; text: string }[]): Map<string, LabelSide> {
  const marks: Box[] = nodes.map((n) => ({ x1: n.x - n.r, y1: n.y - n.r, x2: n.x + n.r, y2: n.y + n.r }));
  const taken: Box[] = [];
  const sides = new Map<string, LabelSide>();
  for (const n of nodes) {
    const options: LabelSide[] = ["below", "above", "right"];
    const free = options.find((side) => {
      const box = labelBox(side, n.x, n.y, n.r, n.text);
      return !taken.some((t) => overlaps(t, box)) && !marks.some((m) => overlaps(m, box));
    });
    const side = free ?? "below";
    taken.push(labelBox(side, n.x, n.y, n.r, n.text));
    sides.set(n.id, side);
  }
  return sides;
}

/** SVG <text> position for a label side. */
export function labelAttrs(side: LabelSide, pt: MapPoint, r: number): { x: number; y: number; textAnchor: "middle" | "start" } {
  if (side === "right") return { x: pt.x + r + 4, y: pt.y + 4, textAnchor: "start" };
  return { x: pt.x, y: side === "below" ? pt.y + r + 14 : pt.y - r - 6, textAnchor: "middle" };
}

export function nodeLabel(node: NetworkNode): string {
  return `${node.type === "supplier" ? "Supplier" : "Location"}: ${node.name}`;
}

export function filterNodes(nodes: NetworkNode[], search: string, type: "all" | NetworkNode["type"]): NetworkNode[] {
  const needle = search.trim().toLowerCase();
  return nodes
    .filter((n) => type === "all" || n.type === type)
    .filter((n) => !needle || [n.name, n.city ?? "", n.country ?? "", n.code ?? ""].some((v) => v.toLowerCase().includes(needle)))
    .sort((a, b) => riskRank(a.risk) - riskRank(b.risk) || a.type.localeCompare(b.type) || a.name.localeCompare(b.name));
}

export function place(node: NetworkNode): string {
  return [node.city, node.country].filter(Boolean).join(", ");
}

/** Products that lose sales, and whether the scenario touched anything. */
export function impactedProducts(result: DisruptionResult) {
  return result.products.filter((p) => p.impacted);
}

const EVENT_COLOR: Record<string, string> = { CRITICAL: "var(--chart-high)", WARNING: "var(--chart-medium)", INFO: "var(--chart-1)" };
const EDGE_STYLE: Record<NetworkEdge["kind"], { stroke: string; dash?: string; opacity: number }> = {
  lane: { stroke: "var(--chart-1)", opacity: 0.75 },
  transfer: { stroke: "var(--chart-3)", opacity: 0.75, dash: "8 4" },
  potential: { stroke: "var(--chart-unknown)", opacity: 0.45, dash: "2 4" },
};

function NetworkMap({ network, selectedId, onSelect }: { network: NetworkResponse; selectedId: string | null; onSelect: (id: string) => void }) {
  const layout = useMemo(() => layoutNetwork(network.nodes), [network.nodes]);
  const peaks = useMemo(() => edgePeaks(network.edges), [network.edges]);
  const shownNodes = network.nodes.filter((n) => layout.points.has(n.id));
  const labels = useMemo(
    () =>
      placeLabels(
        network.nodes.flatMap((n) => {
          const pt = layout.points.get(n.id);
          return pt ? [{ id: n.id, x: pt.x, y: pt.y, r: nodeRadius(n), text: shortName(n.name) }] : [];
        }),
      ),
    [network.nodes, layout],
  );
  const events = layout.mode === "geo" ? network.events.filter((e) => e.latitude !== null && e.longitude !== null) : [];

  const description =
    layout.mode === "geo"
      ? `${shownNodes.length} nodes placed by latitude and longitude. The table below lists every node.`
      : "No node has coordinates yet, so suppliers are shown on the left and locations on the right. The table below lists every node.";

  return (
    <Card>
      <CardHeader>
        <CardTitle>Network map</CardTitle>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <svg viewBox={`0 0 ${MAP_WIDTH} ${MAP_HEIGHT}`} className="h-auto w-full rounded-lg border bg-muted/40" role="group" aria-label="Supply network map. Each node is a button that opens its details.">
          {events.map((e) => {
            if (!layout.project || e.latitude === null || e.longitude === null) return null;
            const pt = layout.project(e.latitude, e.longitude);
            return (
              <circle key={`event-${e.id}`} cx={pt.x} cy={pt.y} r={Math.max(e.effective_radius_km * layout.pxPerKm, 6)} fill={EVENT_COLOR[e.severity] ?? EVENT_COLOR.INFO} fillOpacity={0.18} stroke={EVENT_COLOR[e.severity] ?? EVENT_COLOR.INFO} strokeOpacity={0.5} strokeDasharray="4 3">
                <title>{`${e.title} (${e.severity.toLowerCase()}), radius ${Math.round(e.effective_radius_km)} km`}</title>
              </circle>
            );
          })}
          {network.edges.map((edge) => {
            const a = layout.points.get(edge.source);
            const b = layout.points.get(edge.target);
            if (!a || !b) return null;
            const style = EDGE_STYLE[edge.kind];
            return (
              <line key={edge.id} x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke={style.stroke} strokeOpacity={style.opacity} strokeWidth={edgeWidth(edge, peaks)} strokeDasharray={style.dash} strokeLinecap="round">
                <title>{edgeText(edge)}</title>
              </line>
            );
          })}
          {shownNodes.map((n) => {
            const pt = layout.points.get(n.id);
            if (!pt) return null;
            const r = nodeRadius(n);
            const selected = n.id === selectedId;
            const fill = RISK_CHART_COLOR[normalizeRisk(n.risk)];
            return (
              <g
                key={n.id}
                role="button"
                tabIndex={0}
                aria-label={`${nodeLabel(n)}, risk ${normalizeRisk(n.risk).toLowerCase()}`}
                aria-pressed={selected}
                className="cursor-pointer outline-none [&:focus-visible_.ring]:stroke-[var(--ring)] [&:focus-visible_.ring]:opacity-100"
                onClick={() => onSelect(n.id)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onSelect(n.id);
                  }
                }}
              >
                <title>{`${nodeLabel(n)} - ${n.risk_reason}`}</title>
                {n.type === "supplier" ? (
                  <rect className="ring" x={pt.x - r - 3} y={pt.y - r - 3} width={2 * r + 6} height={2 * r + 6} rx={5} fill="none" stroke={selected ? "var(--foreground)" : "transparent"} strokeWidth={3} opacity={selected ? 1 : 0} />
                ) : (
                  <circle className="ring" cx={pt.x} cy={pt.y} r={r + 3} fill="none" stroke={selected ? "var(--foreground)" : "transparent"} strokeWidth={3} opacity={selected ? 1 : 0} />
                )}
                {n.type === "supplier" ? (
                  <rect x={pt.x - r} y={pt.y - r} width={2 * r} height={2 * r} rx={4} fill={fill} stroke="var(--card)" strokeWidth={2} />
                ) : (
                  <circle cx={pt.x} cy={pt.y} r={r} fill={fill} stroke="var(--card)" strokeWidth={2} />
                )}
                <text x={pt.x} y={pt.y + 4} textAnchor="middle" fontSize={12} fontWeight={700} fill="var(--card)" aria-hidden="true">
                  {riskGlyph(n.risk)}
                </text>
                <text
                  {...labelAttrs(labels.get(n.id) ?? "below", pt, r)}
                  fontSize={11}
                  fill="var(--foreground)"
                  stroke="var(--card)"
                  strokeWidth={3}
                  paintOrder="stroke"
                  aria-hidden="true"
                >
                  {shortName(n.name)}
                </text>
              </g>
            );
          })}
        </svg>
        <ul className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted-foreground" aria-label="Map legend">
          <li>Squares: suppliers. Circles: locations.</li>
          <li>Letter and colour: risk (C critical, H high, M medium, L low, ? unknown).</li>
          <li>Solid lines: purchase-order lanes, wider is more volume. Dashed: transfers. Dotted: possible lanes.</li>
          {events.length > 0 && <li>Large translucent discs: outside events.</li>}
        </ul>
      </CardContent>
    </Card>
  );
}

function NodeTable({ nodes, selectedId, onSelect }: { nodes: NetworkNode[]; selectedId: string | null; onSelect: (id: string) => void }) {
  const [search, setSearch] = useState("");
  const [type, setType] = useState<"all" | NetworkNode["type"]>("all");
  const searchId = useId();
  const rows = useMemo(() => filterNodes(nodes, search, type), [nodes, search, type]);

  const columns: Column<NetworkNode>[] = [
    { key: "type", header: "Type", cell: (n) => (n.type === "supplier" ? "Supplier" : "Location"), sort: (n) => n.type },
    { key: "name", header: "Name", cell: (n) => n.name, sort: (n) => n.name },
    { key: "place", header: "Place", cell: (n) => place(n) || "—", sort: (n) => place(n) },
    { key: "risk", header: "Risk", cell: (n) => <RiskBadge risk={n.risk} />, sort: (n) => riskRank(n.risk) },
    { key: "why", header: "Why", cell: (n) => n.risk_reason, className: "min-w-64" },
    { key: "po", header: "Open orders", align: "right", cell: (n) => formatNumber(n.metrics.open_orders ?? 0), sort: (n) => n.metrics.open_orders ?? 0 },
    { key: "map", header: "On map", cell: (n) => (n.has_coordinates ? "Yes" : "No"), sort: (n) => (n.has_coordinates ? 1 : 0) },
    {
      key: "inspect",
      header: "Details",
      cell: (n) => (
        <Button variant={n.id === selectedId ? "default" : "outline"} size="sm" aria-pressed={n.id === selectedId} aria-label={`Inspect ${nodeLabel(n)}`} onClick={() => onSelect(n.id)}>
          Inspect
        </Button>
      ),
    },
  ];

  return (
    <Card>
      <CardHeader>
        <CardTitle>Nodes</CardTitle>
        <CardDescription>Every supplier and location, including those without coordinates (they are not drawn on the map).</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap items-end gap-4">
          <div className="min-w-60 flex-1 space-y-1.5">
            <Label htmlFor={searchId}>Search name or place</Label>
            <Input id={searchId} type="search" value={search} onChange={(e) => setSearch(e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={`${searchId}-type`}>Show</Label>
            <Select id={`${searchId}-type`} value={type} onChange={(e) => setType(e.target.value as typeof type)}>
              <option value="all">Suppliers and locations</option>
              <option value="supplier">Suppliers</option>
              <option value="location">Locations</option>
            </Select>
          </div>
        </div>
        <p className="text-sm text-muted-foreground" aria-live="polite">
          {rows.length} of {nodes.length} nodes
        </p>
        <DataTable caption="Supply network nodes" columns={columns} rows={rows} rowKey={(n) => n.id} pageSize={10} emptyMessage="No node matches this search." />
      </CardContent>
    </Card>
  );
}

const productColumns = (type: NetworkNode["type"]): Column<NodeProduct>[] => [
  { key: "code", header: "Code", cell: (p) => p.product_code, sort: (p) => p.product_code },
  { key: "name", header: "Product", cell: (p) => p.product_name, sort: (p) => p.product_name },
  ...(type === "supplier"
    ? ([
        { key: "pref", header: "Preferred", cell: (p) => (p.is_preferred ? "Yes" : "No") },
        { key: "lt", header: "Lead time (days)", align: "right", cell: (p) => formatNumber(p.lead_time_days, 1) },
        { key: "cost", header: "Unit cost", align: "right", cell: (p) => (p.unit_cost === null || p.unit_cost === undefined ? "—" : `${formatNumber(p.unit_cost, 2)} ${p.currency ?? ""}`.trim()) },
      ] satisfies Column<NodeProduct>[])
    : ([
        { key: "oh", header: "On hand", align: "right", cell: (p) => formatNumber(p.on_hand), sort: (p) => num(p.on_hand) },
        { key: "av", header: "Available", align: "right", cell: (p) => formatNumber(p.available) },
        { key: "dd", header: "Daily demand", align: "right", cell: (p) => formatNumber(p.daily_demand, 1) },
        { key: "cov", header: "Coverage (days)", align: "right", cell: (p) => formatNumber(p.coverage_days, 1), sort: (p) => num(p.coverage_days) },
        { key: "risk", header: "Risk", cell: (p) => <RiskBadge risk={p.risk} />, sort: (p) => riskRank(p.risk) },
      ] satisfies Column<NodeProduct>[])),
];

const orderColumns: Column<NodeOpenOrder>[] = [
  { key: "id", header: "PO", cell: (o) => `#${o.id}`, sort: (o) => o.id },
  { key: "code", header: "Product", cell: (o) => o.product_code },
  { key: "qty", header: "Open quantity", align: "right", cell: (o) => formatNumber(o.quantity) },
  { key: "exp", header: "Expected", cell: (o) => formatDate(o.expected_date), sort: (o) => o.expected_date },
  { key: "loc", header: "Location", cell: (o) => o.location_code ?? "—" },
  { key: "late", header: "Overdue", cell: (o) => (o.overdue ? "Yes" : "No"), sort: (o) => (o.overdue ? 0 : 1) },
];

function NodeDetailsPanel({ node }: { node: NetworkNode }) {
  const query = useQuery({
    queryKey: ["network-node", node.type, node.ref_id],
    queryFn: () => get<NodeDetails>(`/network/nodes/${node.type}/${node.ref_id}`),
  });
  const external = node.external_risk;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-3">
          <span>{node.name}</span>
          <RiskBadge risk={node.risk} />
        </CardTitle>
        <CardDescription>{node.risk_reason}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {external?.explanation && (
          <Alert variant="info">
            <AlertDescription className="mt-0">{external.explanation}</AlertDescription>
          </Alert>
        )}
        <QueryBoundary query={query}>
          {(details) => (
            <div className="grid gap-6 xl:grid-cols-2">
              <section aria-label="Products">
                <h3 className="mb-2 text-sm font-semibold">Products ({details.products_total})</h3>
                {details.products.length === 0 ? <p className="text-sm text-muted-foreground">None.</p> : <DataTable caption={`Products of ${node.name}`} columns={productColumns(node.type)} rows={details.products} rowKey={(p) => p.product_id} pageSize={10} />}
              </section>
              <section aria-label="Open purchase orders">
                <h3 className="mb-2 text-sm font-semibold">Open purchase orders ({details.open_orders_total})</h3>
                {details.open_orders.length === 0 ? <p className="text-sm text-muted-foreground">None.</p> : <DataTable caption={`Open purchase orders of ${node.name}`} columns={orderColumns} rows={details.open_orders} rowKey={(o) => o.id} pageSize={10} />}
              </section>
              {(details.products_total > details.products.length || details.open_orders_total > details.open_orders.length) && <p className="text-xs text-muted-foreground xl:col-span-2">Lists show the first 200 rows.</p>}
            </div>
          )}
        </QueryBoundary>
      </CardContent>
    </Card>
  );
}

const disruptionColumns: Column<DisruptionResult["products"][number]>[] = [
  { key: "code", header: "Product", cell: (p) => p.product_code, sort: (p) => p.product_code },
  { key: "name", header: "Name", cell: (p) => p.product_name, sort: (p) => p.product_name },
  { key: "risk", header: "Risk", cell: (p) => <RiskBadge risk={p.risk} />, sort: (p) => riskRank(p.risk) },
  { key: "day", header: "Stockout day", align: "right", cell: (p) => (p.stockout_day === null ? "—" : formatNumber(p.stockout_day)), sort: (p) => p.stockout_day },
  { key: "prob", header: "Stockout probability", align: "right", cell: (p) => formatPercent(p.stockout_probability), sort: (p) => num(p.stockout_probability) },
  { key: "lost", header: "Lost units", align: "right", cell: (p) => formatNumber(p.additional_lost_units), sort: (p) => num(p.additional_lost_units) },
  { key: "rev", header: "Revenue at risk", align: "right", cell: (p) => formatNumber(p.revenue_at_risk), sort: (p) => num(p.revenue_at_risk) },
  { key: "alt", header: "Has other supplier", cell: (p) => (p.has_alternative ? "Yes" : "No") },
];

const disruptionLocationColumns: Column<DisruptionResult["locations"][number]>[] = [
  { key: "code", header: "Code", cell: (l) => l.code },
  { key: "name", header: "Location", cell: (l) => l.name },
  { key: "n", header: "Impacted products", align: "right", cell: (l) => formatNumber(l.impacted_products) },
  { key: "why", header: "Why", cell: (l) => l.reason },
];

function Disruption({ node, currency }: { node: NetworkNode; currency: string }) {
  const [days, setDays] = useState(14);
  const [maxProducts, setMaxProducts] = useState(200);
  const [runs, setRuns] = useState(50);
  const valid = Number.isInteger(days) && days >= 1 && days <= 365 && Number.isInteger(maxProducts) && maxProducts >= 1 && maxProducts <= 500;

  const simulate = useMutation({
    mutationFn: () => post<DisruptionResult>("/network/disruption", { node_type: node.type, node_id: node.ref_id, days, max_products: maxProducts, monte_carlo_runs: runs }),
  });
  const result = simulate.data && simulate.data.node.id === node.ref_id && simulate.data.node.type === node.type ? simulate.data : null;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Disruption mode</CardTitle>
        <CardDescription>
          Close this node and run the scenario simulation for every product it affects. A supplier cannot ship (no orders, shipments due are lost); a location is closed (serves nothing, shipments wait). Nothing is saved.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <form
          className="grid gap-4 sm:grid-cols-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (valid) simulate.mutate();
          }}
        >
          <NumberField label="Closed for (days)" value={days} min={1} max={365} onChange={setDays} />
          <NumberField label="Max products simulated" value={maxProducts} min={1} max={500} onChange={setMaxProducts} />
          <SelectField label="Monte Carlo runs" value={String(runs)} onChange={(v) => setRuns(Number(v))} options={MONTE_CARLO_RUNS.map((r): [string, string] => [String(r), String(r)])} />
          <div className="sm:col-span-3">
            <Button type="submit" disabled={!valid || simulate.isPending}>
              {simulate.isPending ? "Simulating every affected product..." : `Close ${node.name} for ${Number.isFinite(days) ? days : "?"} days`}
            </Button>
          </div>
        </form>
        <ActionError error={simulate.error} />
        <div aria-live="polite">
          {result && <DisruptionResultView result={result} currency={currency} />}
        </div>
      </CardContent>
    </Card>
  );
}

function DisruptionResultView({ result, currency }: { result: DisruptionResult; currency: string }) {
  const s = result.summary;
  const rows = impactedProducts(result);
  return (
    <div className="space-y-4">
      <section aria-label="Disruption results" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard label="Revenue at risk" value={`${formatNumber(s.revenue_at_risk)} ${currency}`} />
        <KpiCard label="Products impacted" value={`${s.impacted_products} of ${s.affected_products}`} />
        <KpiCard label="Lost units" value={formatNumber(s.lost_units)} />
        <KpiCard label="Locations affected" value={formatNumber(s.impacted_locations)} />
      </section>
      <p className="text-sm text-muted-foreground">{result.scenario.assumptions}</p>
      {s.truncated && (
        <Alert variant="warning">
          <AlertDescription className="mt-0">
            Only the {s.simulated_products} most exposed of {s.affected_products} products were simulated.
          </AlertDescription>
        </Alert>
      )}
      {s.revenue_unknown_products > 0 && (
        <Alert variant="warning">
          <AlertDescription className="mt-0">
            {s.revenue_unknown_products} impacted products have no exchange rate to {currency}: their revenue is not counted.
          </AlertDescription>
        </Alert>
      )}
      {s.blocked_open_orders > 0 && (
        <p className="text-sm text-muted-foreground">
          {s.blocked_open_orders} open purchase orders ({formatNumber(s.blocked_open_quantity)} units) are affected.
        </p>
      )}
      {rows.length > 0 ? (
        <DataTable caption="Products that lose sales in this scenario" columns={disruptionColumns} rows={rows} rowKey={(p) => p.product_id} pageSize={15} />
      ) : (
        <Alert variant="success">
          <CircleCheck aria-hidden="true" />
          <AlertDescription className="mt-0">No product loses sales in this scenario.</AlertDescription>
        </Alert>
      )}
      {result.locations.length > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer font-medium text-primary">Locations affected ({result.locations.length})</summary>
          <div className="mt-2">
            <DataTable caption="Locations affected" columns={disruptionLocationColumns} rows={result.locations} rowKey={(l) => l.location_id} />
          </div>
        </details>
      )}
    </div>
  );
}

const eventColumns: Column<NetworkEvent>[] = [
  { key: "sev", header: "Severity", cell: (e) => <SeverityBadge severity={e.severity} />, sort: (e) => severityRank(e.severity) },
  { key: "title", header: "Event", cell: (e) => e.title, className: "min-w-64" },
  { key: "src", header: "Source", cell: (e) => e.provider.toUpperCase() },
  { key: "nodes", header: "Nodes", align: "right", cell: (e) => formatNumber(e.node_ids.length) },
  { key: "radius", header: "Radius (km)", align: "right", cell: (e) => formatNumber(e.effective_radius_km) },
  {
    key: "link",
    header: "Source link",
    cell: (e) => {
      const href = safeExternalUrl(e.source_url);
      return href ? (
        <a href={href} target="_blank" rel="noopener noreferrer" className="text-primary underline underline-offset-2">
          Open<span className="sr-only"> {e.title} (new tab)</span>
        </a>
      ) : (
        "—"
      );
    },
  },
];

function Geocode() {
  const run = useMutation({ mutationFn: () => post<GeocodeResult>("/network/geocode", { limit: 10 }) });
  return (
    <div className="space-y-2">
      <Button variant="outline" onClick={() => run.mutate()} disabled={run.isPending}>
        <MapPinOff aria-hidden="true" />
        {run.isPending ? "Looking up addresses..." : "Geocode addresses (up to 10 lookups)"}
      </Button>
      <div aria-live="polite">
        {run.data && (
          <Alert variant={run.data.error ? "warning" : "success"}>
            <AlertDescription className="mt-0">
              Found {run.data.geocoded} new, {run.data.from_cache} from cache, {run.data.not_found} not found; {run.data.remaining} left. Reload the page to see new positions.
              {run.data.error ? ` ${run.data.error}` : ""}
            </AlertDescription>
          </Alert>
        )}
      </div>
      <ActionError error={run.error} />
    </div>
  );
}

function Network({ network }: { network: NetworkResponse }) {
  const { canAdmin } = usePermissions();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = network.nodes.find((n) => n.id === selectedId) ?? null;
  const s = network.summary;
  const events = [...network.events].sort((a, b) => severityRank(a.severity) - severityRank(b.severity));

  return (
    <div className="space-y-6">
      <section aria-label="Key figures" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard label="Suppliers" value={formatNumber(s.suppliers)} icon={<Factory />} />
        <KpiCard label="Locations" value={formatNumber(s.locations)} icon={<Warehouse />} />
        <KpiCard label="Lanes with orders" value={formatNumber(s.lanes)} icon={<Route />} />
        <KpiCard label="Not on the map" value={formatNumber(s.nodes_without_coordinates)} icon={<MapPinOff />} />
      </section>

      {s.purchase_orders_truncated && (
        <Alert variant="warning">
          <AlertDescription className="mt-0">Very many purchase orders in this window: lane volumes cover the most recent ones only.</AlertDescription>
        </Alert>
      )}

      <NetworkMap network={network} selectedId={selectedId} onSelect={setSelectedId} />

      {events.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Outside events touching your network ({events.length})</CardTitle>
            <CardDescription>Weather, disasters and news matched to your suppliers and locations. Details and settings: External Signals.</CardDescription>
          </CardHeader>
          <CardContent>
            <DataTable caption="Outside events touching the network" columns={eventColumns} rows={events} rowKey={(e) => e.id} pageSize={10} />
          </CardContent>
        </Card>
      )}

      {(s.nodes_without_coordinates > 0 || canAdmin) && (
        <Card>
          <CardHeader>
            <CardTitle>Nodes without coordinates ({s.nodes_without_coordinates})</CardTitle>
            <CardDescription>Set latitude and longitude under Administration, or geocode their addresses.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            {s.nodes_without_coordinates > 0 && <p className="text-sm text-muted-foreground">They are listed in the nodes table below with On map = No.</p>}
            {canAdmin ? <Geocode /> : <p className="text-sm text-muted-foreground">An administrator can geocode addresses.</p>}
          </CardContent>
        </Card>
      )}

      <NodeTable nodes={network.nodes} selectedId={selectedId} onSelect={setSelectedId} />

      <div aria-live="polite" className="space-y-6">
        {selected ? (
          <>
            <NodeDetailsPanel key={selected.id} node={selected} />
            <Disruption key={`disruption-${selected.id}`} node={selected} currency={network.base_currency} />
          </>
        ) : (
          <p className="text-sm text-muted-foreground">Select a node on the map or in the table to see its products and open purchase orders, or to close it for a few days and see what breaks.</p>
        )}
      </div>
    </div>
  );
}

export function NetworkPage() {
  const [days, setDays] = useState<number>(90);
  const query = useQuery({ queryKey: ["network", days], queryFn: () => get<NetworkResponse>("/network", { days }) });

  return (
    <>
      <PageHeader
        title="Supply network"
        description="Suppliers and locations coloured by risk. Line width shows order or transfer volume. Select a node to see its products and open purchase orders, or close it for a few days to see what breaks."
      />
      <div className="mb-6 max-w-xs">
        <SelectField label="Volume window (days)" value={String(days)} onChange={(v) => setDays(Number(v))} options={WINDOW_DAYS.map((d): [string, string] => [String(d), `${d} days`])} />
      </div>
      <QueryBoundary query={query}>
        {(network) =>
          !network.nodes.some((n) => n.type === "supplier") && network.nodes.length <= 1 ? (
            <EmptyState icon={<NetworkIcon className="size-8" />} title="No network to show yet" description="Add suppliers and locations in Data Management (with latitude and longitude, or an address to geocode) to see the network." />
          ) : (
            <Network network={network} />
          )
        }
      </QueryBoundary>
    </>
  );
}
