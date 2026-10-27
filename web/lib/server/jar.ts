import "server-only";
import { cookies } from "next/headers";
import type { CookieJar } from "./session";

/** The request's cookies as a CookieJar (route handlers may write cookies). */
export async function nextCookieJar(): Promise<CookieJar> {
  const store = await cookies();
  return {
    get: (name) => store.get(name)?.value,
    set: (name, value, options) => {
      store.set(name, value, options);
    },
  };
}