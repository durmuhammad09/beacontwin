"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Menu } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { PageSkeleton } from "@/components/states";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError } from "@/lib/api/errors";
import { authRequest, setSessionExpiredHandler } from "@/lib/api/client";
import { UserProvider, type User } from "@/lib/auth/user";
import { navFor } from "@/lib/nav";
import { GlobalFilters } from "./global-filters";
import { BillingNotice } from "./notices";
import { Brand, SidebarNav } from "./sidebar";
import { ThemeToggle } from "./theme-toggle";
import { UserMenu } from "./user-menu";

function loginUrl(pathname: string): string {
  return pathname && pathname !== "/" ? `/login?next=${encodeURIComponent(pathname)}` : "/login";
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const queryClient = useQueryClient();
  const [menuOpen, setMenuOpen] = useState(false);
  const [signingOut, setSigningOut] = useState(false);

  const me = useQuery({
    queryKey: ["me"],
    queryFn: async () => (await authRequest<{ user: User }>("/me", undefined, "GET")).user,
    staleTime: 5 * 60_000,
    retry: (count, error) => !(error instanceof ApiError && error.status === 401) && count < 2,
  });

  const toLogin = useCallback(() => {
    queryClient.clear();
    router.replace(loginUrl(pathname));
  }, [queryClient, router, pathname]);

  useEffect(() => {
    setSessionExpiredHandler(toLogin);
    return () => setSessionExpiredHandler(null);
  }, [toLogin]);

  useEffect(() => {
    if (me.error instanceof ApiError && me.error.status === 401) toLogin();
  }, [me.error, toLogin]);

  const logout = async () => {
    setSigningOut(true);
    try {
      await authRequest("/logout");
    } catch {
      // The cookies are cleared server-side even when the API call fails; leave either way.
    }
    queryClient.clear();
    router.replace("/login");
  };

  if (me.isError && !(me.error instanceof ApiError && me.error.status === 401)) {
    return (
      <div className="flex min-h-screen items-center justify-center p-6">
        <div role="alert" className="max-w-md space-y-3 text-center">
          <h1 className="text-lg font-semibold">We could not load your account</h1>
          <p className="text-sm text-muted-foreground">The service may be temporarily unavailable.</p>
          <Button onClick={() => me.refetch()}>Try again</Button>
        </div>
      </div>
    );
  }

  if (!me.data) {
    return (
      <div className="min-h-screen p-6" aria-busy="true" aria-live="polite">
        <span className="sr-only">Loading your workspace...</span>
        <Skeleton className="mb-4 h-10 w-64" />
        <Skeleton className="h-64 w-full" />
      </div>
    );
  }

  const user = me.data;
  const item = navFor(pathname);

  return (
    <UserProvider value={user}>
      <a href="#main" className="sr-only z-[100] rounded bg-primary px-3 py-2 text-primary-foreground focus:not-sr-only focus:fixed focus:left-2 focus:top-2">
        Skip to main content
      </a>
      <div className="flex min-h-screen bg-background">
        <aside className="sticky top-0 hidden h-screen w-64 shrink-0 flex-col border-r bg-sidebar lg:flex">
          <Brand />
          <Suspense fallback={null}>
            <SidebarNav role={user.role} />
          </Suspense>
        </aside>

        <div className="flex min-w-0 flex-1 flex-col">
          <header className="sticky top-0 z-30 flex h-16 items-center gap-2 border-b bg-card/90 px-4 backdrop-blur lg:px-8">
            <Button variant="ghost" size="icon" className="lg:hidden" onClick={() => setMenuOpen(true)} aria-label="Open navigation menu">
              <Menu aria-hidden="true" />
            </Button>
            <p className="truncate text-sm font-semibold text-muted-foreground">
              <span className="hidden lg:inline">{item?.group ? `${item.group} / ` : ""}</span>
              <span className="text-foreground">{item?.label ?? "BeaconTwin"}</span>
            </p>
            <div className="ml-auto flex items-center gap-1.5">
              <ThemeToggle />
              <UserMenu onLogout={logout} busy={signingOut} />
            </div>
          </header>

          <BillingNotice />

          <Suspense fallback={null}>
            <GlobalFilters item={item} />
          </Suspense>

          <main id="main" tabIndex={-1} className="mx-auto w-full max-w-[1400px] flex-1 p-4 outline-none sm:p-6 lg:p-8">
            <Suspense fallback={<PageSkeleton />}>{children}</Suspense>
          </main>
        </div>
      </div>

      <Dialog open={menuOpen} onOpenChange={setMenuOpen}>
        <DialogContent side="left" className="flex flex-col bg-sidebar">
          <DialogTitle className="sr-only">Navigation</DialogTitle>
          <DialogDescription className="sr-only">Pages of the application</DialogDescription>
          <Brand />
          <Suspense fallback={null}>
            <SidebarNav role={user.role} onNavigate={() => setMenuOpen(false)} />
          </Suspense>
        </DialogContent>
      </Dialog>
    </UserProvider>
  );
}