"use client";

import { MailCheck } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api/errors";
import { authRequest } from "@/lib/api/client";

/** "Resend email": asks for a new confirmation link. The answer never says whether the address has an account. */
export function ResendVerification({ email }: { email: string }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const resend = async () => {
    setBusy(true);
    setNote(null);
    try {
      await authRequest("/resend-verification", { email: email.trim() });
      setNote("If this address is waiting for confirmation, a new link is on its way. Check your spam folder too.");
    } catch (cause) {
      setNote(cause instanceof ApiError ? cause.message : "Something went wrong. Please try again.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-2">
      <Button type="button" variant="outline" className="w-full" onClick={resend} disabled={busy || !email.trim()}>
        <MailCheck aria-hidden="true" />
        {busy ? "Sending..." : "Resend email"}
      </Button>
      {note && (
        <p role="status" className="text-xs text-muted-foreground">
          {note}
        </p>
      )}
    </div>
  );
}
