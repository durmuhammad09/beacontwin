"use client";

import { MailCheck } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useId, useRef, useState } from "react";
import { passwordProblems } from "@/components/auth/signup-form";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api/errors";
import { authRequest } from "@/lib/api/client";

const INVALID = "This reset link is invalid or has expired. Ask for a new one.";

const message = (cause: unknown) => (cause instanceof ApiError ? cause.message : "Something went wrong. Please try again.");

/** "Forgot password?": asks for a reset link. The answer never says whether the address has an account. */
export function ForgotPassword() {
  const emailId = useId();
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (sent) {
    return (
      <div className="space-y-4">
        <Alert variant="success">
          <MailCheck aria-hidden="true" />
          <AlertDescription className="mt-0">
            If an account uses <b>{email.trim()}</b>, we sent it a link to set a new password. It works once, for 60 minutes. Check your spam folder too.
          </AlertDescription>
        </Alert>
        <Link href="/login" className="block text-center text-sm font-medium text-primary underline-offset-4 hover:underline">
          Back to sign in
        </Link>
      </div>
    );
  }

  return (
    <form
      className="space-y-4"
      noValidate
      onSubmit={async (event) => {
        event.preventDefault();
        setBusy(true);
        setError(null);
        try {
          await authRequest("/forgot-password", { email: email.trim() });
          setSent(true);
        } catch (cause) {
          setError(message(cause));
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="space-y-1.5">
        <Label htmlFor={emailId}>Work email</Label>
        <Input id={emailId} type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} />
      </div>
      {error && (
        <Alert variant="destructive">
          <AlertDescription className="mt-0">{error}</AlertDescription>
        </Alert>
      )}
      <Button type="submit" size="lg" className="w-full" disabled={busy || email.trim().length < 3}>
        {busy ? "Sending..." : "Email me a reset link"}
      </Button>
      <Link href="/login" className="block text-center text-sm font-medium text-primary underline-offset-4 hover:underline">
        Back to sign in
      </Link>
    </form>
  );
}

/** The emailed link: removes the token from the address bar, then sets the new password. It does not sign in. */
export function ResetPassword() {
  const params = useSearchParams();
  const router = useRouter();
  const passwordId = useId();
  const confirmId = useId();
  const hintId = useId();
  const cleaned = useRef(false);
  // Read once: the token is removed from the address bar below, and a re-render must not lose it.
  const [token] = useState(() => params.get("token"));
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(token ? null : INVALID);

  useEffect(() => {
    if (cleaned.current) return;
    cleaned.current = true;
    window.history.replaceState(null, "", "/reset-password"); // the token never stays in the URL or history
  }, []);

  const problems = passwordProblems(password);
  const mismatch = confirm.length > 0 && confirm !== password;

  if (!token) {
    return (
      <div className="space-y-4">
        <Alert variant="destructive">
          <AlertDescription className="mt-0">{INVALID}</AlertDescription>
        </Alert>
        <Button className="w-full" onClick={() => router.replace("/forgot-password")}>
          Ask for a new link
        </Button>
      </div>
    );
  }

  return (
    <form
      className="space-y-4"
      noValidate
      onSubmit={async (event) => {
        event.preventDefault();
        if (problems.length || mismatch || !confirm) return;
        setBusy(true);
        setError(null);
        try {
          await authRequest("/reset-password", { token, new_password: password });
          setPassword("");
          setConfirm("");
          router.replace("/login?reset=1");
        } catch (cause) {
          setError(message(cause));
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="space-y-1.5">
        <Label htmlFor={passwordId}>New password</Label>
        <Input
          id={passwordId}
          type="password"
          autoComplete="new-password"
          required
          maxLength={128}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          aria-describedby={hintId}
          aria-invalid={password.length > 0 && problems.length > 0}
        />
        <p id={hintId} className="text-xs text-muted-foreground">
          {password && problems.length ? `Still needs ${problems.join(", ")}.` : "At least 10 characters with a letter and a number."}
        </p>
      </div>
      <div className="space-y-1.5">
        <Label htmlFor={confirmId}>Repeat the new password</Label>
        <Input id={confirmId} type="password" autoComplete="new-password" required maxLength={128} value={confirm} onChange={(e) => setConfirm(e.target.value)} aria-invalid={mismatch} />
        {mismatch && <p className="text-xs text-destructive">The two passwords are not the same.</p>}
      </div>
      {error && (
        <Alert variant="destructive">
          <AlertDescription className="mt-0">{error}</AlertDescription>
        </Alert>
      )}
      <Button type="submit" size="lg" className="w-full" disabled={busy || problems.length > 0 || !confirm || mismatch}>
        {busy ? "Saving..." : "Set new password"}
      </Button>
      <p className="text-center text-xs text-muted-foreground">You will be signed out on every device, then sign in with the new password.</p>
    </form>
  );
}
