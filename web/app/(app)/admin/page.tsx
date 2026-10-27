import type { Metadata } from "next";
import { AdministrationPage } from "@/components/pages/administration";

export const metadata: Metadata = { title: "Administration" };

export default function Page() {
  return <AdministrationPage />;
}