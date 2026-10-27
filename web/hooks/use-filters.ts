"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useMemo } from "react";
import { parseFilters, toSearchParams, type Filters } from "@/lib/filters";

/** The global location / date filters, kept in the URL search params. */
export function useFilters() {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const key = params.toString();

  const filters = useMemo(() => parseFilters(new URLSearchParams(key)), [key]);

  const setFilters = useCallback(
    (next: Partial<Filters>) => {
      const merged = toSearchParams(next, new URLSearchParams(key)).toString();
      router.replace(merged ? `${pathname}?${merged}` : pathname, { scroll: false });
    },
    [key, pathname, router],
  );

  return { filters, setFilters };
}