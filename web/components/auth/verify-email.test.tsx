import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";

const replace = vi.fn();
const refresh = vi.fn();
let search = "";
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace, refresh }),
  useSearchParams: () => new URLSearchParams(search),
}));
const authRequest = vi.fn();
vi.mock("@/lib/api/client", () => ({ authRequest: (...args: unknown[]) => authRequest(...args) }));

import { VerifyEmail } from "./verify-email";

const TOKEN = "t".repeat(43);

function setup() {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <VerifyEmail />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  replace.mockReset();
  authRequest.mockReset();
  window.history.replaceState(null, "", `/verify-email?token=${TOKEN}`);
});

describe("VerifyEmail", () => {
  it("removes the token from the address bar, confirms it and opens the app", async () => {
    search = `token=${TOKEN}`;
    authRequest.mockResolvedValue({ user: {} });
    setup();
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/overview"));
    expect(authRequest).toHaveBeenCalledTimes(1);
    expect(authRequest).toHaveBeenCalledWith("/verify-email", { token: TOKEN });
    expect(window.location.search).toBe("");
  });

  it("shows the API's message for a used or expired link", async () => {
    search = `token=${TOKEN}`;
    authRequest.mockRejectedValue(new ApiError(400, "This confirmation link is invalid or has expired. Sign in to get a new one."));
    setup();
    expect(await screen.findByText(/invalid or has expired/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Go to sign in" })).toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();
  });

  it("does not call the API without a token", async () => {
    search = "";
    setup();
    expect(await screen.findByText(/invalid or has expired/)).toBeInTheDocument();
    expect(authRequest).not.toHaveBeenCalled();
  });
});
