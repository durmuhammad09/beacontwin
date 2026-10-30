import { defineConfig, devices } from "@playwright/test";

// Browser tests against a running web app + API with demo data (see README "Browser tests").
// E2E_BASE_URL: the web app (default http://localhost:3000). E2E_EMAIL / E2E_PASSWORD: a signed-in OWNER account.
// E2E_BROWSER_CHANNEL: "msedge" or "chrome" to use an installed browser instead of `npx playwright install chromium`.
export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:3000",
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
  },
  projects: [
    {
      name: "desktop",
      use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 }, channel: process.env.E2E_BROWSER_CHANNEL || undefined },
    },
  ],
});
