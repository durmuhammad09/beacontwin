import type { Metadata } from "next";
import { AlternativeSuppliersPage } from "@/components/pages/alternative-suppliers";

export const metadata: Metadata = { title: "Alternative suppliers" };

export default function Page() {
  return <AlternativeSuppliersPage />;
}