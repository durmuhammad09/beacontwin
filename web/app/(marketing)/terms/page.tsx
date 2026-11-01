import type { Metadata } from "next";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { LegalDocument } from "@/lib/markdown";

export const metadata: Metadata = {
  title: { absolute: "BeaconTwin Terms of Service" },
  description:
    "The terms for using BeaconTwin: accounts, plans and fees, your data, acceptable use, liability and governing law.",
};

// The Markdown lives in web/content/legal (a copy of docs/legal, kept equal by a test) because the Docker image only
// contains web/. The literal path lets Next's file tracing include it in the standalone output.
export default async function Page() {
  const source = await readFile(path.join(process.cwd(), "content", "legal", "terms-of-service.md"), "utf8");
  return <LegalDocument title="Terms of Service" source={source} />;
}
