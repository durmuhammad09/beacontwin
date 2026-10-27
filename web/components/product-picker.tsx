"use client";

import { useQuery } from "@tanstack/react-query";
import { useId, useMemo, useState } from "react";
import { Input, Select } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { get } from "@/lib/api/client";

export interface ProductOption {
  id: number;
  product_code: string;
  name: string;
}

export function useProducts() {
  return useQuery({
    queryKey: ["products", "options"],
    queryFn: async () => {
      const all: ProductOption[] = [];
      for (let offset = 0; offset < 50_000; offset += 5000) {
        const page = await get<ProductOption[]>("/products", { limit: 5000, offset });
        all.push(...page.map((p) => ({ id: p.id, product_code: p.product_code, name: p.name })));
        if (page.length < 5000) break;
      }
      return all;
    },
    staleTime: 60_000,
  });
}

/** A searchable product dropdown (type to narrow the list, then pick). */
export function ProductPicker({ value, onChange, products, label = "Product" }: { value: number | null; onChange: (id: number | null) => void; products: ProductOption[]; label?: string }) {
  const selectId = useId();
  const searchId = useId();
  const [needle, setNeedle] = useState("");

  const visible = useMemo(() => {
    const n = needle.trim().toLowerCase();
    const list = n ? products.filter((p) => p.product_code.toLowerCase().includes(n) || p.name.toLowerCase().includes(n)) : products;
    const picked = products.find((p) => p.id === value);
    return picked && !list.includes(picked) ? [picked, ...list] : list;
  }, [products, needle, value]);

  return (
    <div className="grid gap-3 sm:grid-cols-[minmax(0,14rem)_minmax(0,1fr)]">
      <div className="space-y-1.5">
        <Label htmlFor={searchId}>Find {label.toLowerCase()}</Label>
        <Input id={searchId} type="search" placeholder="Code or name" value={needle} onChange={(e) => setNeedle(e.target.value)} />
      </div>
      <div className="space-y-1.5">
        <Label htmlFor={selectId}>{label}</Label>
        <Select id={selectId} value={value ?? ""} onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)}>
          <option value="">Select a {label.toLowerCase()}...</option>
          {visible.map((p) => (
            <option key={p.id} value={p.id}>
              {p.product_code} - {p.name}
            </option>
          ))}
        </Select>
        {needle && <p className="text-xs text-muted-foreground">{visible.length} match(es)</p>}
      </div>
    </div>
  );
}