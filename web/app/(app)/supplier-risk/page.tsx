import type { Metadata } from "next";
import { SupplierRiskPage } from "@/components/pages/supplier-risk";

export const metadata: Metadata = { title: "Supplier risk" };

export default function Page() {
  return <SupplierRiskPage />;
}