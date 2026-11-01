"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ThemeProvider } from "next-themes";
import { usePathname } from "next/navigation";
import { useState } from "react";
import { ApiError } from "@/lib/api/errors";

export function makeQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        refetchOnWindowFocus: false,
        // Client errors (401/402/403/404/422...) will not fix themselves: do not retry them.
        retry: (count, error) => !(error instanceof ApiError && error.status >= 400 && error.status < 500) && count < 2,
      },
    },
  });
}

/** The public website and the sign-in pages always use the light brand look; the app follows the user's choice. */
export function isBrandPage(pathname: string | null): boolean {
  if (pathname === null) return false;
  return (
    ["/", "/pk", "/terms", "/privacy", "/login", "/signup", "/forgot-password", "/reset-password", "/verify-email"].includes(pathname) || pathname.startsWith("/pk/") || pathname.startsWith("/sso/")
  );
}

/** `nonce` is the request's CSP nonce: the theme's inline script needs it to run. */
export function Providers({ children, nonce }: { children: React.ReactNode; nonce?: string }) {
  const [client] = useState(makeQueryClient);
  const pathname = usePathname();
  return (
    <ThemeProvider
      attribute="class"
      defaultTheme="system"
      enableSystem
      disableTransitionOnChange
      forcedTheme={isBrandPage(pathname) ? "light" : undefined}
      nonce={nonce}
    >
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    </ThemeProvider>
  );
}
