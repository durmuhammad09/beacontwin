import type { Metadata } from "next";
import { ScenariosPage } from "@/components/pages/scenarios";

export const metadata: Metadata = { title: "Scenarios" };

export default function Page() {
  return <ScenariosPage />;
}
