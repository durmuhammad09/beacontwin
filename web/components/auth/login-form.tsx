"use client";

import { useQueryClient } from "@tanstack/react-query";
import { KeyRound, LogIn } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useId, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api/errors";
import { authRequest } from "@/lib/api/client";
import { safeNext } from "@/lib/safe-redirect";
import { ResendVerification } from "./resend-verification";

type Step = "password" | "mfa";

const SSO_ERRORS: Record<string, string> = {
  sso_not_available: "Single sign-on is not available for this account.",
  idp_error: "Your identity provider did not complete the sign-in.",
};

export function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const queryClient = useQueryClient();
  const emailId = useId();
  const passwordId = useId();
  const codeId = useId();
  const errorId = useId();

  const [step, setStep] = useState<Step>("password");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [useRecovery, setUseRecovery] = useState(false);
  const [busy, setBusy] = useState(false);
  // The email address is not confirmed yet (403 email_unverified, said only after the right password).
  const [unverified, setUnverified] = useState(false);
  const ssoReason = params.get("sso_error");
  const [error, setError] = useState<string | null>(
    ssoReason ? (SSO_ERRORS[ssoReason] ?? "Single sign-on failed. Please try again or use your password.") : null,
  );

  const finish = async () => {
    await queryClient.invalidateQueries({ queryKey: ["me"] });
    router.replace(safeNext(params.get("next")));
    router.refresh();
  };

  const fail = (cause: unknown) => {
    setError(cause instanceof ApiError ? cause.message : "Something went wrong. Please try again.");
    setUnverified(cause instanceof ApiError && cause.code === "email_unverified");
    if (cause instanceof ApiError && cause.code === "signin_expired") {
      setStep("password");
      setCode("");
    }
  };

  const submitPassword = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setUnverified(false);
    try {
      const result = await authRequest<{ mfa_required?: boolean }>("/login", { email: email.trim(), password });
      setPassword("");
      if (result.mfa_required) {
        setStep("mfa");
        return;
      }
      await finish();
    } catch (cause) {
      fail(cause);
    } finally {
      setBusy(false);
    }
  };

  const submitCode = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await authRequest("/mfa", useRecovery ? { recovery_code: code.trim() } : { code: code.trim() });
      await finish();
    } catch (cause) {
      fail(cause);
    } finally {
      setBusy(false);
    }
  };

  const startSso = async () => {
    if (!email.trim()) {
      setError("Enter your work email first, then choose single sign-on.");
      document.getElementById(emailId)?.focus();
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const result = await authRequest<{ sso: boolean; start_url?: string }>("/sso/discover", { email: email.trim() });
      if (!result.sso || !result.start_url) {
        setError("Your organization does not use single sign-on. Sign in with your password.");
        return;
      }
      const target = new URL(result.start_url);
      if (target.protocol !== "https:" && target.protocol !== "http:") throw new Error("bad url");
      window.location.assign(target.toString());
    } catch (cause) {
      fail(cause);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card>
      {step === "mfa" && (
        <CardHeader className="p-6 pb-2">
          <CardTitle>Two-step verification</CardTitle>
          <CardDescription>{useRecovery ? "Enter one of your recovery codes." : "Enter the 6-digit code from your authenticator app."}</CardDescription>
        </CardHeader>
      )}
      <CardContent className={step === "mfa" ? "p-6 pt-2" : "p-6"}>
        {params.get("changed") && !error && (
          <Alert variant="success" className="mb-4">
            <AlertDescription className="mt-0">Your password was changed. Please sign in again.</AlertDescription>
          </Alert>
        )}
        {params.get("mfa") === "on" && !error && step !== "mfa" && (
          <Alert variant="success" className="mb-4">
            <AlertDescription className="mt-0">Two-step sign-in is on. Sign in with your password, then a code from your app.</AlertDescription>
          </Alert>
        )}
        {params.get("reset") && !error && step !== "mfa" && (
          <Alert variant="success" className="mb-4">
            <AlertDescription className="mt-0">Your password was changed. Sign in with the new password.</AlertDescription>
          </Alert>
        )}
        {params.get("mfa") === "off" && !error && (
          <Alert variant="success" className="mb-4">
            <AlertDescription className="mt-0">Two-step sign-in is off. Please sign in again.</AlertDescription>
          </Alert>
        )}
        {error && (
          <Alert variant="destructive" className="mb-4" id={errorId}>
            <AlertDescription className="mt-0">{error}</AlertDescription>
          </Alert>
        )}
        {unverified && step === "password" && (
          <div className="mb-4">
            <ResendVerification email={email} />
          </div>
        )}

        {step === "password" ? (
          <form onSubmit={submitPassword} className="space-y-4" noValidate>
            <div className="space-y-1.5">
              <Label htmlFor={emailId}>Email</Label>
              <Input id={emailId} type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} aria-invalid={!!error} aria-describedby={error ? errorId : undefined} />
            </div>
            <div className="space-y-1.5">
              <div className="flex items-baseline justify-between gap-3">
                <Label htmlFor={passwordId}>Password</Label>
                <Link href="/forgot-password" className="text-sm font-medium text-primary underline-offset-4 hover:underline">
                  Forgot password?
                </Link>
              </div>
              <Input id={passwordId} type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} aria-invalid={!!error} />
            </div>
            <Button type="submit" size="lg" className="w-full" disabled={busy || !email || !password}>
              <LogIn aria-hidden="true" />
              {busy ? "Signing in..." : "Sign in"}
            </Button>
            <div className="relative py-1 text-center text-xs text-muted-foreground" role="separator">
              <span className="bg-card px-2">or</span>
            </div>
            <Button type="button" variant="outline" size="lg" className="w-full" onClick={startSso} disabled={busy}>
              <KeyRound aria-hidden="true" />
              Sign in with SSO
            </Button>
          </form>
        ) : (
          <form onSubmit={submitCode} className="space-y-4" noValidate>
            <div className="space-y-1.5">
              <Label htmlFor={codeId}>{useRecovery ? "Recovery code" : "Authentication code"}</Label>
              <Input
                id={codeId}
                inputMode={useRecovery ? "text" : "numeric"}
                autoComplete="one-time-code"
                autoFocus
                required
                value={code}
                onChange={(e) => setCode(e.target.value)}
                aria-invalid={!!error}
                aria-describedby={error ? errorId : undefined}
              />
            </div>
            <Button type="submit" className="w-full" disabled={busy || code.trim().length < 6}>
              {busy ? "Verifying..." : "Verify and sign in"}
            </Button>
            <div className="flex justify-between">
              <Button type="button" variant="link" className="h-auto p-0" onClick={() => { setUseRecovery((v) => !v); setCode(""); setError(null); }}>
                {useRecovery ? "Use authenticator code" : "Use a recovery code"}
              </Button>
              <Button type="button" variant="link" className="h-auto p-0" onClick={() => { setStep("password"); setCode(""); setError(null); }}>
                Back
              </Button>
            </div>
          </form>
        )}
      </CardContent>
    </Card>
  );
}