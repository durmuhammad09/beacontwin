import type { Metadata } from "next";
import { ExpiryRiskPage } from "@/components/pages/expiry-risk";

export const metadata: Metadata = { title: "Expiry risk" };

export default function Page() {
  return <ExpiryRiskPage />;
}
