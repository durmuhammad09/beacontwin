import type { Metadata, Viewport } from "next";
import { AuthFrame } from "@/components/auth/auth-frame";
import { ForgotPassword } from "@/components/auth/password-reset";
import { BRAND_VIEWPORT } from "@/lib/brand";

export const metadata: Metadata = { title: "Forgot password" };
export const viewport: Viewport = BRAND_VIEWPORT;

export default function ForgotPasswordPage() {
  return (
    <AuthFrame title="Forgot your password?" subtitle="Enter your work email and we will send you a link to set a new one.">
      <ForgotPassword />
    </AuthFrame>
  );
}
