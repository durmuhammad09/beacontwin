import type { Metadata } from "next";
import Link from "next/link";
import { AuthFrame } from "@/components/auth/auth-frame";
import { SignupForm } from "@/components/auth/signup-form";

export const metadata: Metadata = { title: "Start your free trial" };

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
