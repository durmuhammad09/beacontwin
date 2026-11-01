"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleCheck, Copy, Download, ShieldCheck, ShieldOff } from "lucide-react";
import { useRouter } from "next/navigation";
import QRCode from "qrcode";
import { useId, useMemo, useState } from "react";
import { PageHeader } from "@/components/page-header";
import { ActionError, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { authRequest, get, post } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import { useUser } from "@/lib/auth/user";
import { saveBlob } from "@/lib/download";

type MfaStatus = components["schemas"]["MfaStatusOut"];
type MfaEnroll = components["schemas"]["MfaEnrollOut"];
type RecoveryCodes = components["schemas"]["MfaRecoveryCodesOut"];

/** Signs out here (the API has already ended the other sessions) and opens the sign-in page. */
function useSignOutTo() {
  const router = useRouter();
  return async (query: string) => {
    try {
      await authRequest("/logout");
    } finally {
      router.replace(`/login?${query}`);
    }
  };
}

/** The otpauth:// link as a QR code, drawn as SVG squares (no image URL, no HTML injection). Dark on white in both themes. */
export function QrCode({ value, label }: { value: string; label: string }) {
  const path = useMemo(() => {
    const { modules } = QRCode.create(value, { errorCorrectionLevel: "M" });
    const parts: string[] = [];
    for (let row = 0; row < modules.size; row++) {
      for (let col = 0; col < modules.size; col++) {
        if (modules.get(row, col)) parts.push(`M${col + 4} ${row + 4}h1v1h-1z`);
      }
    }
    return { d: parts.join(""), size: modules.size + 8 };
  }, [value]);

  return (
    <svg role="img" aria-label={label} viewBox={`0 0 ${path.size} ${path.size}`} className="size-48 rounded-lg border bg-white" shapeRendering="crispEdges">
      <rect width={path.size} height={path.size} fill="#ffffff" />
      <path d={path.d} fill="#0b1b3f" />
    </svg>
  );
}

/** "JBSWY3DPEHPK3PXP" -> "JBSW Y3DP EHPK 3PXP": easier to type by hand. */
export function groupSecret(secret: string): string {
  return secret.replace(/(.{4})(?=.)/g, "$1 ");
}

function RecoveryCodeList({ codes, email }: { codes: string[]; email: string }) {
  const [copied, setCopied] = useState(false);
  const text = `BeaconTwin recovery codes for ${email}\nEach code works once. Keep them somewhere safe.\n\n${codes.join("\n")}\n`;
  return (
    <div className="space-y-3">
      <ul className="grid max-w-md grid-cols-2 gap-2 rounded-lg border bg-muted/40 p-4 font-mono text-sm" aria-label="Recovery codes">
        {codes.map((code) => (
          <li key={code}>{code}</li>
        ))}
      </ul>
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="outline"
          onClick={() => {
            void navigator.clipboard?.writeText(text).then(() => setCopied(true));
          }}
        >
          <Copy aria-hidden="true" />
          {copied ? "Copied" : "Copy"}
        </Button>
        <Button type="button" variant="outline" onClick={() => saveBlob(new Blob([text], { type: "text/plain" }), "beacontwin-recovery-codes.txt")}>
          <Download aria-hidden="true" />
          Download
        </Button>
      </div>
    </div>
  );
}

function TurnOn({ email }: { email: string }) {
  const passwordId = useId();
  const codeId = useId();
  const signOutTo = useSignOutTo();
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [saved, setSaved] = useState(false);

  const enroll = useMutation({ mutationFn: () => post<MfaEnroll>("/auth/mfa/enroll", { password }) });
  const activate = useMutation({ mutationFn: () => post<RecoveryCodes>("/auth/mfa/activate", { code: code.replace(/\s/g, "") }) });

  if (activate.data) {
    return (
      <div className="space-y-4">
        <Alert variant="success">
          <CircleCheck aria-hidden="true" />
          <AlertDescription className="mt-0">Two-step sign-in is on. Save these recovery codes now: they are shown only once.</AlertDescription>
        </Alert>
        <p className="text-sm text-muted-foreground">If you lose your phone, sign in with one of these codes instead of a code from the app. Each code works once.</p>
        <RecoveryCodeList codes={activate.data.recovery_codes} email={email} />
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={saved} onChange={(e) => setSaved(e.target.checked)} className="size-4 accent-[var(--primary)]" />
          I have saved my recovery codes
        </label>
        <Button disabled={!saved} onClick={() => void signOutTo("mfa=on")}>
          Done: sign in again
        </Button>
        <p className="text-xs text-muted-foreground">Your other devices have been signed out. Sign in again here with your password and a code from the app.</p>
      </div>
    );
  }

  if (enroll.data) {
    return (
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          activate.mutate();
        }}
      >
        <ol className="list-decimal space-y-1 pl-5 text-sm">
          <li>Open an authenticator app on your phone (Google Authenticator, Microsoft Authenticator, Authy or similar).</li>
          <li>Scan this QR code, or type the key below.</li>
          <li>Enter the 6-digit code the app shows.</li>
        </ol>
        <div className="flex flex-wrap items-start gap-6">
          <QrCode value={enroll.data.otpauth_uri} label="QR code for your authenticator app" />
          <div className="space-y-1.5">
            <p className="text-sm font-medium">Key (if you cannot scan)</p>
            <code className="block rounded-md border bg-muted/40 px-3 py-2 font-mono text-sm tracking-wider">{groupSecret(enroll.data.secret)}</code>
          </div>
        </div>
        <div className="max-w-xs space-y-1.5">
          <Label htmlFor={codeId}>6-digit code</Label>
          <Input id={codeId} inputMode="numeric" autoComplete="one-time-code" required maxLength={8} value={code} onChange={(e) => setCode(e.target.value)} />
        </div>
        <ActionError error={activate.error} />
        <Button type="submit" disabled={activate.isPending || code.replace(/\s/g, "").length < 6}>
          {activate.isPending ? "Checking..." : "Turn on two-step sign-in"}
        </Button>
      </form>
    );
  }

  return (
    <form
      className="max-w-sm space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        enroll.mutate();
      }}
    >
      <div className="space-y-1.5">
        <Label htmlFor={passwordId}>Your password</Label>
        <Input id={passwordId} type="password" required autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
      </div>
      <ActionError error={enroll.error} />
      <Button type="submit" disabled={enroll.isPending || !password}>
        <ShieldCheck aria-hidden="true" />
        {enroll.isPending ? "Starting..." : "Set up two-step sign-in"}
      </Button>
    </form>
  );
}

function ManageOn({ status, email }: { status: MfaStatus; email: string }) {
  const queryClient = useQueryClient();
  const signOutTo = useSignOutTo();
  const ids = { regenPass: useId(), regenCode: useId(), offPass: useId(), offCode: useId() };
  const [regen, setRegen] = useState({ password: "", code: "" });
  const [off, setOff] = useState({ password: "", code: "" });

  const newCodes = useMutation({
    mutationFn: () => post<RecoveryCodes>("/auth/mfa/recovery-codes", { password: regen.password, code: regen.code.replace(/\s/g, "") }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["mfa"] }),
  });
  // A code from the app (6 digits) or a recovery code.
  const offCode = off.code.replace(/\s/g, "");
  const turnOff = useMutation({
    mutationFn: () => post("/auth/mfa/disable", /^\d{6,8}$/.test(offCode) ? { password: off.password, code: offCode } : { password: off.password, recovery_code: off.code.trim() }),
    onSuccess: () => void signOutTo("mfa=off"),
  });

  return (
    <div className="space-y-6">
      <p className="text-sm">
        Recovery codes left: <b>{status.recovery_codes_remaining}</b>
        {status.recovery_codes_remaining <= 3 && <span className="text-destructive"> (make new ones soon)</span>}
      </p>

      <section aria-labelledby={`${ids.regenPass}-h`} className="space-y-3 rounded-lg border p-4">
        <h3 id={`${ids.regenPass}-h`} className="font-semibold">New recovery codes</h3>
        {newCodes.data ? (
          <>
            <p className="text-sm text-muted-foreground">Your old recovery codes no longer work. Save these:</p>
            <RecoveryCodeList codes={newCodes.data.recovery_codes} email={email} />
          </>
        ) : (
          <form
            className="grid gap-3 md:grid-cols-3 md:items-end"
            onSubmit={(e) => {
              e.preventDefault();
              newCodes.mutate();
            }}
          >
            <div className="space-y-1.5">
              <Label htmlFor={ids.regenPass}>Password</Label>
              <Input id={ids.regenPass} type="password" required autoComplete="current-password" value={regen.password} onChange={(e) => setRegen({ ...regen, password: e.target.value })} />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor={ids.regenCode}>Code from the app</Label>
              <Input id={ids.regenCode} inputMode="numeric" autoComplete="one-time-code" required value={regen.code} onChange={(e) => setRegen({ ...regen, code: e.target.value })} />
            </div>
            <Button type="submit" variant="outline" disabled={newCodes.isPending}>
              {newCodes.isPending ? "Making..." : "Make new codes"}
            </Button>
          </form>
        )}
        <ActionError error={newCodes.error} />
      </section>

      <section aria-labelledby={`${ids.offPass}-h`} className="space-y-3 rounded-lg border p-4">
        <h3 id={`${ids.offPass}-h`} className="font-semibold">Turn off two-step sign-in</h3>
        <p className="text-sm text-muted-foreground">Not recommended. You will be signed out of every device.</p>
        <form
          className="grid gap-3 md:grid-cols-3 md:items-end"
          onSubmit={(e) => {
            e.preventDefault();
            turnOff.mutate();
          }}
        >
          <div className="space-y-1.5">
            <Label htmlFor={ids.offPass}>Password</Label>
            <Input id={ids.offPass} type="password" required autoComplete="current-password" value={off.password} onChange={(e) => setOff({ ...off, password: e.target.value })} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={ids.offCode}>Code from the app, or a recovery code</Label>
            <Input id={ids.offCode} autoComplete="one-time-code" required value={off.code} onChange={(e) => setOff({ ...off, code: e.target.value })} />
          </div>
          <Button type="submit" variant="destructive" disabled={turnOff.isPending}>
            <ShieldOff aria-hidden="true" />
            {turnOff.isPending ? "Turning off..." : "Turn off"}
          </Button>
        </form>
        <ActionError error={turnOff.error} />
      </section>
    </div>
  );
}

function TwoStepCard() {
  const user = useUser();
  const status = useQuery({ queryKey: ["mfa"], queryFn: () => get<MfaStatus>("/auth/mfa") });
  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-start justify-between gap-3">
        <div>
          <CardTitle>Two-step sign-in (MFA)</CardTitle>
          <CardDescription>After your password, sign-in asks for a 6-digit code from an app on your phone, so a stolen password alone is not enough.</CardDescription>
        </div>
        {status.data && <Badge variant={status.data.enabled ? "low" : "high"}>{status.data.enabled ? "On" : "Off"}</Badge>}
      </CardHeader>
      <CardContent>
        <QueryBoundary query={status}>{(s) => (s.enabled ? <ManageOn status={s} email={user.email} /> : <TurnOn email={user.email} />)}</QueryBoundary>
      </CardContent>
    </Card>
  );
}

function PasswordCard() {
  const signOutTo = useSignOutTo();
  const currentId = useId();
  const newId = useId();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const change = useMutation({
    mutationFn: () => post("/auth/change-password", { current_password: current, new_password: next }),
    // The API signs out every session (including this one) when the password changes.
    onSuccess: () => void signOutTo("changed=1"),
  });
  return (
    <Card className="max-w-lg">
      <CardHeader>
        <CardTitle>Change password</CardTitle>
        <CardDescription>At least 10 characters with a letter and a number. You will be signed out of every device afterwards.</CardDescription>
      </CardHeader>
      <CardContent>
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            change.mutate();
          }}
        >
          <div className="space-y-1.5">
            <Label htmlFor={currentId}>Current password</Label>
            <Input id={currentId} type="password" required autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={newId}>New password</Label>
            <Input id={newId} type="password" required minLength={10} maxLength={128} autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
          </div>
          <ActionError error={change.error} />
          <Button type="submit" disabled={change.isPending || !current || next.length < 10}>
            {change.isPending ? "Changing..." : "Change password"}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}

export function AccountPage() {
  const user = useUser();
  return (
    <>
      <PageHeader title="My account" description={`Sign-in security for ${user.email}.`} />
      <div className="space-y-6">
        <TwoStepCard />
        <PasswordCard />
      </div>
    </>
  );
}
