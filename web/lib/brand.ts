import type { Viewport } from "next";

/**
 * The public and sign-in pages always use the light brand look (see isBrandPage in components/providers.tsx). Without
 * this, a phone in dark mode paints the browser bar and the overscroll area navy (the root layout's dark theme colour).
 */
export const BRAND_VIEWPORT: Viewport = { themeColor: "#ffffff", colorScheme: "light" };
