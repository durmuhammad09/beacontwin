import type { Metadata } from "next";
import { InventoryRiskPage } from "@/components/pages/inventory-risk";

export const metadata: Metadata = { title: "Inventory risk" };

export default function Page() {
  return <InventoryRiskPage />;
}