import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { DataTable, type Column } from "./data-table";

interface Row { id: number; name: string; qty: number | null }
const rows: Row[] = [
  { id: 1, name: "Bolt", qty: 30 },
  { id: 2, name: "Nut", qty: null },
  { id: 3, name: "Axle", qty: 5 },
];
const columns: Column<Row>[] = [
  { key: "name", header: "Name", cell: (r) => r.name, sort: (r) => r.name },
  { key: "qty", header: "Qty", align: "right", cell: (r) => r.qty ?? "-", sort: (r) => r.qty },
];

const names = () => screen.getAllByRole("row").slice(1).map((r) => within(r).getAllByRole("cell")[0]?.textContent);

describe("DataTable", () => {
  it("has an accessible name and column headers", () => {
    render(<DataTable caption="Parts" columns={columns} rows={rows} rowKey={(r) => r.id} />);
    expect(screen.getByRole("table", { name: "Parts" })).toBeInTheDocument();
    expect(screen.getAllByRole("columnheader")).toHaveLength(2);
  });

  it("sorts by a column and announces it with aria-sort", async () => {
    const user = userEvent.setup();
    render(<DataTable caption="Parts" columns={columns} rows={rows} rowKey={(r) => r.id} />);
    await user.click(screen.getByRole("button", { name: /Name/ }));
    expect(names()).toEqual(["Axle", "Bolt", "Nut"]);
    expect(screen.getByRole("columnheader", { name: /Name/ })).toHaveAttribute("aria-sort", "ascending");
    await user.click(screen.getByRole("button", { name: /Name/ }));
    expect(names()).toEqual(["Nut", "Bolt", "Axle"]);
  });

  it("keeps empty values last in either direction", async () => {
    const user = userEvent.setup();
    render(<DataTable caption="Parts" columns={columns} rows={rows} rowKey={(r) => r.id} />);
    await user.click(screen.getByRole("button", { name: /Qty/ }));
    expect(names()).toEqual(["Axle", "Bolt", "Nut"]);
    await user.click(screen.getByRole("button", { name: /Qty/ }));
    expect(names()).toEqual(["Bolt", "Axle", "Nut"]);
  });

  it("shows an empty message and paginates long lists", async () => {
    const user = userEvent.setup();
    const { rerender } = render(<DataTable caption="Parts" columns={columns} rows={[]} rowKey={(r) => r.id} emptyMessage="No parts." />);
    expect(screen.getByText("No parts.")).toBeInTheDocument();

    const many = Array.from({ length: 30 }, (_, i) => ({ id: i, name: `Part ${i}`, qty: i }));
    rerender(<DataTable caption="Parts" columns={columns} rows={many} rowKey={(r) => r.id} pageSize={10} />);
    expect(screen.getByText(/Page 1 of 3/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByText(/Page 2 of 3/)).toBeInTheDocument();
  });
});