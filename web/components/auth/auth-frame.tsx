import { Check } from "lucide-react";
import Link from "next/link";
import { BeaconMark, Logo } from "@/components/brand/logo";

const POINTS = [
  "See stock-outs and supplier risk before they happen",
  "Test disruptions on a live copy of your network",
  "Single sign-on, MFA and data isolated per company",
];

/** The sign-in / sign-up page frame: a brand panel (large screens) beside the form. */
export function AuthFrame({ title, subtitle, children, footer }: { title: string; subtitle: string; children: React.ReactNode; footer?: React.ReactNode }) {
  return (
    <div className="flex min-h-screen bg-background">
      <aside className="relative hidden w-[44%] max-w-[640px] flex-col justify-between overflow-hidden bg-navy p-12 text-white lg:flex">
        <Link href="/" className="inline-flex self-start rounded-md" aria-label="BeaconTwin home">
          <span className="inline-flex items-center gap-2.5 text-lg font-extrabold tracking-tight">
            <BeaconMark />
            <span>
              Beacon<span className="text-[#a9c0ff]">Twin</span>
            </span>
          </span>
        </Link>
        <div className="relative max-w-md space-y-6">
          <p className="text-4xl font-extrabold leading-tight tracking-tight">
            The digital twin of your <span className="text-[#a9c0ff]">supply chain</span>
          </p>
          <ul className="space-y-3 text-[15px] text-[#cbd5e1]">
            {POINTS.map((point) => (
              <li key={point} className="flex items-start gap-3">
                <Check className="mt-0.5 size-5 shrink-0 text-[#a9c0ff]" aria-hidden="true" />
                {point}
              </li>
            ))}
          </ul>
        </div>
        <p className="relative text-sm text-[#cbd5e1]">© {new Date().getFullYear()} BeaconTwin</p>
      </aside>

      <main id="main" className="flex flex-1 flex-col items-center justify-center px-4 py-10 sm:px-8">
        <div className="w-full max-w-md">
          <Link href="/" className="mb-8 inline-flex rounded-md lg:hidden" aria-label="BeaconTwin home">
            <Logo />
          </Link>
          <h1 className="text-[28px] font-extrabold tracking-tight">{title}</h1>
          <p className="mb-6 mt-1.5 text-[15px] text-muted-foreground">{subtitle}</p>
          {children}
          {footer && <div className="mt-6 text-center text-sm text-muted-foreground">{footer}</div>}
        </div>
      </main>
    </div>
  );
}
