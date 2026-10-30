import type { Metadata } from "next";
import { SignalsPage } from "@/components/pages/signals";

export const metadata: Metadata = { title: "External signals" };

export default function Page() {
  return <SignalsPage />;
}
