import type { Metadata, Viewport } from "next";
import { Suspense } from "react";
import { SsoCallback } from "@/components/auth/sso-callback";
import { BRAND_VIEWPORT } from "@/lib/brand";

export const metadata: Metadata = { title: "Signing in" };
export const viewport: Viewport = BRAND_VIEWPORT;

export default function SsoCallbackPage() {
  return (
    <main id="main" className="flex min-h-screen items-center justify-center p-4">
      <Suspense fallback={null}>
        <SsoCallback />
      </Suspense>
    </main>
  );
}