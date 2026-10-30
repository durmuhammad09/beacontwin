import type { Metadata } from "next";
import { ArrowRight } from "lucide-react";
import Link from "next/link";
import { Logo } from "@/components/brand/logo";
import { buttonVariants } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export const metadata: Metadata = { robots: { index: true, follow: true } };

const LINKS = [
  { href: "/#features", label: "Features" },
  { href: "/#how-it-works", label: "How it works" },
  { href: "/#security", label: "Security" },
  { href: "/#pricing", label: "Pricing" },
];

export default function MarketingLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-screen flex-col bg-card text-foreground">
      <a href="#main" className="sr-only z-[100] rounded bg-primary px-3 py-2 text-primary-foreground focus:not-sr-only focus:fixed focus:left-2 focus:top-2">
        Skip to main content
      </a>
      <header className="sticky top-0 z-40 border-b bg-card/90 backdrop-blur">
        <nav aria-label="Main" className="mx-auto flex max-w-[1200px] items-center gap-6 px-4 py-3.5 sm:px-6">
          <Link href="/" className="rounded-md" aria-label="BeaconTwin home">
            <Logo />
          </Link>
          <ul className="hidden flex-1 justify-center gap-8 text-[15px] font-medium md:flex">
            {LINKS.map((link) => (
              <li key={link.href}>
                <Link href={link.href} className="rounded-sm text-foreground/80 hover:text-primary">
                  {link.label}
                </Link>
              </li>
            ))}
          </ul>
          <div className="ml-auto flex items-center gap-2 md:ml-0">
            <Link href="/login" className={cn(buttonVariants({ variant: "ghost" }), "hidden sm:inline-flex")}>
              Sign in
            </Link>
            <Link href="/signup" className={buttonVariants()}>
              Start free trial
              <ArrowRight aria-hidden="true" />
            </Link>
          </div>
        </nav>
      </header>

      <main id="main" className="flex-1">
        {children}
      </main>

      <footer className="border-t bg-card">
        <div className="mx-auto flex max-w-[1200px] flex-wrap items-center justify-between gap-6 px-4 py-10 text-sm text-muted-foreground sm:px-6">
          <div className="space-y-2">
            <Logo className="text-base" markClassName="size-7" />
            <p>© {new Date().getFullYear()} BeaconTwin. All rights reserved.</p>
          </div>
          <ul className="flex flex-wrap gap-6">
            {LINKS.map((link) => (
              <li key={link.href}>
                <Link href={link.href} className="rounded-sm hover:text-primary">
                  {link.label}
                </Link>
              </li>
            ))}
            <li>
              <Link href="/login" className="rounded-sm hover:text-primary">
                Sign in
              </Link>
            </li>
          </ul>
        </div>
      </footer>
    </div>
  );
}
