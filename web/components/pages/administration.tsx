"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleCheck } from "lucide-react";
import { useRouter } from "next/navigation";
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
import { authRequest, get, patch, post, put } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import { useUser, usePermissions, type User } from "@/lib/auth/user";
import { inRange } from "@/lib/filters";
import { formatDateTime } from "@/lib/utils";

type Settings = components["schemas"]["SettingsOut"];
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
            <CardTitle>Sourcing</CardTitle>
            <CardDescription>Base currency: {settings.base_currency} (change it, and manage exchange rates, in the API or the internal dashboard).</CardDescription>
          </CardHeader>
          <CardContent className="grid gap-4 md:grid-cols-2">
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
    { key: "last", header: "Last sign-in", cell: (u) => formatDateTime(u.last_login_at), sort: (u) => u.last_login_at },
    { key: "created", header: "Created", cell: (u) => formatDateTime(u.created_at), sort: (u) => u.created_at },
  ];

  return (
    <div className="space-y-6">
      <QueryBoundary query={users}>{(rows) => (rows.length === 0 ? <EmptyState title="No users" /> : <DataTable caption="Users" columns={columns} rows={rows} rowKey={(u) => u.id} />)}</QueryBoundary>
      <ActionError error={update.error} />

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

function PasswordTab() {
  const router = useRouter();
  const currentId = useId();
  const newId = useId();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const change = useMutation({
    mutationFn: () => post("/auth/change-password", { current_password: current, new_password: next }),
    onSuccess: async () => {
      // The API signs out every session (including this one) when the password changes.
      try {
        await authRequest("/logout");
      } finally {
        router.replace("/login?changed=1");
      }
    },
  });
  return (
    <Card className="max-w-lg">
      <CardHeader>
        <CardTitle>Change password</CardTitle>
        <CardDescription>At least 10 characters with a letter and a number. You will be signed out of every device afterwards.</CardDescription>
      </CardHeader>
      <CardContent>
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            change.mutate();
          }}
        >
          <div className="space-y-1.5">
            <Label htmlFor={currentId}>Current password</Label>
            <Input id={currentId} type="password" required autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={newId}>New password</Label>
            <Input id={newId} type="password" required minLength={10} maxLength={128} autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
          </div>
          <ActionError error={change.error} />
          <Button type="submit" disabled={change.isPending || !current || next.length < 10}>
            {change.isPending ? "Changing..." : "Change password"}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}

export function AdministrationPage() {
  const { canAdmin } = usePermissions();
  const settings = useQuery({ queryKey: ["settings"], queryFn: () => get<Settings>("/settings") });

  return (
    <>
      <PageHeader title="Administration" description="Risk and replenishment settings, users, the audit log and your password." />
      <Tabs defaultValue="settings">
        <TabsList aria-label="Administration sections">
          <TabsTrigger value="settings">Settings</TabsTrigger>
          {canAdmin && <TabsTrigger value="users">Users</TabsTrigger>}
          {canAdmin && <TabsTrigger value="audit">Audit log</TabsTrigger>}
          <TabsTrigger value="password">Password</TabsTrigger>
        </TabsList>
        <TabsContent value="settings">
          <QueryBoundary query={settings}>{(s) => <SettingsForm key={JSON.stringify(s)} settings={s} canEdit={canAdmin} />}</QueryBoundary>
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
        <TabsContent value="password">
          <PasswordTab />
        </TabsContent>
      </Tabs>
    </>
  );
}