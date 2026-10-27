"use client";

import { CalendarRange, MapPin } from "lucide-react";
import { useId } from "react";
import { Input, Select } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { useFilters } from "@/hooks/use-filters";
import { useLocations } from "@/hooks/use-locations";
import { isoDay } from "@/lib/filters";
import type { NavItem } from "@/lib/nav";

const PRESETS = [
  { label: "30 days", days: 30 },
  { label: "90 days", days: 90 },
  { label: "1 year", days: 365 },
];

export function LocationFilter() {
  const id = useId();
  const { filters, setFilters } = useFilters();
  const locations = useLocations();

  return (
    <div className="flex items-center gap-2">
      <label htmlFor={id} className="flex items-center gap-1 text-sm font-medium">
        <MapPin className="size-4" aria-hidden="true" />
        <span className="sr-only sm:not-sr-only">Location</span>
      </label>
      <Select
        id={id}
        className="h-9 w-64 max-w-full"
        value={filters.locationId ?? ""}
        onChange={(e) => setFilters({ locationId: e.target.value ? Number(e.target.value) : null })}
        aria-busy={locations.isLoading}
      >
        <option value="">All locations (network)</option>
        {(locations.data ?? []).map((loc) => (
          <option key={loc.id} value={loc.id}>
            {loc.code} - {loc.name}
            {loc.is_active ? "" : " (inactive)"}
          </option>
        ))}
      </Select>
    </div>
  );
}

export function DateRangeFilter() {
  const fromId = useId();
  const toId = useId();
  const { filters, setFilters } = useFilters();

  const applyPreset = (days: number) => {
    const to = new Date();
    const from = new Date(to.getTime() - days * 86_400_000);
    setFilters({ from: isoDay(from), to: isoDay(to) });
  };

  return (
    <fieldset className="flex flex-wrap items-center gap-2">
      <legend className="sr-only">Date range</legend>
      <CalendarRange className="size-4" aria-hidden="true" />
      <label htmlFor={fromId} className="sr-only">
        From date
      </label>
      <Input id={fromId} type="date" className="h-9 w-36" value={filters.from ?? ""} max={filters.to ?? undefined} onChange={(e) => setFilters({ from: e.target.value || null })} />
      <span aria-hidden="true">-</span>
      <label htmlFor={toId} className="sr-only">
        To date
      </label>
      <Input id={toId} type="date" className="h-9 w-36" value={filters.to ?? ""} min={filters.from ?? undefined} onChange={(e) => setFilters({ to: e.target.value || null })} />
      <div className="flex gap-1">
        {PRESETS.map((preset) => (
          <Button key={preset.days} size="sm" variant="outline" className="h-9 px-2" onClick={() => applyPreset(preset.days)}>
            {preset.label}
          </Button>
        ))}
        {(filters.from || filters.to) && (
          <Button size="sm" variant="ghost" className="h-9 px-2" onClick={() => setFilters({ from: null, to: null })}>
            Reset
          </Button>
        )}
      </div>
    </fieldset>
  );
}

export function GlobalFilters({ item }: { item: NavItem | undefined }) {
  if (!item || (!item.filters.location && !item.filters.dates)) return null;
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b bg-muted/40 px-4 py-2 lg:px-6" role="group" aria-label="Filters">
      {item.filters.location && <LocationFilter />}
      {item.filters.dates && <DateRangeFilter />}
    </div>
  );
}