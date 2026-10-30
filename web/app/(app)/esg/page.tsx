import type { Metadata } from "next";
import { EsgPage } from "@/components/pages/esg";

export const metadata: Metadata = { title: "ESG & Emissions" };

export default function Page() {
  return <EsgPage />;
}
