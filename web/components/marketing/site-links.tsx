"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

/** The public site's section links. On the Pakistan page, "Pricing" stays on that page (PKR prices). */
export function siteLinks(pathname: string): { href: string; label: string }[] {
  const pricing = pathname === "/pk" || pathname.startsWith("/pk/") ? "/pk#pricing" : "/#pricing";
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
