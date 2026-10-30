import type { Metadata } from "next";
import { BillOfMaterialsPage } from "@/components/pages/bill-of-materials";

export const metadata: Metadata = { title: "Bill of Materials" };

export default function Page() {
  return <BillOfMaterialsPage />;
}
