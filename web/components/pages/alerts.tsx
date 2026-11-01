"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BellRing, CircleCheck, OctagonAlert, Play, TriangleAlert } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { RiskTrendChart } from "@/components/charts/trend-chart";
import { DataTable, type Column } from "@/components/data-table";
import { NumberField, SelectField } from "@/components/form-fields";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { SeverityBadge, severityRank } from "@/components/severity-badge";
import { ActionError, EmptyState, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { del, get, patch, post } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import type { SnapshotSummaryPoint } from "@/lib/api/types";
import { usePermissions } from "@/lib/auth/user";
import { formatDateTime, formatNumber } from "@/lib/utils";

type AlertRow = components["schemas"]["AlertOut"];
type RuleRow = components["schemas"]["AlertRuleOut"];
type RuleTest = components["schemas"]["RuleTestOut"];
type JobRun = components["schemas"]["JobRunOut"];
type RuleType = components["schemas"]["AlertRuleCreate"]["type"];
type Channel = components["schemas"]["AlertRuleCreate"]["channel"];

export type AlertStatusFilter = "LIVE" | "OPEN" | "ACKNOWLEDGED" | "RESOLVED";
export const STATUS_FILTERS: Array<[AlertStatusFilter, string]> = [
  ["LIVE", "Open + acknowledged"],
  ["OPEN", "Open"],
  ["ACKNOWLEDGED", "Acknowledged"],
  ["RESOLVED", "Resolved"],
];

/** Rule types: label, threshold label (null = no threshold) and default threshold. Mirrors the Streamlit page. */
export const RULE_TYPES: Record<RuleType, { label: string; threshold: string | null; default: number | null }> = {
  STOCKOUT_WITHIN_DAYS: { label: "Stockout within N days", threshold: "Days of cover", default: 7 },
  BELOW_REORDER_POINT: { label: "Below reorder point", threshold: null, default: null },
  PO_OVERDUE: { label: "Purchase order overdue", threshold: "Days late (grace)", default: 0 },
  SUPPLIER_RELIABILITY_DROP: { label: "Supplier reliability below", threshold: "Reliability floor (0-1)", default: 0.9 },
  FORECAST_SPIKE: { label: "Demand spike", threshold: "Rise over the previous 28 days (0.5 = +50%)", default: 0.5 },
  EXPIRY_RISK: { label: "Expiry risk", threshold: "Look-ahead days", default: 30 },
  EXTERNAL_EVENT: { label: "External event (weather, disaster, news)", threshold: null, default: null },
};

export const CHANNELS: Array<[Channel, string]> = [
  ["NONE", "In-app only"],
  ["EMAIL", "Email"],
  ["SLACK", "Slack"],
  ["TEAMS", "Teams"],
];

export function ruleTypeLabel(type: string): string {
  return type in RULE_TYPES ? RULE_TYPES[type as RuleType].label : type;
}

/** Which alerts an action applies to: acknowledge only open alerts, resolve everything not yet resolved. */
export function actionableIds(rows: AlertRow[], selected: ReadonlySet<number>, action: "acknowledge" | "resolve"): number[] {
  return rows
    .filter((r) => selected.has(r.id))
    .filter((r) => (action === "acknowledge" ? r.status === "OPEN" : r.status !== "RESOLVED"))
    .map((r) => r.id);
}

export function alertCounts(rows: AlertRow[]): { total: number; critical: number; warning: number; info: number; open: number } {
  return {
    total: rows.length,
    critical: rows.filter((r) => r.severity === "CRITICAL").length,
    warning: rows.filter((r) => r.severity === "WARNING").length,
    info: rows.filter((r) => r.severity === "INFO").length,
    open: rows.filter((r) => r.status === "OPEN").length,
  };
}

export function parseRecipients(text: string): string[] {
  return text.split(/[,\n;]/).map((s) => s.trim()).filter(Boolean);
}

export interface RuleFormState {
  type: RuleType;
  name: string;
  threshold: number;
  channel: Channel;
  recipients: string;
  webhookUrl: string;
  digest: boolean;
  isActive: boolean;
}

export function ruleFormFrom(rule: RuleRow | null): RuleFormState {
  if (!rule) {
    const type: RuleType = "STOCKOUT_WITHIN_DAYS";
    return { type, name: RULE_TYPES[type].label, threshold: RULE_TYPES[type].default ?? 0, channel: "NONE", recipients: "", webhookUrl: "", digest: false, isActive: true };
  }
  const type = (rule.type in RULE_TYPES ? rule.type : "STOCKOUT_WITHIN_DAYS") as RuleType;
  return {
    type,
    name: rule.name,
    threshold: rule.threshold ?? RULE_TYPES[type].default ?? 0,
    channel: (["NONE", "EMAIL", "SLACK", "TEAMS"].includes(rule.channel) ? rule.channel : "NONE") as Channel,
    recipients: (rule.recipients ?? []).join(", "),
    webhookUrl: "",
    digest: rule.digest,
    isActive: rule.is_active,
  };
}

/** The request body for creating or updating a rule. A stored webhook is kept unless a new URL is typed. */
export function ruleBody(form: RuleFormState, mode: "create" | "edit"): Record<string, unknown> {
  const threshold = RULE_TYPES[form.type].threshold ? form.threshold : null;
  const body: Record<string, unknown> = { name: form.name.trim(), threshold, channel: form.channel };
  if (form.channel === "EMAIL") body.recipients = parseRecipients(form.recipients);
  if ((form.channel === "SLACK" || form.channel === "TEAMS") && form.webhookUrl.trim()) body.webhook_url = form.webhookUrl.trim();
  if (form.channel !== "NONE") body.digest = form.digest;
  if (mode === "create") body.type = form.type;
  else body.is_active = form.isActive;
  return body;
}

function Trend() {
  const query = useQuery({ queryKey: ["risk-snapshots-summary", 90], queryFn: () => get<SnapshotSummaryPoint[]>("/risk-snapshots/summary", { days: 90 }) });
  return (
    <QueryBoundary query={query} skeleton={<div className="h-72 animate-pulse rounded-xl bg-muted" aria-busy="true" />}>
      {(points) =>
        points.length === 0 ? (
          <EmptyState title="No nightly snapshots yet" description="The risk trend appears after the first nightly job run." />
        ) : (
          <RiskTrendChart points={points} />
        )
      }
    </QueryBoundary>
  );
}

function RunJob() {
  const queryClient = useQueryClient();
  const run = useMutation({
    mutationFn: () => post<JobRun>("/jobs/run", { job: "nightly" }),
    onSuccess: () => void queryClient.invalidateQueries(),
  });
  return (
    <div className="space-y-3">
      <Button variant="outline" onClick={() => run.mutate()} disabled={run.isPending}>
        <Play aria-hidden="true" />
        {run.isPending ? "Running..." : "Run the nightly job now"}
      </Button>
      <div aria-live="polite">
        {run.data && (
          <Alert variant={run.data.status === "FAILED" ? "destructive" : "success"}>
            <CircleCheck aria-hidden="true" />
            <AlertDescription className="mt-0">
              Run {run.data.status.toLowerCase()} ({run.data.run_key}).{run.data.error ? ` ${run.data.error}` : ""}
            </AlertDescription>
          </Alert>
        )}
      </div>
      <ActionError error={run.error} />
    </div>
  );
}

function Inbox({ canAct }: { canAct: boolean }) {
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<AlertStatusFilter>("LIVE");
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const query = useQuery({ queryKey: ["alerts", status], queryFn: () => get<AlertRow[]>("/alerts", { status, limit: 500 }) });

  const act = useMutation({
    mutationFn: async ({ ids, action }: { ids: number[]; action: "acknowledge" | "resolve" }) => {
      for (const id of ids) await post(`/alerts/${id}/${action}`);
      return ids.length;
    },
    onSuccess: () => {
      setSelected(new Set());
      void queryClient.invalidateQueries({ queryKey: ["alerts"] });
      void queryClient.invalidateQueries({ queryKey: ["risk-snapshots-summary"] });
    },
  });

  const toggle = (id: number) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <div className="space-y-4">
      <fieldset>
        <legend className="mb-2 text-sm font-medium">Show</legend>
        <div className="flex flex-wrap gap-x-5 gap-y-2">
          {STATUS_FILTERS.map(([value, label]) => (
            <label key={value} className="flex items-center gap-2 text-sm">
              <input
                type="radio"
                name="alert-status"
                className="size-4 accent-[var(--primary)]"
                checked={status === value}
                onChange={() => {
                  setStatus(value);
                  setSelected(new Set());
                }}
              />
              {label}
            </label>
          ))}
        </div>
      </fieldset>

      <QueryBoundary query={query}>
        {(rows) => {
          if (rows.length === 0) {
            return <EmptyState icon={<CircleCheck className="size-8" />} title="No alerts here" description="Alerts are raised by the nightly job from your rules. Add or adjust rules in the Rules tab." />;
          }
          const counts = alertCounts(rows);
          const ackIds = actionableIds(rows, selected, "acknowledge");
          const resolveIds = actionableIds(rows, selected, "resolve");
          const showSelect = canAct && status !== "RESOLVED";
          const sorted = [...rows].sort((a, b) => severityRank(a.severity) - severityRank(b.severity) || b.created_at.localeCompare(a.created_at));
          const columns: Column<AlertRow>[] = [
            ...(showSelect
              ? [
                  {
                    key: "pick",
                    header: "Select",
                    cell: (r: AlertRow) => (
                      <input type="checkbox" className="size-4 accent-[var(--primary)]" aria-label={`Select alert ${r.id}: ${r.message.slice(0, 60)}`} checked={selected.has(r.id)} onChange={() => toggle(r.id)} />
                    ),
                  },
                ]
              : []),
            { key: "sev", header: "Severity", cell: (r) => <SeverityBadge severity={r.severity} />, sort: (r) => severityRank(r.severity) },
            { key: "status", header: "Status", cell: (r) => r.status.charAt(0) + r.status.slice(1).toLowerCase(), sort: (r) => r.status },
            { key: "msg", header: "Alert", cell: (r) => r.message, className: "min-w-72" },
            { key: "rule", header: "Rule", cell: (r) => r.rule_name ?? "—", sort: (r) => r.rule_name },
            { key: "prod", header: "Product", cell: (r) => r.product_code ?? r.supplier_name ?? "—", sort: (r) => r.product_code ?? r.supplier_name },
            { key: "loc", header: "Location", cell: (r) => r.location_code ?? "—", sort: (r) => r.location_code },
            { key: "raised", header: "Raised", cell: (r) => formatDateTime(r.created_at), sort: (r) => r.created_at },
            { key: "seen", header: "Last seen", cell: (r) => formatDateTime(r.last_seen_at), sort: (r) => r.last_seen_at },
          ];

          return (
            <div className="space-y-4">
              <section aria-label="Alert counts" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
                <KpiCard label="Alerts shown" value={formatNumber(counts.total)} icon={<BellRing />} />
                <KpiCard label="Critical" value={formatNumber(counts.critical)} icon={<OctagonAlert />} />
                <KpiCard label="Warning" value={formatNumber(counts.warning)} icon={<TriangleAlert />} />
                <KpiCard label="Not yet acknowledged" value={formatNumber(counts.open)} icon={<BellRing />} />
              </section>
              <DataTable caption="Alerts" columns={columns} rows={sorted} rowKey={(r) => r.id} pageSize={20} />
              {showSelect && (
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center gap-3">
                    <Button variant="outline" disabled={ackIds.length === 0 || act.isPending} onClick={() => act.mutate({ ids: ackIds, action: "acknowledge" })}>
                      Acknowledge{ackIds.length ? ` (${ackIds.length})` : ""}
                    </Button>
                    <Button disabled={resolveIds.length === 0 || act.isPending} onClick={() => act.mutate({ ids: resolveIds, action: "resolve" })}>
                      Resolve{resolveIds.length ? ` (${resolveIds.length})` : ""}
                    </Button>
                    <span className="text-sm text-muted-foreground" aria-live="polite">
                      {act.isPending ? "Working..." : `${selected.size} selected`}
                    </span>
                  </div>
                  <ActionError error={act.error} />
                  <p className="text-xs text-muted-foreground">
                    Acknowledged alerts are not notified again and resolve by themselves when the condition clears. A resolved alert whose condition still holds is raised again at the next nightly run.
                  </p>
                </div>
              )}
            </div>
          );
        }}
      </QueryBoundary>
    </div>
  );
}

function RuleDialog({ rule, onClose }: { rule: RuleRow | null; onClose: () => void }) {
  const queryClient = useQueryClient();
  const nameId = useId();
  const recipientsId = useId();
  const urlId = useId();
  const [form, setForm] = useState<RuleFormState>(() => ruleFormFrom(rule));
  const [testResult, setTestResult] = useState<RuleTest | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const set = <K extends keyof RuleFormState>(key: K, value: RuleFormState[K]) => setForm((f) => ({ ...f, [key]: value }));
  const refresh = () => void queryClient.invalidateQueries({ queryKey: ["alert-rules"] });

  const save = useMutation({
    mutationFn: () => (rule ? patch<RuleRow>(`/alert-rules/${rule.id}`, ruleBody(form, "edit")) : post<RuleRow>("/alert-rules", ruleBody(form, "create"))),
    onSuccess: () => {
      refresh();
      onClose();
    },
  });
  const test = useMutation({ mutationFn: () => post<RuleTest>(`/alert-rules/${rule?.id}/test`), onSuccess: setTestResult });
  const remove = useMutation({
    mutationFn: () => del<void>(`/alert-rules/${rule?.id}`),
    onSuccess: () => {
      refresh();
      void queryClient.invalidateQueries({ queryKey: ["alerts"] });
      onClose();
    },
  });

  const thresholdLabel = RULE_TYPES[form.type].threshold;
  const valid = form.name.trim().length > 0 && (!thresholdLabel || (Number.isFinite(form.threshold) && form.threshold >= 0));

  return (
    <Dialog open onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-auto">
        <DialogHeader>
          <DialogTitle>{rule ? `Edit rule: ${rule.name}` : "Add an alert rule"}</DialogTitle>
          <DialogDescription>Alerts are raised by the nightly job from your rules.</DialogDescription>
        </DialogHeader>
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (valid) save.mutate();
          }}
        >
          {!rule && (
            <SelectField
              label="Type"
              value={form.type}
              onChange={(v) => {
                const type = v as RuleType;
                setForm((f) => ({ ...f, type, name: RULE_TYPES[type].label, threshold: RULE_TYPES[type].default ?? 0 }));
              }}
              options={(Object.keys(RULE_TYPES) as RuleType[]).map((t): [string, string] => [t, RULE_TYPES[t].label])}
            />
          )}
          <div className="space-y-1.5">
            <Label htmlFor={nameId}>Name</Label>
            <Input id={nameId} value={form.name} maxLength={100} onChange={(e) => set("name", e.target.value)} required />
          </div>
          {thresholdLabel && <NumberField label={thresholdLabel} value={form.threshold} min={0} max={730} step={0.05} onChange={(v) => set("threshold", v)} />}
          <SelectField label="Channel" value={form.channel} onChange={(v) => set("channel", v as Channel)} options={CHANNELS} />
          {form.channel === "EMAIL" && (
            <div className="space-y-1.5">
              <Label htmlFor={recipientsId}>Recipients</Label>
              <Input id={recipientsId} value={form.recipients} onChange={(e) => set("recipients", e.target.value)} aria-describedby={`${recipientsId}-hint`} />
              <p id={`${recipientsId}-hint`} className="text-xs text-muted-foreground">
                Comma-separated; your company&apos;s users or email domain.
              </p>
            </div>
          )}
          {(form.channel === "SLACK" || form.channel === "TEAMS") && (
            <div className="space-y-1.5">
              <Label htmlFor={urlId}>Incoming webhook URL</Label>
              <Input id={urlId} type="password" autoComplete="off" value={form.webhookUrl} onChange={(e) => set("webhookUrl", e.target.value)} aria-describedby={`${urlId}-hint`} />
              <p id={`${urlId}-hint`} className="text-xs text-muted-foreground">
                {rule?.webhook_url_masked ? `Stored: ${rule.webhook_url_masked}. Leave empty to keep it.` : "An https webhook URL."}
              </p>
            </div>
          )}
          {form.channel !== "NONE" && (
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" className="size-4 accent-[var(--primary)]" checked={form.digest} onChange={(e) => set("digest", e.target.checked)} />
              Daily digest (one message a day instead of one per run)
            </label>
          )}
          {rule && (
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" className="size-4 accent-[var(--primary)]" checked={form.isActive} onChange={(e) => set("isActive", e.target.checked)} />
              Active
            </label>
          )}
          <ActionError error={save.error ?? test.error ?? remove.error} />
          <div aria-live="polite">
            {testResult && (
              <Alert variant={testResult.status === "SENT" ? "success" : "warning"}>
                <AlertDescription className="mt-0">
                  Test message: {testResult.status.toLowerCase()}
                  {testResult.error ? `: ${testResult.error}` : ""}
                </AlertDescription>
              </Alert>
            )}
          </div>
          <DialogFooter className="flex-wrap gap-2">
            {rule && (
              <>
                <Button type="button" variant="outline" disabled={rule.channel === "NONE" || test.isPending} onClick={() => test.mutate()}>
                  {test.isPending ? "Sending..." : "Send test message"}
                </Button>
                <Button type="button" variant="destructive" onClick={() => setConfirmDelete(true)}>
                  Delete
                </Button>
              </>
            )}
            <Button type="button" variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" disabled={!valid || save.isPending}>
              {save.isPending ? "Saving..." : rule ? "Save" : "Create rule"}
            </Button>
          </DialogFooter>
        </form>
        <Dialog open={confirmDelete} onOpenChange={setConfirmDelete}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>Delete this rule?</DialogTitle>
              <DialogDescription>Its open alerts are removed with it. This cannot be undone.</DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button variant="outline" onClick={() => setConfirmDelete(false)}>
                Cancel
              </Button>
              <Button
                variant="destructive"
                disabled={remove.isPending}
                onClick={() => {
                  setConfirmDelete(false);
                  remove.mutate();
                }}
              >
                Delete rule
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </DialogContent>
    </Dialog>
  );
}

function Rules({ canEdit }: { canEdit: boolean }) {
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: ["alert-rules"], queryFn: () => get<RuleRow[]>("/alert-rules") });
  const [editing, setEditing] = useState<RuleRow | "new" | null>(null);
  // 3.12: the recommended in-app rules the company does not have yet (by type); none are sent anywhere.
  const recommended = useMutation({
    mutationFn: () => post<RuleRow[]>("/alert-rules/recommended"),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["alert-rules"] }),
  });
  const addRecommended = (
    <Button variant="outline" onClick={() => recommended.mutate()} disabled={recommended.isPending}>
      {recommended.isPending ? "Adding..." : "Add recommended rules"}
    </Button>
  );

  const columns = useMemo<Column<RuleRow>[]>(
    () => [
      { key: "name", header: "Name", cell: (r) => r.name, sort: (r) => r.name },
      { key: "type", header: "Type", cell: (r) => ruleTypeLabel(r.type), sort: (r) => r.type },
      { key: "thr", header: "Threshold", align: "right", cell: (r) => formatNumber(r.threshold, 2), sort: (r) => r.threshold },
      { key: "ch", header: "Channel", cell: (r) => (r.channel === "NONE" ? "In-app only" : r.channel.charAt(0) + r.channel.slice(1).toLowerCase()) },
      { key: "dig", header: "Digest", cell: (r) => (r.digest ? "Yes" : "No") },
      { key: "act", header: "Active", cell: (r) => (r.is_active ? "Yes" : "No"), sort: (r) => (r.is_active ? 1 : 0) },
      { key: "open", header: "Open alerts", align: "right", cell: (r) => formatNumber(r.open_alerts), sort: (r) => r.open_alerts },
      ...(canEdit
        ? [
            {
              key: "edit",
              header: "Actions",
              cell: (r: RuleRow) => (
                <Button variant="outline" size="sm" onClick={() => setEditing(r)} aria-label={`Edit rule ${r.name}`}>
                  Edit
                </Button>
              ),
            },
          ]
        : []),
    ],
    [canEdit],
  );

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-start justify-between gap-3">
        <div>
          <CardTitle>Alert rules</CardTitle>
          <CardDescription>What the nightly job checks, and where it notifies.</CardDescription>
        </div>
        {canEdit && (
          <div className="flex flex-wrap gap-2">
            {addRecommended}
            <Button onClick={() => setEditing("new")}>Add a rule</Button>
          </div>
        )}
      </CardHeader>
      <CardContent className="space-y-3">
        <QueryBoundary query={query}>
          {(rules) =>
            rules.length === 0 ? (
              <EmptyState
                title="No alert rules yet"
                description={
                  canEdit
                    ? "Start with the recommended rules (stock-outs, reorder points, late orders, supplier reliability, demand spikes, expiry), or add your own. Alerts are raised by the nightly job."
                    : "Ask an administrator to add alert rules."
                }
                action={canEdit ? <div className="mt-2">{addRecommended}</div> : undefined}
              />
            ) : (
              <DataTable caption="Alert rules" columns={columns} rows={rules} rowKey={(r) => r.id} />
            )
          }
        </QueryBoundary>
        <ActionError error={recommended.error} />
        {recommended.isSuccess && (
          <p role="status" className="text-sm text-muted-foreground">
            {recommended.data.length === 0
              ? "You already have a rule of every recommended type."
              : `Added ${recommended.data.length} recommended rule${recommended.data.length === 1 ? "" : "s"}. They show alerts here; nothing is emailed.`}
          </p>
        )}
        {!canEdit && <p className="text-sm text-muted-foreground">Only administrators can change alert rules or acknowledge and resolve alerts.</p>}
      </CardContent>
      {editing !== null && <RuleDialog key={editing === "new" ? "new" : editing.id} rule={editing === "new" ? null : editing} onClose={() => setEditing(null)} />}
    </Card>
  );
}

export function AlertsPage() {
  const { canAdmin } = usePermissions();
  return (
    <>
      <PageHeader
        title="Alerts"
        description="Alerts raised by the nightly job from your rules, the risk trend from nightly snapshots, and the rules."
        actions={canAdmin ? <RunJob /> : undefined}
      />
      <div className="space-y-6">
        <Trend />
        <Tabs defaultValue="inbox">
          <TabsList>
            <TabsTrigger value="inbox">Inbox</TabsTrigger>
            <TabsTrigger value="rules">Rules</TabsTrigger>
          </TabsList>
          <TabsContent value="inbox" className="mt-4">
            <Inbox canAct={canAdmin} />
          </TabsContent>
          <TabsContent value="rules" className="mt-4">
            <Rules canEdit={canAdmin} />
          </TabsContent>
        </Tabs>
      </div>
    </>
  );
}
