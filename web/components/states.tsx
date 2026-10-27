"use client";

import type { UseQueryResult } from "@tanstack/react-query";
import { CircleAlert, Inbox, Lock, RefreshCw } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError } from "@/lib/api/errors";

export function EmptyState({ title, description, action, icon }: { title: string; description?: string; action?: React.ReactNode; icon?: React.ReactNode }) {
  return (
    <Card>
      <CardContent className="flex flex-col items-center gap-2 px-6 py-12 text-center">
        <div className="text-muted-foreground" aria-hidden="true">
          {icon ?? <Inbox className="size-8" />}
        </div>
        <p className="text-base font-semibold">{title}</p>
        {description && <p className="max-w-md text-sm text-muted-foreground">{description}</p>}
        {action}
      </CardContent>
    </Card>
  );
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const api = error instanceof ApiError ? error : null;
  const forbidden = api?.isForbidden;
  return (
    <Alert variant="destructive">
      {forbidden ? <Lock aria-hidden="true" /> : <CircleAlert aria-hidden="true" />}
      <div className="flex-1">
        <AlertTitle>{forbidden ? "You do not have access" : api?.isPaymentRequired ? "Plan limit or read-only workspace" : "This could not be loaded"}</AlertTitle>
        <AlertDescription>{api?.message ?? "Something went wrong. Please try again."}</AlertDescription>
        {onRetry && !forbidden && (
          <Button variant="outline" size="sm" className="mt-3" onClick={onRetry}>
            <RefreshCw aria-hidden="true" />
            Try again
          </Button>
        )}
      </div>
    </Alert>
  );
}

/** Inline error for a failed action (form submit, mutation). */
export function ActionError({ error }: { error: unknown }) {
  if (!error) return null;
  const api = error instanceof ApiError ? error : null;
  return (
    <Alert variant="destructive">
      <CircleAlert aria-hidden="true" />
      <div>
        <AlertDescription className="mt-0">{api?.message ?? "Something went wrong. Please try again."}</AlertDescription>
        {api && api.errors.length > 0 && (
          <ul className="mt-2 list-disc pl-5">
            {api.errors.slice(0, 10).map((e, i) => (
              <li key={i}>
                {e.field ? `${e.field}: ` : ""}
                {e.message}
              </li>
            ))}
          </ul>
        )}
      </div>
    </Alert>
  );
}

export function PageSkeleton({ kpis = 4, blocks = 2 }: { kpis?: number; blocks?: number }) {
  return (
    <div aria-busy="true" aria-live="polite">
      <span className="sr-only">Loading...</span>
      <div className="mb-4 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: kpis }, (_, i) => (
          <Skeleton key={i} className="h-24" />
        ))}
      </div>
      <div className="space-y-4">
        {Array.from({ length: blocks }, (_, i) => (
          <Skeleton key={i} className="h-64" />
        ))}
      </div>
    </div>
  );
}

/** Loading skeleton, error with retry, or the data. Empty handling stays with the page (it knows the wording). */
export function QueryBoundary<T>({
  query,
  skeleton,
  children,
}: {
  query: UseQueryResult<T>;
  skeleton?: React.ReactNode;
  children: (data: T) => React.ReactNode;
}) {
  if (query.isPending) return <>{skeleton ?? <PageSkeleton />}</>;
  if (query.isError) return <ErrorState error={query.error} onRetry={() => query.refetch()} />;
  return <>{children(query.data)}</>;
}