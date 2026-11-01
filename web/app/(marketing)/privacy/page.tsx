import type { Metadata } from "next";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { LegalDocument } from "@/lib/markdown";

export const metadata: Metadata = {
  title: { absolute: "BeaconTwin Privacy Policy" },
  description:
    "How BeaconTwin handles personal data: what we collect, why, who we share it with, how long we keep it and your rights.",
};

// The Markdown lives in web/content/legal (a copy of docs/legal, kept equal by a test) because the Docker image only
// contains web/. The literal path lets Next's file tracing include it in the standalone output.
export default async function Page() {
  const source = await readFile(path.join(process.cwd(), "content", "legal", "privacy-policy.md"), "utf8");
  return <LegalDocument title="Privacy Policy" source={source} />;
}
