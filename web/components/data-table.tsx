"use client";

import { ArrowDown, ArrowUp, ChevronsUpDown } from "lucide-react";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { cn } from "@/lib/utils";

export interface Column<T> {
  key: string;
  header: string;
  cell: (row: T) => React.ReactNode;
  /** Makes the column sortable; return a number or string. */
  sort?: (row: T) => number | string | null | undefined;
  align?: "left" | "right";
  className?: string;
}

interface Props<T> {
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T, index: number) => string | number;
  /** Accessible name of the table. */
  caption: string;
  pageSize?: number;
  emptyMessage?: string;
  maxHeightClass?: string;
}

export function DataTable<T>({ columns, rows, rowKey, caption, pageSize = 25, emptyMessage = "Nothing to show.", maxHeightClass }: Props<T>) {
  const [sortKey, setSortKey] = useState<string | null>(null);
  const [dir, setDir] = useState<"asc" | "desc">("asc");
  const [page, setPage] = useState(0);

  const sorted = useMemo(() => {
    const column = columns.find((c) => c.key === sortKey);
    if (!column?.sort) return rows;
    const pick = column.sort;
    const factor = dir === "asc" ? 1 : -1;
    return [...rows].sort((a, b) => {
      const x = pick(a);
      const y = pick(b);
      if (x === y) return 0;
      if (x === null || x === undefined) return 1; // empty values last either way
      if (y === null || y === undefined) return -1;
      return (x < y ? -1 : 1) * factor;
    });
  }, [rows, columns, sortKey, dir]);

  const pages = Math.max(1, Math.ceil(sorted.length / pageSize));
  const current = Math.min(page, pages - 1);
  const visible = sorted.slice(current * pageSize, (current + 1) * pageSize);

  const toggle = (key: string) => {
    if (sortKey === key) setDir((d) => (d === "asc" ? "desc" : "asc"));
    else {
      setSortKey(key);
      setDir("asc");
    }
    setPage(0);
  };

  return (
    <div>
      <div className={cn("overflow-auto rounded-md border", maxHeightClass)} tabIndex={0} role="region" aria-label={`${caption} (scrollable)`}>
        <Table>
          <caption className="sr-only">{caption}</caption>
          <TableHeader className="sticky top-0 bg-card">
            <TableRow className="hover:bg-transparent">
              {columns.map((c) => {
                const active = sortKey === c.key;
                return (
                  <TableHead
                    key={c.key}
                    className={cn(c.align === "right" && "text-right", c.className)}
                    aria-sort={active ? (dir === "asc" ? "ascending" : "descending") : c.sort ? "none" : undefined}
                  >
                    {c.sort ? (
                      <button type="button" onClick={() => toggle(c.key)} className={cn("inline-flex items-center gap-1 uppercase tracking-wide hover:text-foreground", c.align === "right" && "flex-row-reverse")}>
                        {c.header}
                        {active ? dir === "asc" ? <ArrowUp className="size-3" aria-hidden="true" /> : <ArrowDown className="size-3" aria-hidden="true" /> : <ChevronsUpDown className="size-3 opacity-60" aria-hidden="true" />}
                      </button>
                    ) : (
                      c.header
                    )}
                  </TableHead>
                );
              })}
            </TableRow>
          </TableHeader>
          <TableBody>
            {visible.length === 0 ? (
              <TableRow className="hover:bg-transparent">
                <TableCell colSpan={columns.length} className="py-8 text-center text-muted-foreground">
                  {emptyMessage}
                </TableCell>
              </TableRow>
            ) : (
              visible.map((row, i) => (
                <TableRow key={rowKey(row, current * pageSize + i)}>
                  {columns.map((c) => (
                    <TableCell key={c.key} className={cn(c.align === "right" && "text-right tabular-nums", c.className)}>
                      {c.cell(row)}
                    </TableCell>
                  ))}
                </TableRow>
              ))
            )}
          </TableBody>
        </Table>
      </div>
      {sorted.length > pageSize && (
        <div className="mt-2 flex items-center justify-between text-sm">
          <p aria-live="polite">
            Page {current + 1} of {pages} ({sorted.length.toLocaleString("en-US")} rows)
          </p>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" disabled={current === 0} onClick={() => setPage(current - 1)}>
              Previous
            </Button>
            <Button variant="outline" size="sm" disabled={current >= pages - 1} onClick={() => setPage(current + 1)}>
              Next
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}