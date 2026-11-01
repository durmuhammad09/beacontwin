import type { Metadata, Viewport } from "next";
import { Suspense } from "react";
import { AuthFrame } from "@/components/auth/auth-frame";
import { VerifyEmail } from "@/components/auth/verify-email";
import { BRAND_VIEWPORT } from "@/lib/brand";

export const metadata: Metadata = { title: "Confirm your email" };
export const viewport: Viewport = BRAND_VIEWPORT;

export default function VerifyEmailPage() {
  return (
    <AuthFrame title="Confirm your email" subtitle="One moment while we open your BeaconTwin workspace.">
      <Suspense fallback={null}>
        <VerifyEmail />
      </Suspense>
    </AuthFrame>
  );
}
