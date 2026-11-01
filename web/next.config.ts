import type { NextConfig } from "next";

import { NON_PAGE_CSP } from "./lib/csp";

// Pages get a per-request nonce-based Content-Security-Policy from proxy.ts (lib/csp.ts). The BFF routes (JSON) get a
// policy that allows nothing; static files need none.
const securityHeaders = [
  { key: "X-Frame-Options", value: "DENY" },
  { key: "X-Content-Type-Options", value: "nosniff" },
  // The one-time SSO code arrives in a URL: never leak it (or any path) in a Referer header.
  { key: "Referrer-Policy", value: "no-referrer" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=(), payment=(), usb=()" },
  { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
  { key: "Cross-Origin-Resource-Policy", value: "same-origin" },
  ...(process.env.ENABLE_HSTS === "true" ? [{ key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains" }] : []),
];

const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  reactStrictMode: true,
  images: { unoptimized: true },
  // /terms and /privacy read their Markdown at request time: make sure the standalone build copies it.
  outputFileTracingIncludes: { "/terms": ["./content/legal/**"], "/privacy": ["./content/legal/**"] },
  async headers() {
    return [
      { source: "/:path*", headers: securityHeaders },
      // Authenticated pages and the BFF are never cached.
      {
        source: "/api/:path*",
        headers: [
          { key: "Cache-Control", value: "no-store" },
          { key: "Content-Security-Policy", value: NON_PAGE_CSP },
        ],
      },
    ];
  },
};

export default nextConfig;