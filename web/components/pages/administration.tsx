"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleCheck } from "lucide-react";
import { useId, useState } from "react";
import { DataTable, type Column } from "@/components/data-table";
import { CheckField, NumberField, SelectField } from "@/components/form-fields";
import { PageHeader } from "@/components/page-header";
import { ActionError, EmptyState, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useFilters } from "@/hooks/use-filters";
import { useLocations } from "@/hooks/use-locations";
import { del, get, patch, post, put } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import { useUser, usePermissions, type User } from "@/lib/auth/user";
import { inRange } from "@/lib/filters";
import { formatDateTime } from "@/lib/utils";

type Settings = components["schemas"]["SettingsOut"];
type FxRate = components["schemas"]["FxRateOut"];
type AuditLog = components["schemas"]["AuditLogOut"];

const RULES: Array<[string, string]> = [
  ["PREFERRED", "Preferred supplier (falls back to best score)"],
  ["CHEAPEST", "Cheapest landed cost"],
  ["FASTEST", "Fastest delivery (shortest lead time)"],
  ["BEST_SCORE", "Best score: 50% reliability, 30% speed, 20% landed cost"],
];

const AI_PROVIDERS: Record<string, string> = {
  default: "Server default",
  none: "Off (rule-based answers only)",
  ollama: "Ollama (local model)",
  anthropic: "Anthropic Claude",
  openai: "OpenAI",
};

function SettingsForm({ settings, canEdit }: { settings: Settings; canEdit: boolean }) {
  const queryClient = useQueryClient();
  const locations = useLocations();
  const [form, setForm] = useState(() => ({ ...settings }));
  const set = <K extends keyof Settings>(key: K, value: Settings[K]) => setForm((f) => ({ ...f, [key]: value }));
  const currencyId = useId();

  const save = useMutation({
    mutationFn: () =>
      put<Settings>("/settings", {
        supplier_high_reliability: form.supplier_high_reliability,
        supplier_medium_reliability: form.supplier_medium_reliability,
        supplier_high_lead_time: form.supplier_high_lead_time,
        supplier_medium_lead_time: form.supplier_medium_lead_time,
        coverage_high_days: form.coverage_high_days,
        coverage_medium_days: form.coverage_medium_days,
        stockout_buffer_days: form.stockout_buffer_days,
        service_level: form.service_level,
        review_period_days: form.review_period_days,
        supplier_selection_rule: form.supplier_selection_rule,
        concentration_high_share: form.concentration_high_share,
        concentration_medium_share: form.concentration_medium_share,
        ai_provider: form.ai_provider ?? "default",
        ai_narration_enabled: form.ai_narration_enabled,
        ai_tool_calling_enabled: form.ai_tool_calling_enabled,
        ...(form.default_location_id ? { default_location_id: form.default_location_id } : {}),
        ...(form.base_currency.trim().toUpperCase() !== settings.base_currency ? { base_currency: form.base_currency.trim().toUpperCase() } : {}),
      }),
    onSuccess: () => void queryClient.invalidateQueries(),
  });

  const aiOptions: Array<[string, string]> = ["default", ...(settings.ai_available_providers ?? ["none"])].map((p) => [p, AI_PROVIDERS[p] ?? p]);
  const invalid = Object.values(form).some((v) => typeof v === "number" && Number.isNaN(v));

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
      className="space-y-6"
    >
      {!canEdit && (
        <Alert variant="info">
          <AlertDescription className="mt-0">Read-only. Owners and admins can change these settings.</AlertDescription>
        </Alert>
      )}
      <fieldset disabled={!canEdit} className="space-y-6">
        <Card>
          <CardHeader>
            <CardTitle>Supplier risk</CardTitle>
          </CardHeader>
          <CardContent className="grid gap-4 md:grid-cols-2">
            <NumberField label="High if reliability below" value={form.supplier_high_reliability} onChange={(v) => set("supplier_high_reliability", v)} min={0} max={1} step={0.01} hint="A fraction between 0 and 1" />
            <NumberField label="Medium if reliability below" value={form.supplier_medium_reliability} onChange={(v) => set("supplier_medium_reliability", v)} min={0} max={1} step={0.01} />
            <NumberField label="High if lead time at least (days)" value={form.supplier_high_lead_time} onChange={(v) => set("supplier_high_lead_time", v)} min={0} max={365} />
            <NumberField label="Medium if lead time at least (days)" value={form.supplier_medium_lead_time} onChange={(v) => set("supplier_medium_lead_time", v)} min={0} max={365} />
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Inventory coverage</CardTitle>
          </CardHeader>
          <CardContent className="grid gap-4 md:grid-cols-3">
            <NumberField label="High if coverage below (days)" value={form.coverage_high_days} onChange={(v) => set("coverage_high_days", v)} min={0} max={365} />
            <NumberField label="Medium if coverage below (days)" value={form.coverage_medium_days} onChange={(v) => set("coverage_medium_days", v)} min={0} max={365} />
            <NumberField label="Stockout buffer over lead time (days)" value={form.stockout_buffer_days} onChange={(v) => set("stockout_buffer_days", v)} min={0} max={60} />
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Replenishment policy</CardTitle>
          </CardHeader>
          <CardContent className="grid gap-4 md:grid-cols-2">
            <NumberField label="Target service level" value={form.service_level} onChange={(v) => set("service_level", v)} min={0.5} max={0.999} step={0.005} hint="Between 0.5 and 0.999" />
            <NumberField label="Review period (days between orders)" value={form.review_period_days} onChange={(v) => set("review_period_days", v)} min={1} max={90} />
            <SelectField label="Default location" value={String(form.default_location_id ?? "")} onChange={(v) => set("default_location_id", v ? Number(v) : null)} hint="Stock, orders and demand without a location go here" options={[["", "(unchanged)"], ...((locations.data ?? []).filter((l) => l.is_active).map((l) => [String(l.id), `${l.code} - ${l.name}`]) as Array<[string, string]>)]} />
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Currency and sourcing</CardTitle>
            <CardDescription>Stock values and reports are shown in the base currency. Prices keep the currency they were entered in and are converted with the exchange rates below.</CardDescription>
          </CardHeader>
          <CardContent className="grid gap-4 md:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor={currencyId}>Base currency</Label>
              <Input
                id={currencyId}
                value={form.base_currency}
                onChange={(e) => set("base_currency", e.target.value.toUpperCase())}
                maxLength={3}
                pattern="[A-Za-z]{3}"
                title="A 3-letter ISO currency code, for example PKR"
                className="w-28 uppercase"
                aria-describedby={`${currencyId}-hint`}
              />
              <p id={`${currencyId}-hint`} className="text-xs text-muted-foreground">
                3-letter code, for example PKR, USD, AED. New prices without a currency use it.
              </p>
            </div>
            <SelectField label="When a product has several suppliers, replenishment orders from" value={form.supplier_selection_rule ?? "PREFERRED"} onChange={(v) => set("supplier_selection_rule", v)} options={RULES} />
            <div className="grid gap-4">
              <NumberField label="Concentration high from share" value={form.concentration_high_share ?? 0.5} onChange={(v) => set("concentration_high_share", v)} min={0.05} max={1} step={0.05} hint="One supplier's share of spend or SKUs" />
              <NumberField label="Concentration medium from share" value={form.concentration_medium_share ?? 0.3} onChange={(v) => set("concentration_medium_share", v)} min={0.05} max={1} step={0.05} />
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>AI analyst</CardTitle>
            <CardDescription>
              The analyst always computes answers from your data first. An LLM may then rewrite them as prose. It receives only your company&apos;s computed facts, without people&apos;s names, emails or IP addresses, and any answer with a number that is not in those facts is replaced by the rule-based answer. Server default: {settings.ai_server_provider ?? "none"}.
            </CardDescription>
          </CardHeader>
          <CardContent className="grid gap-4">
            <SelectField label="LLM provider" value={form.ai_provider ?? "default"} onChange={(v) => set("ai_provider", v as Settings["ai_provider"])} options={aiOptions} />
            <CheckField label="Use an LLM to narrate answers" checked={form.ai_narration_enabled ?? true} onChange={(v) => set("ai_narration_enabled", v)} />
            <CheckField label="Let the LLM call tools for multi-step questions" checked={form.ai_tool_calling_enabled ?? true} onChange={(v) => set("ai_tool_calling_enabled", v)} />
          </CardContent>
        </Card>
      </fieldset>

      <ActionError error={save.error} />
      {save.isSuccess && (
        <Alert variant="success" aria-live="polite">
          <CircleCheck aria-hidden="true" />
          <AlertDescription className="mt-0">Settings saved. All risk reports now use the new values.</AlertDescription>
        </Alert>
      )}
      {canEdit && (
        <Button type="submit" disabled={save.isPending || invalid}>
          {save.isPending ? "Saving..." : "Save settings"}
        </Button>
      )}
      {invalid && <p className="text-sm text-destructive">Fill in every number field.</p>}
    </form>
  );
}

/** "0.7387600000" -> "0.73876": the API sends rates with fixed decimals. */
export function trimRate(rate: string | number): string {
  const text = String(rate);
  return text.includes(".") ? text.replace(/0+$/, "").replace(/\.$/, "") : text;
}

/** The company's exchange rates into the base currency (1 unit of the currency = rate base units, from a date). */
function FxRatesCard({ base, canEdit }: { base: string; canEdit: boolean }) {
  const queryClient = useQueryClient();
  const ids = { from: useId(), rate: useId(), date: useId() };
  const [from, setFrom] = useState("");
  const [rate, setRate] = useState("");
  const [effective, setEffective] = useState(() => new Date().toISOString().slice(0, 10));
  const rates = useQuery({ queryKey: ["fx-rates"], queryFn: () => get<FxRate[]>("/fx-rates", { scope: "company", limit: 500 }) });
  const refresh = () => void queryClient.invalidateQueries();

  const add = useMutation({
    mutationFn: () =>
      post("/fx-rates/bulk", { items: [{ from_currency: from.trim().toUpperCase(), to_currency: base, rate: rate.trim(), effective_date: effective }] }),
    onSuccess: () => {
      setRate("");
      refresh();
    },
  });
  const remove = useMutation({ mutationFn: (id: number) => del(`/fx-rates/${id}`), onSuccess: refresh });

  const columns: Column<FxRate>[] = [
    { key: "pair", header: "Currency", cell: (r) => `1 ${r.from_currency} = ${trimRate(r.rate)} ${r.to_currency}`, sort: (r) => r.from_currency },
    { key: "from", header: "From date", cell: (r) => r.effective_date, sort: (r) => r.effective_date },
    ...(canEdit
      ? [
          {
            key: "del",
            header: "Actions",
            cell: (r: FxRate) => (
              <Button size="sm" variant="outline" onClick={() => remove.mutate(r.id)} disabled={remove.isPending} aria-label={`Delete the ${r.from_currency} rate from ${r.effective_date}`}>
                Delete
              </Button>
            ),
          },
        ]
      : []),
  ];

  return (
    <Card>
      <CardHeader>
        <CardTitle>Exchange rates</CardTitle>
        <CardDescription>
          Your rates into {base}. A rate applies from its date until the next one, so add a new row when the rate changes instead of editing the old one.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <QueryBoundary query={rates}>
          {(rows) => (rows.length === 0 ? <EmptyState title="No exchange rates yet" description={`Add one for each currency you buy or sell in besides ${base}.`} /> : <DataTable caption="Exchange rates" columns={columns} rows={rows} rowKey={(r) => r.id} />)}
        </QueryBoundary>
        {canEdit && (
          <form
            className="grid gap-3 md:grid-cols-4 md:items-end"
            onSubmit={(e) => {
              e.preventDefault();
              add.mutate();
            }}
          >
            <div className="space-y-1.5">
              <Label htmlFor={ids.from}>Currency</Label>
              <Input id={ids.from} required maxLength={3} pattern="[A-Za-z]{3}" value={from} onChange={(e) => setFrom(e.target.value.toUpperCase())} placeholder="e.g. USD" className="uppercase" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor={ids.rate}>{`1 ${from || "..."} = ? ${base}`}</Label>
              <Input id={ids.rate} required inputMode="decimal" value={rate} onChange={(e) => setRate(e.target.value)} placeholder="e.g. 280.50" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor={ids.date}>From date</Label>
              <Input id={ids.date} type="date" required value={effective} onChange={(e) => setEffective(e.target.value)} />
            </div>
            <Button type="submit" disabled={add.isPending || !rate.trim() || from.trim().toUpperCase() === base}>
              {add.isPending ? "Adding..." : "Add rate"}
            </Button>
          </form>
        )}
        <ActionError error={add.error ?? remove.error} />
      </CardContent>
    </Card>
  );
}

const ROLES = ["VIEWER", "BUYER", "ADMIN", "OWNER"] as const;

function UsersTab() {
  const queryClient = useQueryClient();
  const me = useUser();
  const { canOwn } = usePermissions();
  const emailId = useId();
  const passId = useId();
  const roleId = useId();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<string>("VIEWER");

  const users = useQuery({ queryKey: ["users"], queryFn: () => get<User[]>("/users") });

  const add = useMutation({
    mutationFn: () => post("/users", { email: email.trim(), password, role }),
    onSuccess: () => {
      setEmail("");
      setPassword("");
      void queryClient.invalidateQueries({ queryKey: ["users"] });
    },
  });
  const update = useMutation({
    mutationFn: ({ id, body }: { id: number; body: { role?: string; is_active?: boolean } }) => patch(`/users/${id}`, body),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["users"] }),
  });
  // 3.12: the owner helps a member who forgot their password: an emailed link, or (no email set up) a temporary password.
  const [resetFor, setResetFor] = useState<{ email: string; temporary?: string; emailed?: boolean } | null>(null);
  const sendLink = useMutation({
    mutationFn: (u: User) => post(`/users/${u.id}/send-password-reset`),
    onSuccess: (_data, u) => setResetFor({ email: u.email, emailed: true }),
  });
  const temporary = useMutation({
    mutationFn: (u: User) => post<{ temporary_password: string }>(`/users/${u.id}/temporary-password`),
    onSuccess: (data, u) => setResetFor({ email: u.email, temporary: data.temporary_password }),
  });

  const columns: Column<User>[] = [
    { key: "email", header: "Email", cell: (u) => u.email, sort: (u) => u.email },
    {
      key: "role",
      header: "Role",
      cell: (u) =>
        canOwn && u.id !== me.id ? (
          <Select aria-label={`Role of ${u.email}`} className="h-9 w-32" value={u.role} onChange={(e) => update.mutate({ id: u.id, body: { role: e.target.value } })} disabled={update.isPending}>
            {ROLES.map((r) => (
              <option key={r} value={r}>
                {r.charAt(0) + r.slice(1).toLowerCase()}
              </option>
            ))}
          </Select>
        ) : (
          <Badge variant="outline">{u.role.charAt(0) + u.role.slice(1).toLowerCase()}</Badge>
        ),
      sort: (u) => u.role,
    },
    {
      key: "active",
      header: "Status",
      cell: (u) =>
        canOwn && u.id !== me.id ? (
          <Button size="sm" variant="outline" onClick={() => update.mutate({ id: u.id, body: { is_active: !u.is_active } })} disabled={update.isPending} aria-label={`${u.is_active ? "Deactivate" : "Activate"} ${u.email}`}>
            {u.is_active ? "Active - deactivate" : "Inactive - activate"}
          </Button>
        ) : (
          <Badge variant={u.is_active ? "low" : "unknown"}>{u.is_active ? "Active" : "Inactive"}</Badge>
        ),
    },
    { key: "mfa", header: "MFA", cell: (u) => (u.mfa_enabled ? "On" : "Off") },
    ...(canOwn
      ? [
          {
            key: "password",
            header: "Password",
            cell: (u: User) =>
              u.id !== me.id && u.is_active ? (
                <div className="flex flex-wrap gap-1.5">
                  <Button size="sm" variant="outline" onClick={() => sendLink.mutate(u)} disabled={sendLink.isPending} aria-label={`Email a password reset link to ${u.email}`}>
                    Email reset link
                  </Button>
                  <Button size="sm" variant="outline" onClick={() => temporary.mutate(u)} disabled={temporary.isPending} aria-label={`Set a temporary password for ${u.email}`}>
                    Temporary password
                  </Button>
                </div>
              ) : (
                "—"
              ),
          },
        ]
      : []),
    { key: "last", header: "Last sign-in", cell: (u) => formatDateTime(u.last_login_at), sort: (u) => u.last_login_at },
    { key: "created", header: "Created", cell: (u) => formatDateTime(u.created_at), sort: (u) => u.created_at },
  ];

  return (
    <div className="space-y-6">
      <QueryBoundary query={users}>{(rows) => (rows.length === 0 ? <EmptyState title="No users" /> : <DataTable caption="Users" columns={columns} rows={rows} rowKey={(u) => u.id} />)}</QueryBoundary>
      <ActionError error={update.error ?? sendLink.error ?? temporary.error} />
      {resetFor && (
        <Alert variant="success" aria-live="polite">
          <AlertDescription className="mt-0 space-y-1">
            {resetFor.emailed ? (
              <span>
                A link to set a new password was emailed to <b>{resetFor.email}</b>. It works once, for 60 minutes.
              </span>
            ) : (
              <>
                <span className="block">
                  Temporary password for <b>{resetFor.email}</b> (shown once; they were signed out everywhere):
                </span>
                <code className="block w-fit rounded-md border bg-card px-2 py-1 font-mono text-sm">{resetFor.temporary}</code>
                <span className="block text-xs">Give it to them in person or by phone, and ask them to change it under My account.</span>
              </>
            )}
          </AlertDescription>
        </Alert>
      )}

      {canOwn ? (
        <Card>
          <CardHeader>
            <CardTitle>Add user</CardTitle>
            <CardDescription>The user signs in with this temporary password: at least 10 characters with a letter and a number. Ask them to change it after signing in.</CardDescription>
          </CardHeader>
          <CardContent>
            <form
              className="grid gap-4 md:grid-cols-4 md:items-end"
              onSubmit={(e) => {
                e.preventDefault();
                add.mutate();
              }}
            >
              <div className="space-y-1.5">
                <Label htmlFor={emailId}>Email</Label>
                <Input id={emailId} type="email" required value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="off" />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor={passId}>Temporary password</Label>
                <Input id={passId} type="password" required minLength={10} maxLength={128} value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor={roleId}>Role</Label>
                <Select id={roleId} value={role} onChange={(e) => setRole(e.target.value)}>
                  {ROLES.map((r) => (
                    <option key={r} value={r}>
                      {r.charAt(0) + r.slice(1).toLowerCase()}
                    </option>
                  ))}
                </Select>
              </div>
              <Button type="submit" disabled={add.isPending}>
                {add.isPending ? "Adding..." : "Add user"}
              </Button>
            </form>
            <div className="mt-3 space-y-2" aria-live="polite">
              <ActionError error={add.error} />
              {add.isSuccess && (
                <Alert variant="success">
                  <AlertDescription className="mt-0">User added.</AlertDescription>
                </Alert>
              )}
            </div>
          </CardContent>
        </Card>
      ) : (
        <p className="text-sm text-muted-foreground">Only the company owner can add users or change roles.</p>
      )}
    </div>
  );
}

function AuditTab() {
  const { filters } = useFilters();
  const query = useQuery({ queryKey: ["audit-logs"], queryFn: () => get<AuditLog[]>("/audit-logs", { limit: 500 }) });
  const columns: Column<AuditLog>[] = [
    { key: "t", header: "Time", cell: (l) => formatDateTime(l.created_at), sort: (l) => l.created_at },
    { key: "u", header: "User", align: "right", cell: (l) => l.user_id ?? "\u2014", sort: (l) => l.user_id },
    { key: "a", header: "Action", cell: (l) => l.action, sort: (l) => l.action },
    { key: "m", header: "Method", cell: (l) => l.method },
    { key: "p", header: "Path", cell: (l) => <code className="text-xs">{l.path}</code>, className: "min-w-48" },
    { key: "s", header: "Status", align: "right", cell: (l) => l.status_code ?? "\u2014", sort: (l) => l.status_code },
    { key: "ip", header: "IP address", cell: (l) => l.ip_address ?? "\u2014" },
  ];
  return (
    <Card>
      <CardHeader>
        <CardTitle>Audit log</CardTitle>
        <CardDescription>The latest 500 events; the date range filter narrows the list.</CardDescription>
      </CardHeader>
      <CardContent>
        <QueryBoundary query={query}>
          {(rows) => {
            const view = rows.filter((l) => inRange(l.created_at, filters));
            return view.length === 0 ? <EmptyState title="No events in this date range" /> : <DataTable caption="Audit log" columns={columns} rows={view} rowKey={(l) => l.id} />;
          }}
        </QueryBoundary>
      </CardContent>
    </Card>
  );
}

export function AdministrationPage() {
  const { canAdmin } = usePermissions();
  const settings = useQuery({ queryKey: ["settings"], queryFn: () => get<Settings>("/settings") });

  return (
    <>
      <PageHeader title="Administration" description="Risk, replenishment and currency settings, users and the audit log. Your own password and two-step sign-in are under My account." />
      <Tabs defaultValue="settings">
        <TabsList aria-label="Administration sections">
          <TabsTrigger value="settings">Settings</TabsTrigger>
          {canAdmin && <TabsTrigger value="users">Users</TabsTrigger>}
          {canAdmin && <TabsTrigger value="audit">Audit log</TabsTrigger>}
        </TabsList>
        <TabsContent value="settings">
          <QueryBoundary query={settings}>
            {(s) => (
              <div className="space-y-6">
                <SettingsForm key={JSON.stringify(s)} settings={s} canEdit={canAdmin} />
                <FxRatesCard base={s.base_currency} canEdit={canAdmin} />
              </div>
            )}
          </QueryBoundary>
        </TabsContent>
        {canAdmin && (
          <TabsContent value="users">
            <UsersTab />
          </TabsContent>
        )}
        {canAdmin && (
          <TabsContent value="audit">
            <AuditTab />
          </TabsContent>
        )}
      </Tabs>
    </>
  );
}