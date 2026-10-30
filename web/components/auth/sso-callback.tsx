"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api/errors";
import { authRequest } from "@/lib/api/client";
import { APP_HOME } from "@/lib/safe-redirect";

/** Receives the one-time sso_code from the redirect, removes it from the address bar, and trades it for the session. */
export function SsoCallback() {
  const params = useSearchParams();
  const router = useRouter();
  const queryClient = useQueryClient();
  const started = useRef(false);
  // Read once: the code is removed from the address bar below, and a re-render must not lose it.
  const [code] = useState(() => params.get("code"));
  const [failure, setFailure] = useState<string | null>(null);
  const error = failure ?? (code ? null : "The sign-in link is not valid. Please start again.");

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    window.history.replaceState(null, "", "/sso/callback"); // the code never stays in the URL or history

    if (!code) return;

    authRequest("/sso/exchange", { code })
      .then(async () => {
        await queryClient.invalidateQueries({ queryKey: ["me"] });
        router.replace(APP_HOME);
        router.refresh();
      })
      .catch((cause) => setFailure(cause instanceof ApiError ? cause.message : "Sign-in failed. Please try again."));
  }, [code, router, queryClient]);

  if (error) {
    return (
      <div className="max-w-md space-y-4">
        <Alert variant="destructive">
          <AlertDescription className="mt-0">{error}</AlertDescription>
        </Alert>
        <Button onClick={() => router.replace("/login")}>Back to sign in</Button>
      </div>
    );
  }

  return (
    <p role="status" className="text-sm text-muted-foreground">
      Signing you in...
    </p>
  );
}