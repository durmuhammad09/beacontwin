import type { Metadata, Viewport } from "next";
import Link from "next/link";
import { AuthFrame } from "@/components/auth/auth-frame";
import { SignupForm } from "@/components/auth/signup-form";
import { BRAND_VIEWPORT } from "@/lib/brand";

export const metadata: Metadata = { title: "Start your free trial" };
export const viewport: Viewport = BRAND_VIEWPORT;

export default function SignupPage() {
  return (
    <AuthFrame
      title="Start your free trial"
      subtitle="Free for 14 days. Set up your workspace in minutes."
      footer={
        <>
          Already have an account?{" "}
          <Link href="/login" className="font-semibold text-primary hover:underline">
            Sign in
          </Link>
        </>
      }
    >
      <SignupForm />
    </AuthFrame>
  );
}
