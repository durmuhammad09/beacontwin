import type { Metadata } from "next";
import { Suspense } from "react";
import { SsoCallback } from "@/components/auth/sso-callback";

export const metadata: Metadata = { title: "Signing in" };

export default function SsoCallbackPage() {
  return (
    <main id="main" className="flex min-h-screen items-center justify-center p-4">
      <Suspense fallback={null}>
        <SsoCallback />
      </Suspense>
    </main>
  );
}