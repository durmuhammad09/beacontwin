import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import writeXlsxFile from "write-excel-file/browser";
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
vi.mock("@/lib/auth/user", () => ({ usePermissions: () => ({ canAdmin: true, canOwn: true, canPurchase: true, canWrite: true }) }));

import { DataManagementPage, defaultSheet } from "./data-management";
import { IMPORT_KINDS } from "@/lib/imports";

function setup() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <DataManagementPage />
    </QueryClientProvider>,
  );
}

async function xlsx(sheets: Array<{ sheet: string; data: Array<Array<string | number | null>> }>, name = "data.xlsx") {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  return new File([await writeXlsxFile(sheets as any).toBlob()], name);
}

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  get.mockResolvedValue([]);
});

describe("defaultSheet", () => {
  it("prefers the sheet named like the import kind", () => {
    const stock = IMPORT_KINDS.find((k) => k.id === "stock")!;
    expect(defaultSheet(stock, ["Instructions", "Suppliers", "Stock"])).toBe("Stock");
    expect(defaultSheet(IMPORT_KINDS[0]!, ["Instructions", "Other"])).toBe("Instructions");
  });
});

describe("Data management import", () => {
  it("accepts CSV and Excel files", () => {
    setup();
    const input = screen.getByLabelText("CSV or Excel file");
    expect(input).toHaveAttribute("accept", expect.stringContaining(".xlsx"));
    expect(input).toHaveAttribute("accept", expect.stringContaining(".csv"));
  });

  it("imports a CSV as before", async () => {
    post.mockResolvedValue({ created: 1, updated: 0 });
    const user = userEvent.setup();
    setup();
    await user.upload(screen.getByLabelText("CSV or Excel file"), new File(["Supplier Name,Lead Time,Reliability\nAcme,5,95%\n"], "s.csv", { type: "text/csv" }));
    await user.click(await screen.findByRole("button", { name: /^Import 1 suppliers/ }));
    await waitFor(() => expect(post).toHaveBeenCalledWith("/suppliers/bulk", { items: [{ name: "Acme", lead_time: 5, reliability: 0.95 }], update_existing: true }));
  });

  it("picks the sheet that matches the import type and lets the user change it", async () => {
    post.mockResolvedValue({ created: 1, updated: 0 });
    const user = userEvent.setup();
    setup();
    const file = await xlsx([
      { sheet: "Instructions", data: [["Read me"], ["hello"]] },
      { sheet: "Locations", data: [["Location Code", "Location Name"], ["KHI", "Karachi"]] },
      { sheet: "Suppliers", data: [["Supplier Name", "Lead Time (days)", "On-time Delivery %"], ["Acme", 4, 97]] },
    ]);
    await user.upload(screen.getByLabelText("CSV or Excel file"), file);

    const picker = await screen.findByLabelText("Sheet");
    await waitFor(() => expect(picker).toHaveValue("Suppliers"));
    await user.click(await screen.findByRole("button", { name: /^Import 1 suppliers/ }));
    await waitFor(() => expect(post).toHaveBeenCalledWith("/suppliers/bulk", { items: [{ name: "Acme", lead_time: 4, reliability: 0.97 }], update_existing: true }));

    await user.selectOptions(picker, "Locations");
    expect(await screen.findByText(/Required columns are missing/)).toBeInTheDocument();
  });

  it("shows a clear message for a file that is not a workbook", async () => {
    const user = userEvent.setup();
    setup();
    await user.upload(screen.getByLabelText("CSV or Excel file"), new File(["nope"], "broken.xlsx"));
    expect(await screen.findByText(/could not be read as an Excel workbook/)).toBeInTheDocument();
  });
});
