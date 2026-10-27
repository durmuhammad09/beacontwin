"use client";

// The API answers 402 to every write when the subscription has ended (read-only workspace) or a plan limit is reached.
// Any 402 is recorded here so the app shell can show a banner on every page.
import { useSyncExternalStore } from "react";

let notice: string | null = null;
const listeners = new Set<() => void>();

function emit() {
  listeners.forEach((l) => l());
}

export function reportPaymentRequired(message?: string): void {
  notice = message && message.length <= 300 ? message : "Your plan does not allow this change. The workspace may be read-only.";
  emit();
}

export function dismissPaymentRequired(): void {
  notice = null;
  emit();
}

export function usePaymentRequiredNotice(): string | null {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => notice,
    () => null,
  );
}