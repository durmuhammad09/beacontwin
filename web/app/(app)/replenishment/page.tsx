import type { Metadata } from "next";
import { ReplenishmentPage } from "@/components/pages/replenishment";

export const metadata: Metadata = { title: "Replenishment" };

export default function Page() {
  return <ReplenishmentPage />;
}