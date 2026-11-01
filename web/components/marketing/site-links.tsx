"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

/** The public site's section links. On the Pakistan page, "Pricing" stays on that page (PKR prices). */
export function siteLinks(pathname: string): { href: string; label: string }[] {
  const pk = pathname === "/pk" || pathname.startsWith("/pk/");
  // /pk/ur has its own pricing section (id="pricing"), so Pricing stays on that page; every other /pk page uses /pk.
  const pricing = pathname === "/pk/ur" ? "/pk/ur#pricing" : pk ? "/pk#pricing" : "/#pricing";
  return [
    { href: "/#features", label: "Features" },
    { href: "/#how-it-works", label: "How it works" },
    { href: "/#security", label: "Security" },
    { href: pricing, label: "Pricing" },
  ];
}

export function SiteLinks({ className, linkClassName, children }: { className?: string; linkClassName?: string; children?: React.ReactNode }) {
  const pathname = usePathname();
  return (
    <ul className={className}>
      {siteLinks(pathname).map((link) => (
        <li key={link.label}>
          <Link href={link.href} className={linkClassName}>
            {link.label}
          </Link>
        </li>
      ))}
      {children}
    </ul>
  );
}
