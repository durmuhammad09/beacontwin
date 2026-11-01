import type { Metadata } from "next";
import { AccountPage } from "@/components/pages/account";

export const metadata: Metadata = { title: "My account" };

export default function Page() {
  return <AccountPage />;
}
