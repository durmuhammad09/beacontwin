import type { Metadata } from "next";
import { SimulatorPage } from "@/components/pages/simulator";

export const metadata: Metadata = { title: "Simulator" };

export default function Page() {
  return <SimulatorPage />;
}