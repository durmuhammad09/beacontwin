import type { Metadata } from "next";
import { ForecastAccuracyPage } from "@/components/pages/forecast-accuracy";

export const metadata: Metadata = { title: "Forecast Accuracy" };

export default function Page() {
  return <ForecastAccuracyPage />;
}
