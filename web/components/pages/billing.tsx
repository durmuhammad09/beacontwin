"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { useState } from "react";
import { PageHeader } from "@/components/page-header";
import { ActionError, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { KpiCard } from "@/components/kpi-card";
import { Progress } from "@/components/ui/progress";
import { get, post } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import { usePermissions } from "@/lib/auth/user";
import { formatDate, formatNumber } from "@/lib/utils";

type Overview = components["schemas"]["BillingOverviewOut"];

const STATUS: Record<string, { label: string; variant: "low" | "medium" | "high" | "unknown" }> = {
  trialing: { label: "Trial", variant: "low" },
  active: { label: "Active", variant: "low" },
  past_due: { label: "Payment due", variant: "medium" },
  paused: { label: "Paused", variant: "high" },
  canceled: { label: "Canceled", variant: "medium" },
  expired: { label: "Expired", variant: "high" },
};

const USAGE: Array<[string, keyof Overview["usage"], string]> = [
  ["Products", "products", "max_products"],
  ["Locations", "locations", "max_locations"],
  ["Active users", "users", "max_users"],
  ["AI analyst questions this month", "ai_queries", "ai_queries_per_month"],
];

/** Only an https link to the payment provider may be opened. */
export function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" ? parsed.toString() : null;
  } catch {
    return null;
  }
}

function limitOf(limits: Record<string, unknown>, key: string): number | null {
  const value = limits[key];
  return typeof value === "number" ? value : null;
}

function BillingContent({ overview }: { overview: Overview }) {
  const [link, setLink] = useState<string | null>(null);
  const limits = overview.plan.limits as unknown as Record<string, unknown>;

  const checkout = useMutation({
    mutationFn: (planCode: string) => post<{ action: string; url?: string | null }>("/billing/checkout", { plan_code: planCode }),
    onSuccess: (result) => setLink(safeExternalUrl(result.url)),
  });
  const portal = useMutation({
    mutationFn: () => get<{ url: string }>("/billing/portal"),
    onSuccess: (result) => setLink(safeExternalUrl(result.url)),
  });

  if (!overview.enabled) {
    return (
      <Alert variant="info">
        <AlertDescription className="mt-0">Billing is not enabled on this installation: there are no plan limits.</AlertDescription>
      </Alert>
    );
  }

  const status = STATUS[overview.status] ?? { label: overview.status, variant: "unknown" as const };
  const plans = overview.plans.filter((p) => p.purchasable);

  return (
    <div className="space-y-6">
      {overview.read_only && (
        <Alert variant="destructive">
          <div>
            <AlertTitle>This workspace is read-only</AlertTitle>
            <AlertDescription>Your subscription has ended. Your data is safe. Choose a plan below to make changes again.</AlertDescription>
          </div>
        </Alert>
      )}

      <section aria-label="Plan" className="grid gap-4 sm:grid-cols-3">
        <KpiCard label="Plan" value={overview.plan.name} />
        <KpiCard label="Status" value={<Badge variant={status.variant}>{status.label}</Badge>} />
        {overview.status === "trialing" && overview.trial_ends_at ? <KpiCard label="Trial ends" value={formatDate(overview.trial_ends_at)} /> : <KpiCard label="Current period ends" value={formatDate(overview.current_period_end)} />}
      </section>

      <Card>
        <CardHeader>
          <CardTitle>Usage</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          {USAGE.map(([label, usedKey, limitKey]) => {
            const used = overview.usage[usedKey] as number;
            const limit = limitOf(limits, limitKey);
            return (
              <div key={label}>
                <p className="mb-1 text-sm">
                  {label}: <strong>{formatNumber(used)}{limit === null ? " (unlimited)" : ` of ${formatNumber(limit)}`}</strong>
                </p>
                {limit !== null && <Progress value={limit ? (used / limit) * 100 : 100} label={`${label} used`} />}
              </div>
            );
          })}
          <p className="text-sm text-muted-foreground">
            API calls this month ({overview.usage.period}): {formatNumber(overview.usage.api_calls)}
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Change plan</CardTitle>
        </CardHeader>
        <CardContent>
          {plans.length === 0 ? (
            <p className="text-sm text-muted-foreground">No plan can be bought online yet. Please contact us.</p>
          ) : (
            <div className="grid gap-4 md:grid-cols-3">
              {plans.map((plan) => {
                const current = plan.code === overview.plan.code && ["active", "past_due"].includes(overview.status);
                const planLimits = plan.limits as unknown as Record<string, unknown>;
                return (
                  <div key={plan.code} className="rounded-lg border p-4">
                    <h3 className="font-semibold">{plan.name}</h3>
                    <ul className="my-3 space-y-1 text-sm text-muted-foreground">
                      {USAGE.map(([label, , limitKey]) => {
                        const limit = limitOf(planLimits, limitKey);
                        return (
                          <li key={limitKey}>
                            {label}: {limit === null ? "unlimited" : formatNumber(limit)}
                          </li>
                        );
                      })}
                    </ul>
                    <Button className="w-full" disabled={current || checkout.isPending} onClick={() => checkout.mutate(plan.code)}>
                      {current ? "Current plan" : `Choose ${plan.name}`}
                    </Button>
                  </div>
                );
              })}
            </div>
          )}
          <div className="mt-4 space-y-3" aria-live="polite">
            <ActionError error={checkout.error ?? portal.error} />
            {checkout.isSuccess && !link && (
              <Alert variant="success">
                <AlertDescription className="mt-0">Plan change requested. It shows here once the provider confirms it.</AlertDescription>
              </Alert>
            )}
            {link && (
              <Button asChild>
                <a href={link} target="_blank" rel="noopener noreferrer">
                  <ExternalLink aria-hidden="true" />
                  Open secure checkout (opens in a new tab)
                </a>
              </Button>
            )}
          </div>
        </CardContent>
      </Card>

      {overview.has_billing_account && (
        <Card>
          <CardHeader>
            <CardTitle>Payment details and invoices</CardTitle>
          </CardHeader>
          <CardContent>
            <Button variant="outline" onClick={() => portal.mutate()} disabled={portal.isPending}>
              {portal.isPending ? "Opening..." : "Manage billing"}
            </Button>
            <p className="mt-2 text-xs text-muted-foreground">Card details are handled by the payment provider and never pass through this application.</p>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

export function BillingPage() {
  const { canOwn } = usePermissions();
  const query = useQuery({ queryKey: ["billing"], queryFn: () => get<Overview>("/billing"), enabled: canOwn });

  return (
    <>
      <PageHeader title="Billing" description="Your plan, usage and payment details." />
      {!canOwn ? (
        <Alert variant="info">
          <AlertDescription className="mt-0">Only the account owner can see and change billing.</AlertDescription>
        </Alert>
      ) : (
        <QueryBoundary query={query}>{(overview) => <BillingContent overview={overview} />}</QueryBoundary>
      )}
    </>
  );
}