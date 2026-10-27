// `npm run check:api`: fails when lib/api/schema.d.ts is not what openapi.json generates (run `npm run gen:api`).
import { readFileSync, rmSync } from "node:fs";

const norm = (text) => text.replace(/\r\n/g, "\n");
const generated = norm(readFileSync(new URL("../.schema.check.d.ts", import.meta.url), "utf8"));
const committed = norm(readFileSync(new URL("../lib/api/schema.d.ts", import.meta.url), "utf8"));
rmSync(new URL("../.schema.check.d.ts", import.meta.url));

if (generated !== committed) {
  console.error("lib/api/schema.d.ts is out of date. Run: npm run gen:api");
  process.exit(1);
}
console.log("lib/api/schema.d.ts is up to date.");