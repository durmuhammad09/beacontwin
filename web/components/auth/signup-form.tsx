"use client";

import { useQueryClient } from "@tanstack/react-query";
import { ArrowRight, MailOpen } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useId, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api/errors";
import { authRequest } from "@/lib/api/client";
import { APP_HOME } from "@/lib/safe-redirect";
import { ResendVerification } from "./resend-verification";

/** Mirrors the API's rule (security/password.py) so people see the problem before submitting. */
export function passwordProblems(password: string): string[] {
  const problems: string[] = [];
  if (password.length < 10) problems.push("at least 10 characters");
  if (!/\p{L}/u.test(password)) problems.push("a letter");
  if (!/\d/.test(password)) problems.push("a number");
  return problems;
}

export function SignupForm() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const companyId = useId();
  const emailId = useId();
  const passwordId = useId();
  const hintId = useId();
  const errorId = useId();

  const [company, setCompany] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [terms, setTerms] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Set when the API asks for the email address to be confirmed first (202, no session yet).
  const [pendingEmail, setPendingEmail] = useState<string | null>(null);

  const problems = passwordProblems(password);
  const ready = company.trim().length >= 2 && email.trim().length >= 3 && problems.length === 0 && terms;

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!ready) return;
    setBusy(true);
    setError(null);
    try {
      const result = await authRequest<{ verification_required?: boolean; email?: string }>("/register", { company_name: company.trim(), email: email.trim(), password, accept_terms: terms });
      setPassword("");
      if (result?.verification_required) {
        setPendingEmail(result.email || email.trim());
        return;
      }
      await queryClient.invalidateQueries({ queryKey: ["me"] });
      router.replace(APP_HOME);
      router.refresh();
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : "Something went wrong. Please try again.");
    } finally {
      setBusy(false);
    }
  };

  if (pendingEmail) {
    return (
      <Card>
        <CardContent className="space-y-4 p-6" role="status">
          <div className="flex items-center gap-3">
            <MailOpen className="size-6 shrink-0 text-primary" aria-hidden="true" />
            <h2 className="text-lg font-semibold">Check your email</h2>
          </div>
          <p className="text-sm text-muted-foreground">
            We sent a confirmation link to <span className="font-medium text-foreground">{pendingEmail}</span>. Open it to finish setting up your
            workspace. The link works once and expires in a day.
          </p>
          <ResendVerification email={pendingEmail} />
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardContent className="p-6">
        {error && (
          <Alert variant="destructive" className="mb-4" id={errorId}>
            <AlertDescription className="mt-0">{error}</AlertDescription>
          </Alert>
        )}
        <form onSubmit={submit} className="space-y-4" noValidate>
          <div className="space-y-1.5">
            <Label htmlFor={companyId}>Company name</Label>
            <Input id={companyId} autoComplete="organization" required maxLength={200} value={company} onChange={(e) => setCompany(e.target.value)} aria-describedby={error ? errorId : undefined} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={emailId}>Work email</Label>
            <Input id={emailId} type="email" autoComplete="email" required maxLength={320} value={email} onChange={(e) => setEmail(e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={passwordId}>Password</Label>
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
          <label className="flex items-start gap-2.5 text-sm">
            <input type="checkbox" checked={terms} onChange={(e) => setTerms(e.target.checked)} className="mt-0.5 size-4 shrink-0 accent-[var(--primary)]" />
            <span>
              I agree to the{" "}
              <Link href="/terms" target="_blank" className="font-medium text-primary underline-offset-4 hover:underline">
                Terms of Service
              </Link>{" "}
              and the{" "}
              <Link href="/privacy" target="_blank" className="font-medium text-primary underline-offset-4 hover:underline">
                Privacy Policy
              </Link>
              .
            </span>
          </label>
          <Button type="submit" size="lg" className="w-full" disabled={busy || !ready}>
            {busy ? "Creating your workspace..." : "Create my workspace"}
            {!busy && <ArrowRight aria-hidden="true" />}
          </Button>
          <p className="text-center text-xs text-muted-foreground">You become the owner of your company&apos;s workspace and can invite your team.</p>
        </form>
      </CardContent>
    </Card>
  );
}
