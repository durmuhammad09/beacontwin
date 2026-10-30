import { expect, test, type Page } from "@playwright/test";
import { NAV_ITEMS } from "../lib/nav";

const EMAIL = process.env.E2E_EMAIL ?? "";
const PASSWORD = process.env.E2E_PASSWORD ?? "";

/** Collects browser errors (script errors, failed CSP checks, console errors) while a test runs. */
function watchErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(`pageerror: ${error.message}`));
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(`console: ${message.text()}`);
  });
  return errors;
}

test.describe("public pages", () => {
  test("home page renders with a nonce CSP and no browser errors", async ({ page }) => {
    const errors = watchErrors(page);
    const response = await page.goto("/");
    expect(response?.headers()["content-security-policy"]).toMatch(/script-src 'self' 'nonce-[^']+' 'strict-dynamic'/);
    await expect(page.getByRole("heading", { level: 1 })).toContainText("supply chain");
    await expect(page.getByRole("link", { name: /Start free trial/ }).first()).toBeVisible();
    await expect(page.locator("html")).toHaveClass(/light/);
    expect(errors).toEqual([]);
  });

  test("sign-up enables its button only for a valid password", async ({ page }) => {
    await page.goto("/signup");
    await page.getByLabel("Company name").fill("Example Co");
    await page.getByLabel("Work email").fill("owner@example.com");
    await page.getByLabel("Password").fill("short");
    await expect(page.getByRole("button", { name: /Create my workspace/ })).toBeDisabled();
    await page.getByLabel("Password").fill("long-enough-pw-1");
    await expect(page.getByRole("button", { name: /Create my workspace/ })).toBeEnabled();
  });

  test("the app sends signed-out visitors to sign in", async ({ page }) => {
    await page.goto("/inventory-risk");
    await expect(page).toHaveURL(/\/login\?next=%2Finventory-risk/);
  });
});

test.describe("signed-in app", () => {
  test.skip(!EMAIL || !PASSWORD, "Set E2E_EMAIL and E2E_PASSWORD to run the signed-in tests.");

  test.beforeEach(async ({ page }) => {
    await page.goto("/login");
    await page.getByLabel("Email").fill(EMAIL);
    await page.getByLabel("Password").fill(PASSWORD);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page).toHaveURL(/\/overview/);
  });

  for (const item of NAV_ITEMS) {
    test(`${item.label} (${item.href}) loads without errors`, async ({ page }, testInfo) => {
      const errors = watchErrors(page);
      await page.goto(item.href);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await page.waitForLoadState("networkidle");
      await expect(page.getByText(/This could not be loaded|You do not have access|Something went wrong/)).toHaveCount(0);
      await expect(page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: item.label, exact: true })).toHaveAttribute("aria-current", "page");
      await page.screenshot({ path: testInfo.outputPath(`${item.href.slice(1)}.png`), fullPage: true });
      expect(errors).toEqual([]);
    });
  }

  test("signing out ends the session", async ({ page }) => {
    await page.getByRole("button", { name: /Account menu/ }).click();
    await page.getByRole("menuitem", { name: "Sign out" }).click();
    await expect(page).toHaveURL(/\/login/);
    await page.goto("/overview");
    await expect(page).toHaveURL(/\/login/);
  });
});
