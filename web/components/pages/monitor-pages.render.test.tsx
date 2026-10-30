import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const get = vi.fn();
const post = vi.fn();
vi.mock("@/lib/api/client", () => ({
  get: (...args: unknown[]) => get(...args),
  post: (...args: unknown[]) => post(...args),
  put: vi.fn(),
  patch: vi.fn(),
  del: vi.fn(),
}));
let canAdmin = true;
vi.mock("@/lib/auth/user", () => ({ usePermissions: () => ({ canAdmin, canOwn: canAdmin, canPurchase: canAdmin, canWrite: canAdmin }) }));
// Recharts needs real layout; the chart is not what these tests check.
vi.mock("@/components/charts/trend-chart", () => ({ RiskTrendChart: () => <div>trend chart</div> }));

import { AlertsPage } from "./alerts";
import { SignalsPage } from "./signals";

function setup(ui: React.ReactElement) {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);
}

const alertRow = (id: number, status: string, severity: string, message: string) => ({
  id, status, severity, message, created_at: "2026-01-01T00:00:00Z", last_seen_at: "2026-01-02T00:00:00Z", rule_id: 1, rule_name: "Rule", type: "X", product_code: "P1", location_code: "WH",
});

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  canAdmin = true;
});

describe("AlertsPage", () => {
  function mockAlerts() {
    get.mockImplementation((path: string) => {
      if (path === "/risk-snapshots/summary") return Promise.resolve([]);
      if (path === "/alerts") return Promise.resolve([alertRow(1, "OPEN", "CRITICAL", "Milk runs out in 2 days"), alertRow(2, "ACKNOWLEDGED", "INFO", "Late PO")]);
      if (path === "/alert-rules") return Promise.resolve([]);
      return Promise.reject(new Error(`unexpected ${path}`));
    });
  }

  it("lists alerts and lets an admin acknowledge a selected open alert", async () => {
    mockAlerts();
    post.mockResolvedValue({});
    const user = userEvent.setup();
    setup(<AlertsPage />);
    expect(await screen.findByText("Milk runs out in 2 days")).toBeInTheDocument();
    expect(screen.getByText("No nightly snapshots yet")).toBeInTheDocument();

    const ack = screen.getByRole("button", { name: /^Acknowledge/ });
    expect(ack).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /Select alert 1/ }));
    await user.click(screen.getByRole("button", { name: "Acknowledge (1)" }));
    await waitFor(() => expect(post).toHaveBeenCalledWith("/alerts/1/acknowledge"));
  });

  it("is read-only for a viewer: no selection, no actions, no job button", async () => {
    canAdmin = false;
    mockAlerts();
    setup(<AlertsPage />);
    expect(await screen.findByText("Milk runs out in 2 days")).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: /Select alert/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Acknowledge/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /nightly job/ })).not.toBeInTheDocument();
  });

  it("shows an empty state with a next step when there are no alerts", async () => {
    get.mockImplementation((path: string) => Promise.resolve(path === "/alerts" || path === "/risk-snapshots/summary" ? [] : []));
    setup(<AlertsPage />);
    expect(await screen.findByText("No alerts here")).toBeInTheDocument();
  });

  it("shows an error with retry when alerts fail to load", async () => {
    get.mockImplementation((path: string) => (path === "/alerts" ? Promise.reject(new Error("boom")) : Promise.resolve([])));
    setup(<AlertsPage />);
    expect(await screen.findByText("This could not be loaded")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});

describe("SignalsPage", () => {
  const settings = {
    enabled: true, external_risk_weight: 0.25, weather_radius_km: 50, disaster_radius_km: 150, news_feeds: [], alert_min_severity: "WARNING",
    server_enabled: true, server_providers: ["nws"], attribution: ["Weather data: NWS"], min_name_length: 4, max_news_feeds: 5,
  };
  const events = [
    {
      id: 1, provider: "nws", scope: "GLOBAL", type: "WEATHER", severity: "WARNING", title: "Flood warning", starts_at: "2026-02-01T10:00:00Z", ends_at: "2026-02-03T10:00:00Z",
      source_url: "https://alerts.weather.gov/x", active: true, matches: [{ match_kind: "RADIUS", distance_km: 42.4, supplier_id: 1, location_id: null, node_name: "Acme" }],
    },
    { id: 2, provider: "rss", scope: "COMPANY", type: "NEWS", severity: "INFO", title: "Strike news", starts_at: null, ends_at: null, source_url: "javascript:alert(1)", active: true, matches: [] },
  ];

  function mockSignals() {
    get.mockImplementation((path: string) => {
      if (path === "/signals/settings") return Promise.resolve(settings);
      if (path === "/external-events") return Promise.resolve(events);
      if (path === "/supplier-risk") return Promise.resolve([]);
      return Promise.reject(new Error(`unexpected ${path}`));
    });
  }

  it("lists events, links only https sources, and shows attribution", async () => {
    mockSignals();
    setup(<SignalsPage />);
    const row = (await screen.findByText("Flood warning")).closest("tr");
    expect(row).not.toBeNull();
    if (!row) return;
    expect(within(row).getByText("Acme (42 km)")).toBeInTheDocument();
    expect(within(row).getByRole("link")).toHaveAttribute("href", "https://alerts.weather.gov/x");
    const unsafe = screen.getByText("Strike news").closest("tr");
    expect(unsafe && within(unsafe).queryByRole("link")).toBeNull();
    expect(screen.getByText("Weather data: NWS")).toBeInTheDocument();
  });

  it("offers refresh and settings to admins only", async () => {
    mockSignals();
    setup(<SignalsPage />);
    expect(await screen.findByRole("button", { name: "Refresh now" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Save settings" })).toBeInTheDocument();
  });

  it("hides refresh and settings from a viewer", async () => {
    canAdmin = false;
    mockSignals();
    setup(<SignalsPage />);
    await screen.findByText("Flood warning");
    expect(screen.queryByRole("button", { name: "Refresh now" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save settings" })).not.toBeInTheDocument();
  });
});
