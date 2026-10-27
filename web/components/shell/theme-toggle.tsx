"use client";

import { Monitor, Moon, Sun } from "lucide-react";
import { useTheme } from "next-themes";
import { useSyncExternalStore } from "react";
import { Button } from "@/components/ui/button";

const ORDER = ["light", "dark", "system"] as const;
const LABEL = { light: "Light", dark: "Dark", system: "System" } as const;

/** Cycles light -> dark -> system. The label always names the CURRENT choice and what a click does. */
export function ThemeToggle() {
  const { theme, setTheme } = useTheme();
  // false while rendering on the server and during hydration, so the icon matches the server HTML.
  const mounted = useSyncExternalStore(
    () => () => undefined,
    () => true,
    () => false,
  );

  const current = (mounted && (ORDER as readonly string[]).includes(theme ?? "") ? theme : "system") as (typeof ORDER)[number];
  const next = ORDER[(ORDER.indexOf(current) + 1) % ORDER.length] as (typeof ORDER)[number];
  const Icon = current === "light" ? Sun : current === "dark" ? Moon : Monitor;

  return (
    <Button variant="ghost" size="icon" onClick={() => setTheme(next)} aria-label={`Theme: ${LABEL[current]}. Switch to ${LABEL[next]}.`} title={`Theme: ${LABEL[current]}`}>
      <Icon aria-hidden="true" />
    </Button>
  );
}