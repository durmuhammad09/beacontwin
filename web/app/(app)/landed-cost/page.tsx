import type { Metadata } from "next";
import { LandedCostPage } from "@/components/pages/landed-cost";

export const metadata: Metadata = { title: "Landed Cost & Tariffs" };

export default function Page() {
  return <LandedCostPage />;
}
