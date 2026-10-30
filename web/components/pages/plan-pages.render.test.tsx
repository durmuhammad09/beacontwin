import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const get = vi.fn();
const post = vi.fn();
const getBlob = vi.fn();
vi.mock("@/lib/api/client", () => ({
  get: (...args: unknown[]) => get(...args),
  post: (...args: unknown[]) => post(...args),
  getBlob: (...args: unknown[]) => getBlob(...args),
  put: vi.fn(),
  patch: vi.fn(),
  del: vi.fn(),
}));
let role = "BUYER";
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
vi.mock("@/components/charts/compare-bar-chart", () => ({ CompareBarChart: () => <div>compare chart</div> }));

import { PurchasingPage } from "./purchasing";
import { ScenariosPage } from "./scenarios";

function setup(ui: React.ReactElement) {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  getBlob.mockReset();
  role = "BUYER";
});

const order = (id: number, status: string) => ({
  id, product_id: 1, supplier_id: 2, location_id: null, quantity: "100", unit_cost: "2.5", currency: "USD", order_date: "2026-01-01", expected_date: "2026-01-10",
  status, received_at: null, created_at: "2026-01-01T00:00:00Z", quantity_received: "0", proposed_at: null,
});

describe("PurchasingPage", () => {
  function mockPo() {
    get.mockImplementation((path: string) => {
      if (path === "/purchase-orders") return Promise.resolve([order(11, "DRAFT"), order(12, "PENDING_APPROVAL")]);
      if (path === "/purchase-orders/11") return Promise.resolve(order(11, "DRAFT"));
      if (path === "/purchase-orders/12") return Promise.resolve(order(12, "PENDING_APPROVAL"));
      if (path.endsWith("/events")) return Promise.resolve([]);
      if (path === "/products") return Promise.resolve([{ id: 1, product_code: "P1", name: "Milk" }]);
      if (path === "/suppliers") return Promise.resolve([{ id: 2, name: "Acme" }]);
      if (path === "/purchase-orders/approval-rules") return Promise.resolve([]);
      if (path === "/purchase-orders/approval-settings") return Promise.resolve({ segregation_of_duties: true });
      if (path === "/supplier-contacts") return Promise.resolve([]);
      return Promise.reject(new Error(`unexpected ${path}`));
    });
  }

  it("lets a buyer create drafts and submit a draft, but not approve", async () => {
    mockPo();
    post.mockResolvedValue(order(11, "PENDING_APPROVAL"));
    const user = userEvent.setup();
    setup(<PurchasingPage />);
    expect(await screen.findByRole("button", { name: /Create drafts from replenishment/ })).toBeEnabled();
    await user.click(await screen.findByRole("button", { name: "Open purchase order 11" }));
    await user.click(await screen.findByRole("button", { name: "Submit for approval" }));
    await waitFor(() => expect(post).toHaveBeenCalledWith("/purchase-orders/11/submit", {}));
    expect(screen.queryByRole("tab", { name: "Supplier contacts" })).not.toBeInTheDocument();
  });

  it("does not offer approve to a buyer on a pending order", async () => {
    mockPo();
    const user = userEvent.setup();
    setup(<PurchasingPage />);
    await user.click(await screen.findByRole("button", { name: "Open purchase order 12" }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText(/Purchase order #12/);
    expect(within(dialog).queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Cancel order" })).toBeInTheDocument();
  });

  it("is read-only for a viewer", async () => {
    role = "VIEWER";
    mockPo();
    const user = userEvent.setup();
    setup(<PurchasingPage />);
    await screen.findByRole("tab", { name: "Purchase orders" });
    expect(screen.queryByRole("button", { name: /Create drafts/ })).not.toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "Open purchase order 11" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText(/read-only access/)).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "Submit for approval" })).not.toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Download PDF" })).toBeInTheDocument();
  });

  it("lets an admin approve and see supplier contacts", async () => {
    role = "ADMIN";
    mockPo();
    post.mockResolvedValue(order(12, "APPROVED"));
    const user = userEvent.setup();
    setup(<PurchasingPage />);
    expect(await screen.findByRole("tab", { name: "Supplier contacts" })).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "Open purchase order 12" }));
    await user.click(await screen.findByRole("button", { name: "Approve" }));
    await waitFor(() => expect(post).toHaveBeenCalledWith("/purchase-orders/12/approve", {}));
  });

  it("shows an error with retry when orders fail to load", async () => {
    get.mockImplementation((path: string) => (path === "/purchase-orders" ? Promise.reject(new Error("boom")) : Promise.resolve([])));
    setup(<PurchasingPage />);
    expect(await screen.findByText("This could not be loaded")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});

describe("ScenariosPage", () => {
  const scenario = (id: number, status: string, extra: Record<string, unknown> = {}) => ({
    id, name: `Scenario ${id}`, description: null, created_by: 7, scope: "NETWORK", product_id: null, location_id: null, supplier_id: null, kind: "SIMULATION",
    parameters: {}, status, progress: 40, processed_items: 4, total_items: 10, attempts: 1, error: null, visibility: "PRIVATE", created_at: "2026-01-01T00:00:00Z",
    updated_at: null, queued_at: null, started_at: null, finished_at: null, metrics: null, ...extra,
  });

  it("shows an empty state with a next step", async () => {
    get.mockResolvedValue([]);
    setup(<ScenariosPage />);
    expect(await screen.findByText("No scenarios yet")).toBeInTheDocument();
    expect(screen.getByText(/Use New scenario above/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New scenario" })).toBeInTheDocument();
  });

  it("hides creation from a viewer", async () => {
    role = "VIEWER";
    get.mockResolvedValue([]);
    setup(<ScenariosPage />);
    expect(await screen.findByText("No scenarios yet")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New scenario" })).not.toBeInTheDocument();
    expect(screen.getByText(/can view and compare/)).toBeInTheDocument();
  });

  it("polls while a run is pending and stops once it has finished", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let status = "RUNNING";
      get.mockImplementation((path: string) => {
        if (path === "/scenarios") return Promise.resolve([scenario(5, status)]);
        if (path === "/scenarios/5") return Promise.resolve(scenario(5, status));
        return Promise.reject(new Error(`unexpected ${path}`));
      });
      setup(<ScenariosPage />);
      expect(await screen.findByText(/1 scenario\(s\) are running/)).toBeInTheDocument();
      const listCalls = () => get.mock.calls.filter(([p]) => p === "/scenarios").length;
      const first = listCalls();
      await vi.advanceTimersByTimeAsync(3100);
      await waitFor(() => expect(listCalls()).toBeGreaterThan(first));

      status = "SUCCEEDED";
      await vi.advanceTimersByTimeAsync(3100);
      expect(await screen.findByText("1 scenario(s).")).toBeInTheDocument();
      const settled = listCalls();
      await vi.advanceTimersByTimeAsync(10_000);
      expect(listCalls()).toBe(settled);
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows live progress text for a running scenario", async () => {
    get.mockImplementation((path: string) => Promise.resolve(path === "/scenarios" ? [scenario(5, "RUNNING")] : scenario(5, "RUNNING")));
    const user = userEvent.setup();
    setup(<ScenariosPage />);
    await user.click(await screen.findByRole("button", { name: "Open scenario Scenario 5" }));
    expect(await screen.findByText("Running: 40% (4 of 10 products).")).toBeInTheDocument();
    expect(screen.getAllByRole("progressbar").length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Cancel run" })).toBeInTheDocument();
  });
});
