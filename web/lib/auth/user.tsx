"use client";

import { createContext, useContext } from "react";
import type { components } from "@/lib/api/schema";

export type User = components["schemas"]["UserResponse"];
export type Role = "OWNER" | "ADMIN" | "BUYER" | "VIEWER";

const UserContext = createContext<User | null>(null);

export const UserProvider = UserContext.Provider;

export function useUser(): User {
  const user = useContext(UserContext);
  if (!user) throw new Error("useUser must be used inside the signed-in app shell.");
  return user;
}

export interface Permissions {
  /** OWNER or ADMIN: manages data and settings. */
  canAdmin: boolean;
  /** OWNER: users, billing. */
  canOwn: boolean;
  /** OWNER, ADMIN or BUYER: creates purchase orders. */
  canPurchase: boolean;
  /** Everything except VIEWER. */
  canWrite: boolean;
}

export function permissionsFor(role: string): Permissions {
  const canOwn = role === "OWNER";
  const canAdmin = canOwn || role === "ADMIN";
  const canPurchase = canAdmin || role === "BUYER";
  return { canOwn, canAdmin, canPurchase, canWrite: canPurchase };
}

export function usePermissions(): Permissions {
  return permissionsFor(useUser().role);
}