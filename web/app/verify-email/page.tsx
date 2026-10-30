import type { Metadata } from "next";
import { Suspense } from "react";
import { AuthFrame } from "@/components/auth/auth-frame";
import { VerifyEmail } from "@/components/auth/verify-email";

export const metadata: Metadata = { title: "Confirm your email" };

export default function VerifyEmailPage() {
  return (
    <AuthFrame title="Confirm your email" subtitle="One moment while we open your BeaconTwin workspace.">
      <Suspense fallback={null}>
        <VerifyEmail />
      </Suspense>
    </AuthFrame>
  );
}
