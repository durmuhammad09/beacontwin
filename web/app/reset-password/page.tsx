import type { Metadata, Viewport } from "next";
import { Suspense } from "react";
import { AuthFrame } from "@/components/auth/auth-frame";
import { ResetPassword } from "@/components/auth/password-reset";
import { BRAND_VIEWPORT } from "@/lib/brand";

export const metadata: Metadata = { title: "Set a new password" };
export const viewport: Viewport = BRAND_VIEWPORT;

export default function ResetPasswordPage() {
  return (
    <AuthFrame title="Set a new password" subtitle="Choose a new password for your BeaconTwin account.">
      <Suspense fallback={null}>
        <ResetPassword />
      </Suspense>
    </AuthFrame>
  );
}
