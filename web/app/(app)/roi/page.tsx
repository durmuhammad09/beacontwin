import type { Metadata } from "next";
import { RoiPage } from "@/components/pages/roi";

export const metadata: Metadata = { title: "Executive ROI" };

export default function Page() {
  return <RoiPage />;
}
