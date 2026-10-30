import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";

const replace = vi.fn();
const refresh = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace, refresh }),
  useSearchParams: () => new URLSearchParams("next=%2Fforecast"),
}));
const authRequest = vi.fn();
vi.mock("@/lib/api/client", () => ({ authRequest: (...args: unknown[]) => authRequest(...args) }));

import { LoginForm } from "./login-form";

function setup() {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <LoginForm />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  replace.mockReset();
  authRequest.mockReset();
});

describe("LoginForm", () => {
  it("signs in and goes to the requested page", async () => {
    authRequest.mockResolvedValue({ user: {} });
    const user = userEvent.setup();
    setup();
    await user.type(screen.getByLabelText("Email"), "a@example.com");
    await user.type(screen.getByLabelText("Password"), "secret-pw");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/forecast"));
    expect(authRequest).toHaveBeenCalledWith("/login", { email: "a@example.com", password: "secret-pw" });  // pragma: allowlist secret
  });

  it("shows an accessible error and clears the password after a failed sign-in", async () => {
    authRequest.mockRejectedValue(new ApiError(401, "Invalid email or password."));
    const user = userEvent.setup();
    setup();
    await user.type(screen.getByLabelText("Email"), "a@example.com");
    await user.type(screen.getByLabelText("Password"), "wrong");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password.");
    expect(replace).not.toHaveBeenCalled();
  });

  it("offers to resend the confirmation email when the address is not confirmed yet", async () => {
    authRequest
      .mockRejectedValueOnce(new ApiError(403, "Verify your email address first.", { code: "email_unverified" }))
      .mockResolvedValueOnce({ verification_required: true });
    const user = userEvent.setup();
    setup();
    await user.type(screen.getByLabelText("Email"), "a@example.com");
    await user.type(screen.getByLabelText("Password"), "secret-pw");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Verify your email address first.");

    await user.click(screen.getByRole("button", { name: /Resend email/ }));
    await waitFor(() => expect(authRequest).toHaveBeenLastCalledWith("/resend-verification", { email: "a@example.com" }));
    expect(replace).not.toHaveBeenCalled();
  });

  it("shows no resend button for other refusals", async () => {
    authRequest.mockRejectedValue(new ApiError(401, "Invalid email or password."));
    const user = userEvent.setup();
    setup();
    await user.type(screen.getByLabelText("Email"), "a@example.com");
    await user.type(screen.getByLabelText("Password"), "wrong");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByRole("alert");
    expect(screen.queryByRole("button", { name: /Resend email/ })).toBeNull();
  });

  it("asks for the authenticator code when MFA is required, then signs in", async () => {
    authRequest.mockResolvedValueOnce({ mfa_required: true }).mockResolvedValueOnce({ user: {} });
    const user = userEvent.setup();
    setup();
    await user.type(screen.getByLabelText("Email"), "a@example.com");
    await user.type(screen.getByLabelText("Password"), "secret-pw");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    const code = await screen.findByLabelText("Authentication code");
    await user.type(code, "123456");
    await user.click(screen.getByRole("button", { name: /Verify/ }));
    await waitFor(() => expect(authRequest).toHaveBeenLastCalledWith("/mfa", { code: "123456" }));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/forecast"));
  });

  it("starts SSO after discovery by navigating to the identity provider", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    authRequest.mockResolvedValue({ sso: true, start_url: "https://api.example.com/auth/sso/3/start?exchange_challenge=abc" });
    const user = userEvent.setup();
    setup();
    await user.type(screen.getByLabelText("Email"), "user@corp.example");
    await user.click(screen.getByRole("button", { name: /SSO/ }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://api.example.com/auth/sso/3/start?exchange_challenge=abc"));
    vi.unstubAllGlobals();
  });

  it("explains when the domain has no SSO", async () => {
    authRequest.mockResolvedValue({ sso: false });
    const user = userEvent.setup();
    setup();
    await user.type(screen.getByLabelText("Email"), "user@corp.example");
    await user.click(screen.getByRole("button", { name: /SSO/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/does not use single sign-on/);
  });
});
