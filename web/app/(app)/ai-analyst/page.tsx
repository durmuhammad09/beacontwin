import type { Metadata } from "next";
import { AiAnalystPage } from "@/components/pages/ai-analyst";

export const metadata: Metadata = { title: "AI analyst" };

export default function Page() {
  return <AiAnalystPage />;
}