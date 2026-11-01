import type { Metadata, Viewport } from "next";
import Link from "next/link";
import { Suspense } from "react";
import { AuthFrame } from "@/components/auth/auth-frame";
import { LoginForm } from "@/components/auth/login-form";
import { BRAND_VIEWPORT } from "@/lib/brand";

export const metadata: Metadata = { title: "Sign in" };
export const viewport: Viewport = BRAND_VIEWPORT;

export default function LoginPage() {
  return (
    <AuthFrame
      title="Welcome back"
      subtitle="Sign in to your BeaconTwin workspace."
      footer={
        <>
          New to BeaconTwin?{" "}
          <Link href="/signup" className="font-semibold text-primary hover:underline">
            Start a 14-day free trial
          </Link>
        </>
      }
    >
      <Suspense fallback={null}>
        <LoginForm />
      </Suspense>
    </AuthFrame>
  );
}
