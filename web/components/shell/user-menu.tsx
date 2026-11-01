"use client";

import { ChevronDown, LogOut, UserCog } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { useUser } from "@/lib/auth/user";
import { titleCase } from "@/lib/utils";

/** Up to two initials from the part of the email before the @ ("jane.doe@x" -> "JD"). */
export function initials(email: string): string {
  const name = email.split("@")[0] ?? "";
  const parts = name.split(/[._\-+]+/).filter(Boolean);
  const letters = (parts.length > 1 ? `${parts[0]![0]}${parts[1]![0]}` : name.slice(0, 2)).toUpperCase();
  return letters || "?";
}

export function UserMenu({ onLogout, busy }: { onLogout: () => void; busy: boolean }) {
  const user = useUser();
  const role = titleCase(user.role.toLowerCase());
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" className="h-10 gap-2 pl-1 pr-3" aria-label={`Account menu for ${user.email}`}>
          <span aria-hidden="true" className="flex size-8 items-center justify-center rounded-full bg-primary-soft text-xs font-bold text-primary-strong">
            {initials(user.email)}
          </span>
          <span className="hidden text-sm sm:inline">{role}</span>
          <ChevronDown className="text-muted-foreground" aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuLabel>
          <span className="block max-w-56 truncate font-medium text-foreground">{user.email}</span>
          <span>{role}</span>
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild>
          <Link href="/account">
            <UserCog aria-hidden="true" />
            My account and security
          </Link>
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={onLogout} disabled={busy}>
          <LogOut aria-hidden="true" />
          {busy ? "Signing out..." : "Sign out"}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
