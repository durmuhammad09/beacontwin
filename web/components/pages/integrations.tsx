"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CirclePause, CirclePlay, ExternalLink, FlaskConical, Plug, RefreshCw, Trash2 } from "lucide-react";
import { useId, useState } from "react";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { DataTable } from "@/components/data-table";
import { CheckField, NumberField, SelectField } from "@/components/form-fields";
import { PageHeader } from "@/components/page-header";
import { safeExternalUrl } from "@/components/pages/billing";
import { ActionError, EmptyState, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { del, get, patch, post, put } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import type { Integration, IntegrationField, IntegrationSettings, IntegrationTestResult, IntegrationType, ShopifyInstall, SyncRun, SyncStatus } from "@/lib/api/types";
import { usePermissions } from "@/lib/auth/user";
import { formatDateTime, titleCase } from "@/lib/utils";

// ---------------------------------------------------------------------------------------------------------------------
// Pure logic (unit-tested)
// ---------------------------------------------------------------------------------------------------------------------

export const STATUS_TEXT: Record<SyncStatus, string> = { RUNNING: "Running", SUCCEEDED: "Succeeded", PARTIAL: "Partial", FAILED: "Failed" };
const STATUS_VARIANT: Record<SyncStatus, "unknown" | "low" | "medium" | "high"> = { RUNNING: "unknown", SUCCEEDED: "low", PARTIAL: "medium", FAILED: "high" };

export function runTotals(run: Pick<SyncRun, "counts">) {
  const totals = { created: 0, updated: 0, unchanged: 0, failed: 0 };
  for (const counts of Object.values(run.counts ?? {})) {
    for (const key of Object.keys(totals) as Array<keyof typeof totals>) totals[key] += counts[key] ?? 0;
  }
  return totals;
}

export function secondsText(ms: number | null | undefined): string {
  return ms === null || ms === undefined ? "—" : `${(ms / 1000).toFixed(1)} s`;
}

/** Credentials to send: the fields that were typed in, plus null for each field to remove. Empty fields keep their stored value. */
export function credentialsPayload(values: Record<string, string>, removed: string[]): Record<string, string | null> {
  const payload: Record<string, string | null> = {};
  for (const [name, value] of Object.entries(values)) if (value !== "") payload[name] = value;
  for (const name of removed) payload[name] = null;
  return payload;
}

export function splitList(text: string): string[] {
  return text.split(",").map((x) => x.trim()).filter(Boolean);
}

export interface SettingsForm {
  entities: string[];
  interval: number;
  locations: string;
  options: Record<string, string>;
  mappings: Record<string, Record<string, string>>;
}

export function initSettingsForm(settings: IntegrationSettings, kind: IntegrationType): SettingsForm {
  const all = Object.keys(kind.entities);
  return {
    entities: settings.entities ?? all,
    interval: settings.sync_interval_minutes ?? 0,
    locations: (settings.locations ?? []).join(", "),
    options: { ...(settings.options ?? {}) },
    mappings: { ...(settings.mappings ?? {}) },
  };
}

export function settingsProblem(form: SettingsForm): string | null {
  if (!Number.isFinite(form.interval) || form.interval < 0 || form.interval > 10080) return "The sync interval must be between 0 and 10080 minutes.";
  return null;
}

/** The settings object sent to PATCH /integrations/{id}. No entity chosen means all of them. */
export function settingsPayload(form: SettingsForm, kind: IntegrationType): IntegrationSettings {
  const all = Object.keys(kind.entities);
  const entities = form.entities.length > 0 ? form.entities : all;
  const mappings: Record<string, Record<string, string>> = {};
  for (const entity of entities) {
    const filled = Object.fromEntries(Object.entries(form.mappings[entity] ?? {}).filter(([, v]) => v.trim() !== ""));
    if (Object.keys(filled).length > 0) mappings[entity] = filled;
  }
  return {
    entities,
    sync_interval_minutes: Math.trunc(form.interval),
    locations: splitList(form.locations),
    options: Object.fromEntries(Object.entries(form.options).filter(([, v]) => v.trim() !== "")),
    mappings,
  };
}

/** A clear sentence when the plan (or a read-only workspace) blocks the action; null for any other error. */
export function planLimitMessage(error: unknown): string | null {
  if (error instanceof ApiError && error.isPaymentRequired) {
    return "Integrations are not part of your current plan, or the workspace is read-only. The account owner can upgrade the plan under Billing.";
  }
  return null;
}

/** The https URL Shopify asks the shop owner to open, and how many minutes it stays valid. Anything else is refused. */
export function installLink(result: Pick<ShopifyInstall, "authorize_url" | "expires_in">): { url: string; minutes: number } | null {
  const url = safeExternalUrl(result.authorize_url);
  return url ? { url, minutes: Math.max(1, Math.round(result.expires_in / 60)) } : null;
}

export function createProblem(name: string, kind: IntegrationType | undefined, options: Record<string, string>): string | null {
  if (!kind) return "Choose a connector.";
  if (!name.trim()) return "Give the integration a name.";
  const missing = kind.option_fields.find((f) => f.required && !(options[f.name] ?? "").trim());
  return missing ? `${missing.label} is required.` : null;
}

// ---------------------------------------------------------------------------------------------------------------------
// Small pieces
// ---------------------------------------------------------------------------------------------------------------------

function MutationError({ error }: { error: unknown }) {
  const plan = planLimitMessage(error);
  if (plan) {
    return (
      <Alert variant="warning">
        <AlertDescription className="mt-0">{plan}</AlertDescription>
      </Alert>
    );
  }
  return <ActionError error={error} />;
}

function RunStatus({ status }: { status: SyncStatus }) {
  return <Badge variant={STATUS_VARIANT[status]}>{STATUS_TEXT[status]}</Badge>;
}

function TextInput({ label, value, onChange, hint, disabled, secret, maxLength }: { label: string; value: string; onChange: (v: string) => void; hint?: string; disabled?: boolean; secret?: boolean; maxLength?: number }) {
  const id = useId();
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        type={secret ? "password" : "text"}
        autoComplete={secret ? "off" : undefined}
        spellCheck={secret ? false : undefined}
        value={value}
        disabled={disabled}
        maxLength={maxLength}
        aria-describedby={hint ? `${id}-hint` : undefined}
        onChange={(e) => onChange(e.target.value)}
      />
      {hint && (
        <p id={`${id}-hint`} className="text-xs text-muted-foreground">
          {hint}
        </p>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------------------
// One integration
// ---------------------------------------------------------------------------------------------------------------------

function RunsTab({ integrationId }: { integrationId: number }) {
  const runs = useQuery({
    queryKey: ["integration-runs", integrationId],
    queryFn: () => get<SyncRun[]>(`/integrations/${integrationId}/runs`),
    refetchInterval: (query) => (query.state.data?.some((r) => r.status === "RUNNING") ? 5000 : false),
  });
  const [selected, setSelected] = useState<number | null>(null);
  const selectId = useId();
  return (
    <QueryBoundary query={runs}>
      {(list) => {
        if (list.length === 0) return <p className="text-sm text-muted-foreground">No syncs yet. Use Sync now to read your data for the first time.</p>;
        const failed = list.filter((r) => r.errors_total > 0);
        const run = failed.find((r) => r.id === selected) ?? failed[0];
        return (
          <div className="space-y-4">
            <DataTable
              caption="Sync history"
              rows={list}
              rowKey={(r) => r.id}
              pageSize={10}
              columns={[
                { key: "s", header: "Started", cell: (r) => formatDateTime(r.started_at), sort: (r) => r.started_at },
                { key: "st", header: "Status", cell: (r) => <RunStatus status={r.status} /> },
                { key: "t", header: "Trigger", cell: (r) => titleCase(r.trigger.toLowerCase()) },
                { key: "c", header: "Created", align: "right", cell: (r) => runTotals(r).created },
                { key: "u", header: "Updated", align: "right", cell: (r) => runTotals(r).updated },
                { key: "n", header: "Unchanged", align: "right", cell: (r) => runTotals(r).unchanged },
                { key: "f", header: "Failed", align: "right", cell: (r) => runTotals(r).failed },
                { key: "d", header: "Duration", align: "right", cell: (r) => secondsText(r.duration_ms) },
              ]}
            />
            {run && (
              <div className="space-y-2">
                <div className="space-y-1.5">
                  <Label htmlFor={selectId}>Errors of run</Label>
                  <SelectNative id={selectId} value={run.id} onChange={setSelected} runs={failed} />
                </div>
                <p className="text-sm text-muted-foreground">
                  {run.errors_total} error(s); the first {(run.errors ?? []).length} are listed.
                </p>
                <DataTable
                  caption="Errors of the selected run"
                  rows={run.errors ?? []}
                  rowKey={(_, i) => i}
                  pageSize={10}
                  columns={["entity", "external_id", "message"].map((key) => ({ key, header: titleCase(key), cell: (e: Record<string, unknown>) => String(e[key] ?? "—"), className: key === "message" ? "min-w-64" : undefined }))}
                />
              </div>
            )}
          </div>
        );
      }}
    </QueryBoundary>
  );
}

function SelectNative({ id, value, onChange, runs }: { id: string; value: number; onChange: (id: number) => void; runs: SyncRun[] }) {
  return (
    <select id={id} value={value} onChange={(e) => onChange(Number(e.target.value))} className="flex h-10 w-full rounded-lg border border-input bg-card px-3 pr-8 text-sm">
      {runs.map((r) => (
        <option key={r.id} value={r.id}>
          {formatDateTime(r.started_at)} ({r.errors_total})
        </option>
      ))}
    </select>
  );
}

function SettingsTab({ integration, kind, canEdit }: { integration: Integration; kind: IntegrationType; canEdit: boolean }) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState<SettingsForm>(() => initSettingsForm(integration.settings ?? {}, kind));
  const entities = Object.keys(kind.entities);
  const problem = settingsProblem(form);
  const save = useMutation({
    mutationFn: () => patch<Integration>(`/integrations/${integration.id}`, { settings: settingsPayload(form, kind) }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["integrations"] }),
  });
  const toggle = (entity: string, on: boolean) => setForm((f) => ({ ...f, entities: on ? [...f.entities, entity] : f.entities.filter((e) => e !== entity) }));
  const setMapping = (entity: string, field: string, value: string) => setForm((f) => ({ ...f, mappings: { ...f.mappings, [entity]: { ...(f.mappings[entity] ?? {}), [field]: value } } }));
  const shownEntities = form.entities.length > 0 ? form.entities : entities;

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (!problem && canEdit) save.mutate();
      }}
    >
      {!canEdit && <p className="text-sm text-muted-foreground">Only an owner or admin can change these settings.</p>}
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">Entities to sync (none selected means all)</legend>
        <div className="flex flex-wrap gap-x-5 gap-y-2">
          {entities.map((entity) => (
            <CheckField key={entity} label={titleCase(entity)} checked={form.entities.includes(entity)} disabled={!canEdit} onChange={(on) => toggle(entity, on)} />
          ))}
        </div>
      </fieldset>
      <div className="grid gap-4 sm:grid-cols-2">
        <NumberField label="Sync every N minutes (0 = manual only)" value={form.interval} onChange={(v) => setForm((f) => ({ ...f, interval: v }))} min={0} max={10080} step={15} disabled={!canEdit} />
        <TextInput label="Only these locations (external ids, comma separated; empty = all)" value={form.locations} onChange={(v) => setForm((f) => ({ ...f, locations: v }))} disabled={!canEdit} />
        {kind.option_fields.map((field) => (
          <TextInput key={field.name} label={field.label} hint={field.description || undefined} value={form.options[field.name] ?? ""} onChange={(v) => setForm((f) => ({ ...f, options: { ...f.options, [field.name]: v } }))} disabled={!canEdit} />
        ))}
      </div>
      <div className="space-y-2">
        <p className="text-sm font-medium">Field mappings</p>
        <p className="text-xs text-muted-foreground">Our field to the column or field name in the source. Empty means the same name.</p>
        {shownEntities.map((entity) => (
          <details key={entity} className="rounded-lg border bg-card p-3">
            <summary className="cursor-pointer text-sm font-semibold">{titleCase(entity)}</summary>
            <div className="mt-3 grid gap-4 sm:grid-cols-2">
              {(kind.entities[entity] ?? []).map((field: IntegrationField) => (
                <TextInput key={field.name} label={`${field.label}${field.required ? " (required)" : ""}`} hint={field.description || undefined} value={form.mappings[entity]?.[field.name] ?? ""} onChange={(v) => setMapping(entity, field.name, v)} disabled={!canEdit} />
              ))}
            </div>
          </details>
        ))}
      </div>
      {problem && (
        <p role="alert" className="text-sm text-destructive">
          {problem}
        </p>
      )}
      {canEdit && (
        <Button type="submit" disabled={save.isPending || !!problem}>
          {save.isPending ? "Saving..." : "Save settings"}
        </Button>
      )}
      <MutationError error={save.error} />
      <div aria-live="polite">{save.isSuccess && <p className="text-sm text-muted-foreground">Settings saved. Changed mappings or options re-read everything on the next sync.</p>}</div>
    </form>
  );
}

function CredentialsTab({ integration, kind }: { integration: Integration; kind: IntegrationType }) {
  const queryClient = useQueryClient();
  // Secrets live only in this component state while typing; they are cleared as soon as the form is submitted and never rendered back.
  const [values, setValues] = useState<Record<string, string>>({});
  const [removed, setRemoved] = useState<string[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [status, setStatus] = useState<"idle" | "saved" | "nothing">("idle");
  const save = useMutation({ mutationFn: (credentials: Record<string, string | null>) => put<Integration>(`/integrations/${integration.id}/credentials`, { credentials }) });

  if (kind.credential_fields.length === 0) return <p className="text-sm text-muted-foreground">This connector needs no credentials.</p>;

  const submit = () => {
    const payload = credentialsPayload(values, removed);
    setError(null);
    if (Object.keys(payload).length === 0) {
      setStatus("nothing");
      return;
    }
    setStatus("idle");
    save.mutate(payload, {
      onSuccess: () => {
        setStatus("saved");
        void queryClient.invalidateQueries({ queryKey: ["integrations"] });
      },
      onError: (e) => setError(e),
      onSettled: () => save.reset(),
    });
    setValues({});
    setRemoved([]);
  };

  return (
    <form
      className="space-y-4"
      autoComplete="off"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <p className="text-sm text-muted-foreground">Credentials are stored encrypted and never shown again. Leave a field empty to keep its current value.</p>
      <div className="grid gap-4 sm:grid-cols-2">
        {kind.credential_fields.map((field) => {
          const isSet = integration.credential_fields_set.includes(field.name);
          return <TextInput key={field.name} secret label={`${field.label} (${isSet ? "set" : "not set"})`} hint={field.description || undefined} value={values[field.name] ?? ""} onChange={(v) => setValues((x) => ({ ...x, [field.name]: v }))} />;
        })}
      </div>
      {integration.credential_fields_set.length > 0 && (
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">Remove stored values</legend>
          <div className="flex flex-wrap gap-x-5 gap-y-2">
            {integration.credential_fields_set.map((name) => (
              <CheckField key={name} label={`Remove ${kind.credential_fields.find((f) => f.name === name)?.label ?? name}`} checked={removed.includes(name)} onChange={(on) => setRemoved((r) => (on ? [...r, name] : r.filter((x) => x !== name)))} />
            ))}
          </div>
        </fieldset>
      )}
      <Button type="submit" disabled={save.isPending}>
        {save.isPending ? "Saving..." : "Save credentials"}
      </Button>
      <MutationError error={error} />
      <div aria-live="polite">
        {status === "saved" && <p className="text-sm text-muted-foreground">Credentials saved.</p>}
        {status === "nothing" && <p className="text-sm text-muted-foreground">Nothing to save.</p>}
      </div>
    </form>
  );
}

function IntegrationCard({ integration, kind, canEdit }: { integration: Integration; kind: IntegrationType; canEdit: boolean }) {
  const queryClient = useQueryClient();
  const [confirmDelete, setConfirmDelete] = useState(false);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["integrations"] });
    void queryClient.invalidateQueries({ queryKey: ["integration-runs", integration.id] });
  };
  const test = useMutation({ mutationFn: () => post<IntegrationTestResult>(`/integrations/${integration.id}/test`) });
  const sync = useMutation({ mutationFn: () => post<SyncRun>(`/integrations/${integration.id}/sync`), onSuccess: refresh });
  const paused = integration.status === "PAUSED";
  const pause = useMutation({ mutationFn: () => patch<Integration>(`/integrations/${integration.id}`, { status: paused ? "ACTIVE" : "PAUSED" }), onSuccess: refresh });
  const install = useMutation({ mutationFn: () => post<ShopifyInstall>(`/integrations/${integration.id}/shopify/install`) });
  const remove = useMutation({
    mutationFn: () => del<void>(`/integrations/${integration.id}`),
    onSuccess: () => {
      setConfirmDelete(false);
      refresh();
    },
  });
  const link = install.data ? installLink(install.data) : null;
  const last = integration.last_run;

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-center gap-2">
          <CardTitle>{integration.name}</CardTitle>
          <Badge variant={paused ? "medium" : "low"}>{paused ? "Paused" : "Active"}</Badge>
          {last ? <RunStatus status={last.status} /> : <Badge variant="outline">Never synced</Badge>}
        </div>
        <CardDescription>
          {kind.label}
          {integration.last_sync_at ? ` · last sync ${formatDateTime(integration.last_sync_at)}` : ""}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {canEdit && (
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" size="sm" onClick={() => test.mutate()} disabled={test.isPending}>
              <FlaskConical aria-hidden="true" />
              {test.isPending ? "Testing..." : "Test connection"}
            </Button>
            <Button variant="outline" size="sm" onClick={() => sync.mutate()} disabled={sync.isPending || paused}>
              <RefreshCw aria-hidden="true" />
              {sync.isPending ? "Starting..." : "Sync now"}
            </Button>
            <Button variant="outline" size="sm" onClick={() => pause.mutate()} disabled={pause.isPending}>
              {paused ? <CirclePlay aria-hidden="true" /> : <CirclePause aria-hidden="true" />}
              {paused ? "Resume" : "Pause"}
            </Button>
            {integration.type === "shopify" && (
              <Button variant="outline" size="sm" onClick={() => install.mutate()} disabled={install.isPending}>
                <ExternalLink aria-hidden="true" />
                {install.isPending ? "Preparing..." : "Connect Shopify"}
              </Button>
            )}
          </div>
        )}
        <div className="space-y-2" aria-live="polite">
          {test.data && (
            <Alert variant={test.data.ok ? "success" : "destructive"}>
              <AlertDescription className="mt-0">
                {test.data.ok ? "Connection works: " : "Connection failed: "}
                {test.data.message}
              </AlertDescription>
            </Alert>
          )}
          {sync.isSuccess && <p className="text-sm text-muted-foreground">Sync started. The result appears under Runs.</p>}
          {link && (
            <p className="text-sm">
              <a className="font-semibold text-primary underline" href={link.url} target="_blank" rel="noopener noreferrer">
                Open Shopify to approve the app (new tab)
              </a>{" "}
              <span className="text-muted-foreground">The link works once and stays valid for {link.minutes} minutes.</span>
            </p>
          )}
          {install.data && !link && (
            <Alert variant="destructive">
              <AlertDescription className="mt-0">The server returned an address that is not a secure https link, so it was not opened.</AlertDescription>
            </Alert>
          )}
        </div>
        <MutationError error={test.error ?? sync.error ?? pause.error ?? install.error ?? remove.error} />

        <Tabs defaultValue="runs">
          <TabsList aria-label={`${integration.name} sections`}>
            <TabsTrigger value="runs">Runs</TabsTrigger>
            <TabsTrigger value="settings">Settings and mappings</TabsTrigger>
            {canEdit && <TabsTrigger value="credentials">Credentials</TabsTrigger>}
            {canEdit && <TabsTrigger value="delete">Delete</TabsTrigger>}
          </TabsList>
          <TabsContent value="runs">
            <RunsTab integrationId={integration.id} />
          </TabsContent>
          <TabsContent value="settings">
            <SettingsTab integration={integration} kind={kind} canEdit={canEdit} />
          </TabsContent>
          {canEdit && (
            <TabsContent value="credentials">
              <CredentialsTab integration={integration} kind={kind} />
            </TabsContent>
          )}
          {canEdit && (
            <TabsContent value="delete" className="space-y-3">
              <p className="text-sm text-muted-foreground">Deletes the integration and its run history. Records that were already synced stay.</p>
              <Button variant="destructive" onClick={() => setConfirmDelete(true)}>
                <Trash2 aria-hidden="true" />
                Delete integration
              </Button>
            </TabsContent>
          )}
        </Tabs>
        <ConfirmDialog
          open={confirmDelete}
          onOpenChange={setConfirmDelete}
          title={`Delete ${integration.name}?`}
          description="The integration, its stored credentials and its run history are removed. Records that were already synced stay, but they are no longer linked to the ERP."
          confirmLabel="Delete integration"
          pending={remove.isPending}
          onConfirm={() => remove.mutate()}
        />
      </CardContent>
    </Card>
  );
}

function CreateIntegration({ types }: { types: IntegrationType[] }) {
  const queryClient = useQueryClient();
  const available = types.filter((t) => t.available);
  const unavailable = types.filter((t) => !t.available);
  const [typeName, setTypeName] = useState(available[0]?.type ?? "");
  const [name, setName] = useState("");
  const [options, setOptions] = useState<Record<string, string>>({});
  const [attempted, setAttempted] = useState(false);
  const kind = available.find((t) => t.type === typeName);
  const problem = createProblem(name, kind, options);
  const create = useMutation({
    mutationFn: () =>
      post<Integration>("/integrations", {
        type: typeName,
        name: name.trim(),
        settings: { options: Object.fromEntries(Object.entries(options).filter(([, v]) => v.trim() !== "")) },
      }),
    onSuccess: () => {
      setName("");
      setOptions({});
      setAttempted(false);
      void queryClient.invalidateQueries({ queryKey: ["integrations"] });
    },
  });

  if (available.length === 0) return <p className="text-sm text-muted-foreground">No connector is available on this server.</p>;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Add an integration</CardTitle>
        <CardDescription>Create it first, then enter credentials and test the connection from its card.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <form
          className="grid gap-4 sm:grid-cols-2"
          onSubmit={(e) => {
            e.preventDefault();
            setAttempted(true);
            if (!problem) create.mutate();
          }}
        >
          <SelectField label="Connector" value={typeName} onChange={(v) => { setTypeName(v); setOptions({}); }} options={available.map((t): [string, string] => [t.type, t.label])} hint={kind?.description || undefined} />
          <TextInput label="Name" value={name} onChange={setName} maxLength={100} />
          {kind?.option_fields.map((field) => (
            <TextInput key={field.name} label={`${field.label}${field.required ? " (required)" : ""}`} hint={field.description || undefined} value={options[field.name] ?? ""} onChange={(v) => setOptions((o) => ({ ...o, [field.name]: v }))} />
          ))}
          <div className="sm:col-span-2">
            <Button type="submit" disabled={create.isPending}>
              {create.isPending ? "Creating..." : "Create integration"}
            </Button>
            {attempted && problem && (
              <p role="alert" className="mt-2 text-sm text-destructive">
                {problem}
              </p>
            )}
          </div>
        </form>
        <MutationError error={create.error} />
        <div aria-live="polite">{create.isSuccess && <p className="text-sm text-muted-foreground">Created.</p>}</div>
        {unavailable.length > 0 && (
          <ul className="list-disc pl-5 text-sm text-muted-foreground">
            {unavailable.map((t) => (
              <li key={t.type}>
                {t.label} is not available on this server{t.unavailable_reason ? `: ${t.unavailable_reason}` : "."}
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

export function IntegrationsPage() {
  const { canAdmin } = usePermissions();
  const types = useQuery({ queryKey: ["integration-types"], queryFn: () => get<IntegrationType[]>("/integration-types") });
  const list = useQuery({ queryKey: ["integrations"], queryFn: () => get<Integration[]>("/integrations") });
  return (
    <>
      <PageHeader title="Integrations" description="Sync suppliers, products, locations, stock, demand and purchase orders from your ERP." />
      <QueryBoundary query={types}>
        {(kinds) => (
          <QueryBoundary query={list}>
            {(rows) => {
              const byType = new Map(kinds.map((k) => [k.type, k]));
              return (
                <div className="space-y-6">
                  {!canAdmin && <p className="text-sm text-muted-foreground">You can see integrations and their sync history. Only an owner or admin can connect, change or sync them.</p>}
                  {rows.length === 0 && (
                    <EmptyState
                      title="No integrations yet"
                      description={canAdmin ? "Add your first integration below, then enter its credentials and test the connection." : "Ask an owner or admin to connect your ERP."}
                      icon={<Plug className="size-8" />}
                    />
                  )}
                  {rows.map((integration) => {
                    const kind = byType.get(integration.type);
                    return kind ? <IntegrationCard key={integration.id} integration={integration} kind={kind} canEdit={canAdmin} /> : null;
                  })}
                  {canAdmin && <CreateIntegration types={kinds} />}
                </div>
              );
            }}
          </QueryBoundary>
        )}
      </QueryBoundary>
    </>
  );
}
