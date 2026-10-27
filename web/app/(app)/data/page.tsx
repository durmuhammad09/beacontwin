import type { Metadata } from "next";
import { DataManagementPage } from "@/components/pages/data-management";

export const metadata: Metadata = { title: "Data management" };

export default function Page() {
  return <DataManagementPage />;
}