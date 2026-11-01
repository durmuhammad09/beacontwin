import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";

const replace = vi.fn();
const refresh = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace, refresh }) }));
const authRequest = vi.fn();
vi.mock("@/lib/api/client", () => ({ authRequest: (...args: unknown[]) => authRequest(...args) }));

import { SignupForm, passwordProblems } from "./signup-form";

const GOOD_PW = "plenty-long-1"; // pragma: allowlist secret

function setup() {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <SignupForm />
    </QueryClientProvider>,
  );
}

async function fill(password = GOOD_PW, acceptTerms = true) {
  const user = userEvent.setup();
  setup();
  await user.type(screen.getByLabelText("Company name"), " Acme Parts ");
  await user.type(screen.getByLabelText("Work email"), "owner@acme.example");
  await user.type(screen.getByLabelText("Password"), password);
  if (acceptTerms) await user.click(screen.getByRole("checkbox", { name: /I agree to the Terms of Service/ }));
  return user;
}

beforeEach(() => {
  replace.mockReset();
  authRequest.mockReset();
});

describe("passwordProblems", () => {
  it("follows the API's rule", () => {
    expect(passwordProblems("short1")).toEqual(["at least 10 characters"]);
    expect(passwordProblems("only-letters-here")).toEqual(["a number"]);
    expect(passwordProblems("1234567890")).toEqual(["a letter"]);
    expect(passwordProblems(GOOD_PW)).toEqual([]);
  });
});

describe("SignupForm", () => {
  it("creates the workspace and opens the app", async () => {
    authRequest.mockResolvedValue({ user: {} });
    const user = await fill();
    await user.click(screen.getByRole("button", { name: /Create my workspace/ }));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/overview"));
    expect(authRequest).toHaveBeenCalledWith("/register", { company_name: "Acme Parts", email: "owner@acme.example", password: GOOD_PW, accept_terms: true });
  });

  it("shows 'Check your email' instead of opening the app when the address must be confirmed", async () => {
    authRequest.mockResolvedValueOnce({ verification_required: true, email: "owner@acme.example" }).mockResolvedValueOnce({ verification_required: true });
    const user = await fill();
    await user.click(screen.getByRole("button", { name: /Create my workspace/ }));
    expect(await screen.findByText("Check your email")).toBeInTheDocument();
    expect(screen.getByText("owner@acme.example")).toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: /Resend email/ }));
    await waitFor(() => expect(authRequest).toHaveBeenLastCalledWith("/resend-verification", { email: "owner@acme.example" }));
    expect(await screen.findByText(/a new link is on its way/)).toBeInTheDocument();
  });

  it("keeps the button off until the terms are accepted, and links to them", async () => {
    await fill(GOOD_PW, false);
    expect(screen.getByRole("button", { name: /Create my workspace/ })).toBeDisabled();
    expect(screen.getByRole("link", { name: "Terms of Service" })).toHaveAttribute("href", "/terms");
    expect(screen.getByRole("link", { name: "Privacy Policy" })).toHaveAttribute("href", "/privacy");
  });

  it("keeps the button off until the password meets the rule", async () => {
    await fill("short");
    expect(screen.getByRole("button", { name: /Create my workspace/ })).toBeDisabled();
    expect(screen.getByText(/Still needs at least 10 characters, a number/)).toBeInTheDocument();
  });

  it("shows the API's message when sign-up fails", async () => {
    authRequest.mockRejectedValue(new ApiError(400, "An account with this email already exists."));
    const user = await fill();
    await user.click(screen.getByRole("button", { name: /Create my workspace/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("An account with this email already exists.");
    expect(replace).not.toHaveBeenCalled();
  });
});
