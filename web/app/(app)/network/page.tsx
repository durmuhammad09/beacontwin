import type { Metadata } from "next";
import { NetworkPage } from "@/components/pages/network";

export const metadata: Metadata = { title: "Supply network" };

export default function Page() {
  return <NetworkPage />;
}
