"use client";

import { useQuery } from "@tanstack/react-query";
import { Lock, X } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { get } from "@/lib/api/client";
import { usePermissions } from "@/lib/auth/user";
import { dismissPaymentRequired, usePaymentRequiredNotice } from "@/lib/read-only";

/** Billing banner: shown to everyone after a 402, and to owners as soon as the subscription is read-only. */
export function BillingNotice() {
  const { canOwn } = usePermissions();
  const notice = usePaymentRequiredNotice();
  const billing = useQuery({
    queryKey: ["billing"],
    queryFn: () => get<{ read_only: boolean; enabled: boolean }>("/billing"),
    enabled: canOwn,
    staleTime: 60_000,
    retry: false,
  });

  const readOnly = canOwn && billing.data?.enabled && billing.data.read_only;
  const message = readOnly
    ? "Your subscription has ended, so this workspace is read-only. Your data is safe; choose a plan to make changes again."
    : notice;

  if (!message) return null;

  return (
    <div role="alert" className="flex items-start gap-3 border-b border-[var(--chart-medium)] bg-[var(--risk-medium-bg)] px-4 py-3 text-sm text-[var(--risk-medium-fg)] lg:px-6">
      <Lock className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
      <p className="flex-1">
        {message}{" "}
        {canOwn ? (
          <Link href="/billing" className="font-semibold underline">
            Go to Billing
          </Link>
        ) : (
          <span>Ask the account owner to update the plan.</span>
        )}
      </p>
      {!readOnly && (
        <Button variant="ghost" size="icon" className="size-6 text-current hover:bg-transparent" onClick={dismissPaymentRequired} aria-label="Dismiss this message">
          <X aria-hidden="true" />
        </Button>
      )}
    </div>
  );
}