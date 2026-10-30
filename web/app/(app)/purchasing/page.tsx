import type { Metadata } from "next";
import { PurchasingPage } from "@/components/pages/purchasing";

export const metadata: Metadata = { title: "Purchasing" };

export default function Page() {
  return <PurchasingPage />;
}
