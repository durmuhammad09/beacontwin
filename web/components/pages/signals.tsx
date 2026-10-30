"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleCheck, RefreshCw } from "lucide-react";
import { useId, useState } from "react";
import { DataTable, type Column } from "@/components/data-table";
import { NumberField, SelectField } from "@/components/form-fields";
import { PageHeader } from "@/components/page-header";
import { RiskBadge } from "@/components/risk-badge";
import { SeverityBadge, severityRank } from "@/components/severity-badge";
import { ActionError, EmptyState, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/input";
import { get, post, put } from "@/lib/api/client";
import type { ExternalEvent, Severity, SignalRefreshResult, SignalSettings, SupplierRiskRow } from "@/lib/api/types";
import { usePermissions } from "@/lib/auth/user";
import { num, titleCase } from "@/lib/utils";
import { safeExternalUrl } from "./billing";

export const EVENT_TYPES = ["WEATHER", "DISASTER", "NEWS", "PORT_CONGESTION", "GEOPOLITICAL"] as const;
export const SEVERITIES: Severity[] = ["INFO", "WARNING", "CRITICAL"];

/** "Acme (120 km), Depot 2" */
export function touchesText(event: Pick<ExternalEvent, "matches">): string {
  return event.matches
    .map((m) => `${m.node_name ?? "Unknown node"}${m.distance_km !== null && m.distance_km !== undefined ? ` (${Math.round(m.distance_km)} km)` : ""}`)
    .join(", ");
}

/** Most severe first, then the newest start. */
export function sortEvents(events: ExternalEvent[]): ExternalEvent[] {
  return [...events].sort((a, b) => severityRank(a.severity) - severityRank(b.severity) || (b.starts_at ?? "").localeCompare(a.starts_at ?? ""));
}

export function eventDate(value: string | null | undefined): string {
  return value ? value.slice(0, 10) : "—";
}

/** One https RSS / Atom URL per line; blank lines dropped, duplicates removed. */
export function parseFeeds(text: string): string[] {
  return [...new Set(text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean))];
}

export interface SettingsForm {
  weight: number;
  weatherRadius: number;
  disasterRadius: number;
  minSeverity: Severity;
  feeds: string;
  enabled: boolean;
}

export function settingsFormFrom(s: SignalSettings): SettingsForm {
  return {
    weight: s.external_risk_weight,
    weatherRadius: s.weather_radius_km,
    disasterRadius: s.disaster_radius_km,
    minSeverity: s.alert_min_severity,
    feeds: s.news_feeds.join("\n"),
    enabled: s.enabled,
  };
}

export function settingsBody(form: SettingsForm) {
  return {
    external_risk_weight: form.weight,
    weather_radius_km: form.weatherRadius,
    disaster_radius_km: form.disasterRadius,
    alert_min_severity: form.minSeverity,
    enabled: form.enabled,
    news_feeds: parseFeeds(form.feeds),
  };
}

/** Why a supplier's score changed, most at-risk first. */
export function scoreExplanations(rows: SupplierRiskRow[]): SupplierRiskRow[] {
  return rows.filter((r) => r.explanation).sort((a, b) => (num(b.risk_score) ?? 0) - (num(a.risk_score) ?? 0));
}

const columns: Column<ExternalEvent>[] = [
  { key: "sev", header: "Severity", cell: (e) => <SeverityBadge severity={e.severity} />, sort: (e) => severityRank(e.severity) },
  { key: "title", header: "Event", cell: (e) => e.title, sort: (e) => e.title, className: "min-w-64" },
  { key: "type", header: "Type", cell: (e) => titleCase(e.type.toLowerCase()), sort: (e) => e.type },
  { key: "src", header: "Source", cell: (e) => e.provider.toUpperCase(), sort: (e) => e.provider },
  { key: "since", header: "Since", cell: (e) => eventDate(e.starts_at), sort: (e) => e.starts_at },
  { key: "until", header: "Until", cell: (e) => eventDate(e.ends_at), sort: (e) => e.ends_at },
  { key: "touch", header: "Touches", cell: (e) => touchesText(e) || "—", className: "min-w-48" },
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

function Explanations() {
  const query = useQuery({ queryKey: ["supplier-risk"], queryFn: () => get<SupplierRiskRow[]>("/supplier-risk") });
  if (!query.data) return null;
  const changed = scoreExplanations(query.data);
  if (changed.length === 0) return null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Why supplier scores changed</CardTitle>
        <CardDescription>Suppliers whose risk score includes an outside event.</CardDescription>
      </CardHeader>
      <CardContent>
        <ul className="space-y-3 text-sm">
          {changed.map((r) => (
            <li key={r.supplier_id ?? r.supplier_name} className="flex flex-wrap items-start gap-2">
              <strong>{r.supplier_name}</strong>
              <RiskBadge risk={r.risk} />
              <span className="basis-full text-muted-foreground sm:basis-auto">{r.explanation}</span>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}

function SettingsCard({ settings }: { settings: SignalSettings }) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState<SettingsForm>(() => settingsFormFrom(settings));
  const weightId = useId();
  const feedsId = useId();
  const set = <K extends keyof SettingsForm>(key: K, value: SettingsForm[K]) => setForm((f) => ({ ...f, [key]: value }));
  const save = useMutation({
    mutationFn: () => put<SignalSettings>("/signals/settings", settingsBody(form)),
    onSuccess: (saved) => {
      queryClient.setQueryData(["signals-settings"], saved);
      setForm(settingsFormFrom(saved));
    },
  });
  const valid = [form.weight, form.weatherRadius, form.disasterRadius].every((v) => Number.isFinite(v) && v >= 0) && form.weight <= 1 && form.weatherRadius <= 2000 && form.disasterRadius <= 2000 && parseFeeds(form.feeds).length <= settings.max_news_feeds;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Settings</CardTitle>
        <CardDescription>For administrators.</CardDescription>
      </CardHeader>
      <CardContent>
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (valid) save.mutate();
          }}
        >
          <div className="space-y-1.5">
            <Label htmlFor={weightId}>External risk weight: {form.weight.toFixed(2)}</Label>
            <input id={weightId} type="range" min={0} max={1} step={0.05} value={form.weight} onChange={(e) => set("weight", Number(e.target.value))} className="w-full accent-[var(--primary)]" aria-describedby={`${weightId}-hint`} />
            <p id={`${weightId}-hint`} className="text-xs text-muted-foreground">
              How much matched events raise a supplier&apos;s risk score. 0 switches the external component off.
            </p>
          </div>
          <div className="grid gap-4 sm:grid-cols-3">
            <NumberField label="Weather radius (km)" value={form.weatherRadius} min={0} max={2000} step={10} onChange={(v) => set("weatherRadius", v)} />
            <NumberField label="Disaster radius (km)" value={form.disasterRadius} min={0} max={2000} step={10} onChange={(v) => set("disasterRadius", v)} />
            <SelectField label="Alert from severity" value={form.minSeverity} onChange={(v) => set("minSeverity", v as Severity)} options={SEVERITIES.map((s): [string, string] => [s, titleCase(s.toLowerCase())])} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={feedsId}>News feeds (one https RSS / Atom URL per line, up to {settings.max_news_feeds})</Label>
            <Textarea id={feedsId} value={form.feeds} onChange={(e) => set("feeds", e.target.value)} spellCheck={false} aria-describedby={`${feedsId}-hint`} />
            <p id={`${feedsId}-hint`} className="text-xs text-muted-foreground">
              Supplier names of at least {settings.min_name_length} characters are matched as whole words.
            </p>
          </div>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" className="size-4 accent-[var(--primary)]" checked={form.enabled} onChange={(e) => set("enabled", e.target.checked)} />
            Signals enabled for this company
          </label>
          <ActionError error={save.error} />
          <div className="flex items-center gap-3">
            <Button type="submit" disabled={!valid || save.isPending}>
              {save.isPending ? "Saving..." : "Save settings"}
            </Button>
            <span aria-live="polite" className="text-sm text-muted-foreground">
              {save.isSuccess && "Saved."}
            </span>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

function Refresh({ disabled }: { disabled: boolean }) {
  const queryClient = useQueryClient();
  const refresh = useMutation({
    mutationFn: () => post<SignalRefreshResult>("/signals/refresh"),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["external-events"] });
      void queryClient.invalidateQueries({ queryKey: ["supplier-risk"] });
      void queryClient.invalidateQueries({ queryKey: ["alerts"] });
    },
  });
  return (
    <div className="space-y-2">
      <Button variant="outline" onClick={() => refresh.mutate()} disabled={disabled || refresh.isPending}>
        <RefreshCw aria-hidden="true" />
        {refresh.isPending ? "Refreshing..." : "Refresh now"}
      </Button>
      <div aria-live="polite">
        {refresh.data && (
          <Alert variant={refresh.data.status === "DISABLED" ? "warning" : "success"}>
            <CircleCheck aria-hidden="true" />
            <AlertDescription className="mt-0">
              {refresh.data.status === "DISABLED"
                ? "Signals are switched off, nothing was fetched."
                : `Updated. New alerts: ${refresh.data.alerts?.created ?? 0}, resolved: ${refresh.data.alerts?.resolved ?? 0}.`}
            </AlertDescription>
          </Alert>
        )}
      </div>
      <ActionError error={refresh.error} />
    </div>
  );
}

function Events({ activeOnly, type, severity }: { activeOnly: boolean; type: string; severity: string }) {
  const query = useQuery({
    queryKey: ["external-events", activeOnly, type, severity],
    queryFn: () => get<ExternalEvent[]>("/external-events", { active: activeOnly, type: type || null, severity: severity || null, limit: 200 }),
  });
  return (
    <QueryBoundary query={query}>
      {(events) =>
        events.length === 0 ? (
          <EmptyState icon={<CircleCheck className="size-8" />} title="No outside event is near your suppliers or locations right now" description="Events appear when weather alerts, disasters or news match a supplier or location. Check that suppliers and locations have coordinates, or widen the radii in Settings." />
        ) : (
          <div className="space-y-2">
            <p className="text-sm text-muted-foreground" aria-live="polite">
              {events.length} event{events.length === 1 ? "" : "s"}
            </p>
            <DataTable caption="Outside events near your suppliers and locations" columns={columns} rows={sortEvents(events)} rowKey={(e) => e.id} pageSize={15} />
          </div>
        )
      }
    </QueryBoundary>
  );
}

function Signals({ settings }: { settings: SignalSettings }) {
  const { canAdmin } = usePermissions();
  const [activeOnly, setActiveOnly] = useState(true);
  const [type, setType] = useState("");
  const [severity, setSeverity] = useState("");

  return (
    <div className="space-y-6">
      {!settings.server_enabled && (
        <Alert variant="info">
          <AlertDescription className="mt-0">External signals are switched off on this server (the operator sets SIGNALS_ENABLED=true).</AlertDescription>
        </Alert>
      )}
      {settings.server_enabled && !settings.enabled && (
        <Alert variant="info">
          <AlertDescription className="mt-0">Signals are switched off for your company. {canAdmin ? "Switch them on in Settings below." : "An administrator can switch them on."}</AlertDescription>
        </Alert>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Events</CardTitle>
          <CardDescription>Weather alerts, natural disasters and supplier news matched to your suppliers and locations.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex flex-wrap items-end gap-4">
            <label className="flex h-10 items-center gap-2 text-sm">
              <input type="checkbox" className="size-4 accent-[var(--primary)]" checked={activeOnly} onChange={(e) => setActiveOnly(e.target.checked)} />
              Only events in progress
            </label>
            <SelectField label="Type" value={type} onChange={setType} options={[["", "All types"], ...EVENT_TYPES.map((t): [string, string] => [t, titleCase(t.toLowerCase())])]} />
            <SelectField label="Severity" value={severity} onChange={setSeverity} options={[["", "All severities"], ...SEVERITIES.map((s): [string, string] => [s, titleCase(s.toLowerCase())])]} />
          </div>
          {canAdmin && <Refresh disabled={!settings.server_enabled} />}
          <Events activeOnly={activeOnly} type={type} severity={severity} />
          {settings.attribution.map((line) => (
            <p key={line} className="text-xs text-muted-foreground">
              {line}
            </p>
          ))}
          <p className="text-xs text-muted-foreground">Alerts and scores are indications from public feeds, not official warnings; follow your local authorities.</p>
        </CardContent>
      </Card>

      <Explanations />
      {canAdmin && <SettingsCard settings={settings} />}
    </div>
  );
}

export function SignalsPage() {
  const query = useQuery({ queryKey: ["signals-settings"], queryFn: () => get<SignalSettings>("/signals/settings") });
  return (
    <>
      <PageHeader
        title="External signals"
        description="Weather alerts, natural disasters and supplier news near your suppliers and locations. They raise alerts and add an external component to the supplier risk score."
      />
      <QueryBoundary query={query}>{(settings) => <Signals settings={settings} />}</QueryBoundary>
    </>
  );
}

