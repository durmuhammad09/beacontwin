"use client";

import { useQuery } from "@tanstack/react-query";
import { api, unwrap } from "@/lib/api/client";
import type { Location } from "@/lib/api/types";

export function useLocations() {
  return useQuery({
    queryKey: ["locations"],
    queryFn: async () => unwrap<Location[]>(await api.GET("/locations", { params: { query: {} } })),
    staleTime: 5 * 60_000,
  });
}