"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api/errors";
import { authRequest } from "@/lib/api/client";
import { APP_HOME } from "@/lib/safe-redirect";

const INVALID = "This confirmation link is invalid or has expired. Sign in to get a new one.";

/** Receives the emailed one-time token, removes it from the address bar, confirms the address and signs in. */
export function VerifyEmail() {
  const params = useSearchParams();
  const router = useRouter();
  const queryClient = useQueryClient();
  const started = useRef(false);
  // Read once: the token is removed from the address bar below, and a re-render must not lose it.
  const [token] = useState(() => params.get("token"));
  const [failure, setFailure] = useState<string | null>(null);
  const error = failure ?? (token ? null : INVALID);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    window.history.replaceState(null, "", "/verify-email"); // the token never stays in the URL or history

    if (!token) return;

    authRequest<{ mfa_required?: boolean }>("/verify-email", { token })
      .then(async (result) => {
        if (result?.mfa_required) {
          router.replace("/login"); // confirmed; the second step starts from the sign-in page
          return;
        }
        await queryClient.invalidateQueries({ queryKey: ["me"] });
        router.replace(APP_HOME);
        router.refresh();
      })
      .catch((cause) => setFailure(cause instanceof ApiError ? cause.message : "Something went wrong. Please try again."));
  }, [token, router, queryClient]);

  if (error) {
    return (
      <div className="space-y-4">
        <Alert variant="destructive">
          <AlertDescription className="mt-0">{error}</AlertDescription>
        </Alert>
        <Button className="w-full" onClick={() => router.replace("/login")}>
          Go to sign in
        </Button>
      </div>
    );
  }

  return (
    <p role="status" className="text-sm text-muted-foreground">
      Confirming your email address...
    </p>
  );
}
