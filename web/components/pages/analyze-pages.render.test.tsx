import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";

const get = vi.fn();
const post = vi.fn();
const put = vi.fn();
const patch = vi.fn();
const del = vi.fn();
const getBlob = vi.fn();
vi.mock("@/lib/api/client", () => ({
  get: (...args: unknown[]) => get(...args),
  post: (...args: unknown[]) => post(...args),
  put: (...args: unknown[]) => put(...args),
  patch: (...args: unknown[]) => patch(...args),
  del: (...args: unknown[]) => del(...args),
  getBlob: (...args: unknown[]) => getBlob(...args),
}));
let role = "ADMIN";
vi.mock("@/lib/auth/user", () => {
  const perms = () => {
    const canOwn = role === "OWNER";
    const canAdmin = canOwn || role === "ADMIN";
    const canPurchase = canAdmin || role === "BUYER";
    return { canOwn, canAdmin, canPurchase, canWrite: canPurchase };
  };
  return { usePermissions: perms, useUser: () => ({ id: 7, role }) };
});
vi.mock("@/hooks/use-filters", () => ({ useFilters: () => ({ filters: { locationId: null }, setFilters: vi.fn() }) }));
vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams() }));
vi.mock("@/components/charts/roi-trend-chart", () => ({ RoiTrendChart: () => <div>roi chart</div> }));
vi.mock("@/components/charts/series-bar-chart", () => ({ SeriesBarChart: ({ title }: { title: string }) => <div>chart: {title}</div> }));
vi.mock("@/components/charts/cost-emissions-scatter", () => ({ CostEmissionsScatter: () => <div>scatter</div> }));

import { EsgPage } from "./esg";
import { IntegrationsPage } from "./integrations";
import { LandedCostPage } from "./landed-cost";
import { RoiPage } from "./roi";

function setup(ui: React.ReactElement) {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  for (const fn of [get, post, put, patch, del, getBlob]) fn.mockReset();
  role = "ADMIN";
});

// ---------------------------------------------------------------------------------------------------------------------
// Integrations
// ---------------------------------------------------------------------------------------------------------------------

const field = (name: string, label: string, over = {}) => ({ name, label, description: "", required: false, secret: false, ...over });
const csvKind = {
  type: "csv", label: "CSV drop folder", description: "", available: true, unavailable_reason: "", supports_push: false,
  credential_fields: [field("api_key", "API key", { secret: true, required: true })],
  option_fields: [field("folder", "Folder")],
  entities: { products: [field("sku", "SKU", { required: true })] },
};
const integration = {
  id: 5, type: "csv", name: "Main ERP", status: "ACTIVE", settings: {}, credential_fields_set: ["api_key"], credentials_updated_at: null, last_sync_at: null,
  last_run: { id: 1, integration_id: 5, status: "FAILED", trigger: "MANUAL", started_at: "2026-10-01T10:00:00Z", finished_at: null, duration_ms: 1200, counts: {}, errors: [], errors_total: 0 },
};

function mockIntegrations(rows: unknown[] = [integration]) {
  get.mockImplementation((path: string) => {
    if (path === "/integration-types") return Promise.resolve([csvKind]);
    if (path === "/integrations") return Promise.resolve(rows);
    if (path.endsWith("/runs")) return Promise.resolve([]);
    return Promise.reject(new Error(`unexpected ${path}`));
  });
}

describe("IntegrationsPage", () => {
  it("never renders a stored secret and clears typed secrets after saving", async () => {
    mockIntegrations();
    put.mockResolvedValue(integration);
    const user = userEvent.setup();
    setup(<IntegrationsPage />);
    await user.click(await screen.findByRole("tab", { name: "Credentials" }));
    const input = await screen.findByLabelText("API key (set)");
    expect(input).toHaveAttribute("type", "password");
    expect(input).toHaveAttribute("autocomplete", "off");
    expect(input).toHaveValue("");
    await user.type(input, "s3cret-value");
    await user.click(screen.getByRole("button", { name: "Save credentials" }));
    await waitFor(() => expect(put).toHaveBeenCalledWith("/integrations/5/credentials", { credentials: { api_key: "s3cret-value" } })); // pragma: allowlist secret
    await waitFor(() => expect(screen.getByLabelText("API key (set)")).toHaveValue(""));
    expect(await screen.findByText("Credentials saved.")).toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain("s3cret-value");
  });

  it("sends nothing when no credential field was filled in", async () => {
    mockIntegrations();
    const user = userEvent.setup();
    setup(<IntegrationsPage />);
    await user.click(await screen.findByRole("tab", { name: "Credentials" }));
    await user.click(await screen.findByRole("button", { name: "Save credentials" }));
    expect(await screen.findByText("Nothing to save.")).toBeInTheDocument();
    expect(put).not.toHaveBeenCalled();
  });

  it("shows controls to an admin", async () => {
    mockIntegrations();
    setup(<IntegrationsPage />);
    expect(await screen.findByRole("button", { name: "Test connection" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Sync now" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Pause" })).toBeEnabled();
    expect(screen.getByRole("heading", { name: "Add an integration" })).toBeInTheDocument();
  });

  it("is read-only for a viewer", async () => {
    role = "VIEWER";
    mockIntegrations();
    setup(<IntegrationsPage />);
    await screen.findByText("Main ERP");
    expect(screen.queryByRole("button", { name: "Test connection" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Sync now" })).not.toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "Credentials" })).not.toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "Delete" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Add an integration" })).not.toBeInTheDocument();
    expect(screen.getByText(/Only an owner or admin can connect/)).toBeInTheDocument();
  });

  it("explains a 402 plan limit inline", async () => {
    mockIntegrations();
    post.mockRejectedValue(new ApiError(402, "Your plan does not include integrations."));
    const user = userEvent.setup();
    setup(<IntegrationsPage />);
    await user.click(await screen.findByRole("button", { name: "Sync now" }));
    expect(await screen.findByText(/not part of your current plan/)).toBeInTheDocument();
  });

  it("only offers an https Shopify approval link", async () => {
    mockIntegrations([{ ...integration, id: 6, type: "shopify", name: "Shop" }]);
    get.mockImplementation((path: string) => {
      if (path === "/integration-types") return Promise.resolve([{ ...csvKind, type: "shopify", label: "Shopify" }]);
      if (path === "/integrations") return Promise.resolve([{ ...integration, id: 6, type: "shopify", name: "Shop" }]);
      return Promise.resolve([]);
    });
    post.mockResolvedValue({ authorize_url: "http://evil.example/auth", expires_in: 600 });
    const user = userEvent.setup();
    setup(<IntegrationsPage />);
    await user.click(await screen.findByRole("button", { name: "Connect Shopify" }));
    expect(await screen.findByText(/not a secure https link/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Open Shopify/ })).not.toBeInTheDocument();
    post.mockResolvedValue({ authorize_url: "https://shop.myshopify.com/admin/oauth/authorize", expires_in: 600 });
    await user.click(screen.getByRole("button", { name: "Connect Shopify" }));
    const link = await screen.findByRole("link", { name: /Open Shopify/ });
    expect(link).toHaveAttribute("href", "https://shop.myshopify.com/admin/oauth/authorize");
    expect(link).toHaveAttribute("rel", expect.stringContaining("noopener"));
  });

  it("has an empty state with a next step", async () => {
    mockIntegrations([]);
    setup(<IntegrationsPage />);
    expect(await screen.findByText("No integrations yet")).toBeInTheDocument();
    expect(screen.getByText(/Add your first integration below/)).toBeInTheDocument();
  });

  it("shows an error with retry when the list fails", async () => {
    get.mockRejectedValue(new ApiError(500, "Server broke"));
    setup(<IntegrationsPage />);
    expect(await screen.findByText("Server broke")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------------------------------------------------
// ROI
// ---------------------------------------------------------------------------------------------------------------------

const metric = (name: string, value: number | null, over = {}) => ({
  metric: name, title: name, value, unit: "count", currency: null, label: "estimate", method: "Counted from alerts that led to an order.", available: true, note: null, ...over,
});
const roiMonth = (month: string, avoided: number) => ({
  month, currency: "USD", snapshot_days: 28,
  metrics: {
    stockouts_avoided: metric("stockouts_avoided", avoided),
    revenue_protected: metric("revenue_protected", avoided * 1000, { unit: "money", currency: "USD" }),
    working_capital_freed: metric("working_capital_freed", 5000, { unit: "money", currency: "USD", label: "measured" }),
    forecast_accuracy_improvement: metric("forecast_accuracy_improvement", 2.5, { unit: "percentage_points", label: "measured" }),
    stockouts_predicted: metric("stockouts_predicted", 9, { label: "measured" }),
    excess_reduced: metric("excess_reduced", null, { unit: "money", currency: "USD" }),
  },
});
const roiSummary = {
  from: "2026-09", to: "2026-10", currency: "USD", note: "Totals add the monthly counts.",
  baseline: { as_of: "2026-01-05", source: "FIRST_IMPORT", currency: "USD", inventory_value: "100000", excess_value: "20000", forecast_wmape: 0.3 },
  months: [roiMonth("2026-09", 2), roiMonth("2026-10", 5)],
};

describe("RoiPage", () => {
  it("shows an empty state when there are no months", async () => {
    get.mockResolvedValue({ ...roiSummary, months: [] });
    setup(<RoiPage />);
    expect(await screen.findByText("No ROI figures yet")).toBeInTheDocument();
  });

  it("shows figures with their label, method and month-on-month change", async () => {
    role = "BUYER";
    get.mockResolvedValue(roiSummary);
    setup(<RoiPage />);
    const avoided = (await screen.findAllByText("Stockouts avoided")).find((el) => el.tagName === "P") as HTMLElement;
    const card = avoided.closest("div.p-5") as HTMLElement;
    expect(within(card).getByText("5")).toBeInTheDocument();
    expect(within(card).getByText("Estimated")).toBeInTheDocument();
    expect(within(card).getByText("Up 3 vs previous month")).toBeInTheDocument();
    expect(within(card).getByText("Counted from alerts that led to an order.")).toBeInTheDocument();
    expect(screen.getAllByText("USD 5,000")).toHaveLength(2); // revenue protected and working capital freed
    expect(screen.getByText("+2.5 pts")).toBeInTheDocument();
    expect(screen.getByText("n/a")).toBeInTheDocument();
    expect(screen.getByText(/Baseline captured 2026-01-05 \(first import\)/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Download the PDF summary" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Recapture baseline now" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/Email the monthly summary/)).not.toBeInTheDocument();
  });

  it("lets only the owner recapture the baseline, after a confirmation", async () => {
    role = "OWNER";
    get.mockImplementation((path: string) => (path === "/roi/settings" ? Promise.resolve({ monthly_email: true }) : Promise.resolve(roiSummary)));
    post.mockResolvedValue({});
    const user = userEvent.setup();
    setup(<RoiPage />);
    expect(await screen.findByLabelText(/Email the monthly summary/)).toBeChecked();
    await user.click(await screen.findByRole("button", { name: "Recapture baseline now" }));
    expect(post).not.toHaveBeenCalled();
    await user.click(await screen.findByRole("button", { name: "Recapture baseline" }));
    await waitFor(() => expect(post).toHaveBeenCalledWith("/roi/baseline/recapture"));
  });

  it("warns when a month has no snapshots and when there is no baseline", async () => {
    get.mockResolvedValue({ ...roiSummary, baseline: null, months: [{ ...roiMonth("2026-10", 0), snapshot_days: 0 }] });
    setup(<RoiPage />);
    expect(await screen.findByText(/No nightly snapshots exist for this month/)).toBeInTheDocument();
    expect(screen.getByText(/No baseline yet/)).toBeInTheDocument();
  });

  it("shows an error with retry", async () => {
    get.mockRejectedValue(new ApiError(500, "ROI is down"));
    setup(<RoiPage />);
    expect(await screen.findByText("ROI is down")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------------------------------------------------
// Landed cost and ESG
// ---------------------------------------------------------------------------------------------------------------------

describe("LandedCostPage", () => {
  const emptyScenario = {
    base_currency: "EUR", origin_country: "CN", origin_country_name: "China", destination_country: null, duty_basis: "CIF", rows: [], truncated: false, warnings: ["No duty rate is set."],
    summary: { skus_considered: 4, skus_affected: 0, skus_incomplete: 1, skus_without_price: 0, skus_with_cheaper_alternative: 0 },
  };

  it("validates the scenario form before calling the API, then explains an empty result", async () => {
    const user = userEvent.setup();
    setup(<LandedCostPage />);
    await user.click(await screen.findByRole("button", { name: "Run scenario" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/country of origin/);
    expect(post).not.toHaveBeenCalled();
    post.mockResolvedValue(emptyScenario);
    await user.type(screen.getByLabelText("Country of origin"), "cn");
    await user.click(screen.getByRole("button", { name: "Run scenario" }));
    await waitFor(() => expect(post).toHaveBeenCalledWith("/tariff-scenarios/simulate", expect.objectContaining({ origin_country: "CN", increase_percent_points: 25, limit: 200 })));
    expect(await screen.findByText("No SKU is affected")).toBeInTheDocument();
    expect(screen.getByText(/bought from China with a known cost \(1 lack a cost or exchange rate\)/)).toBeInTheDocument();
    expect(screen.getByText("No duty rate is set.")).toBeInTheDocument();
  });

  it("shows the money in the currency the API returned", async () => {
    post.mockResolvedValue({
      ...emptyScenario, warnings: [],
      summary: { skus_considered: 4, skus_affected: 2, skus_incomplete: 0, skus_without_price: 0, skus_with_cheaper_alternative: 1, annual_cost_before: "1000", annual_cost_after: "1250", annual_cost_delta: "250", annual_margin_before: "500", annual_margin_after: "300", annual_margin_delta: "-200", annual_saving_if_switched: "80" },
      rows: [{ product_id: 1, product_code: "SKU-1", product_name: "Motor", supplier_name: "Acme", origin_country: "CN", hs_code: "8501", duty_rate_before: "5", duty_rate_after: "30", landed_before: "10", landed_after: "12.5", delta_per_unit: "2.5", margin_percent_before: 20, margin_percent_after: 8, annual_cost_delta: "250", annual_margin_delta: "-200", flags: [], switch: null }],
    });
    const user = userEvent.setup();
    setup(<LandedCostPage />);
    await user.type(await screen.findByLabelText("Country of origin"), "CN");
    await user.click(screen.getByRole("button", { name: "Run scenario" }));
    expect(await screen.findByText("1,250 EUR")).toBeInTheDocument();
    expect(screen.getByText("+250 EUR vs baseline")).toBeInTheDocument();
    expect(screen.getByText("-200 EUR vs baseline")).toBeInTheDocument();
    expect(screen.getByText(/No alternative supplier is cheaper/)).toBeInTheDocument();
  });

  it("shows an empty landed cost state with a next step, and hides rate editing from a viewer", async () => {
    role = "VIEWER";
    get.mockImplementation((path: string) => {
      if (path === "/landed-cost" || path === "/duty-rates") return Promise.resolve([]);
      if (path === "/settings") return Promise.resolve({ default_destination_country: "US", duty_basis: "CIF", base_currency: "EUR" });
      return Promise.reject(new Error(`unexpected ${path}`));
    });
    const user = userEvent.setup();
    setup(<LandedCostPage />);
    await user.click(await screen.findByRole("tab", { name: "Landed cost" }));
    expect(await screen.findByText("No supplier offers on this date")).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "Duty rates" }));
    expect(await screen.findByText("No duty rates yet")).toBeInTheDocument();
    expect(await screen.findByText(/Destination country: US/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add duty rate" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Import duty rates" })).not.toBeInTheDocument();
  });

  it("lets an admin delete a duty rate only after confirming", async () => {
    get.mockImplementation((path: string) => {
      if (path === "/duty-rates") return Promise.resolve([{ id: 9, hs_code_prefix: "8501", origin_country: "CN", destination_country: "US", rate_percent: "7.5", effective_from: null, effective_to: null, note: null }]);
      if (path === "/settings") return Promise.resolve({ default_destination_country: null, duty_basis: "CIF", base_currency: "EUR" });
      return Promise.resolve([]);
    });
    del.mockResolvedValue(undefined);
    const user = userEvent.setup();
    setup(<LandedCostPage />);
    await user.click(await screen.findByRole("tab", { name: "Duty rates" }));
    await user.click(await screen.findByRole("button", { name: /Delete duty rate 8501 CN to US/ }));
    expect(del).not.toHaveBeenCalled();
    await user.click(await screen.findByRole("button", { name: "Delete rate" }));
    await waitFor(() => expect(del).toHaveBeenCalledWith("/duty-rates/9"));
  });
});

describe("EsgPage", () => {
  it("labels the emissions as an estimate and warns when no factors exist", async () => {
    const totals = { total_tco2e: "0", spend_based_tco2e: "0", transport_tco2e: "0", spend: "0", coverage_spend_percent: null, coverage_transport_percent: null };
    get.mockImplementation((path: string) => {
      if (path === "/emissions") return Promise.resolve({ base_currency: "USD", rows: [], trend: [], totals, data_gaps: [], factors_defined: 0, orders_considered: 0, truncated: false });
      return Promise.resolve([]);
    });
    setup(<EsgPage />);
    expect(await screen.findByText(/No emission factors are entered yet/)).toBeInTheDocument();
    expect(screen.getByText(/Estimate, not an audited figure\./)).toBeInTheDocument();
    expect(screen.getByText("No purchase orders in this period")).toBeInTheDocument();
  });
});
