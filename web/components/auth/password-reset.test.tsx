import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";

const authRequest = vi.fn();
vi.mock("@/lib/api/client", () => ({ authRequest: (...args: unknown[]) => authRequest(...args) }));
const replace = vi.fn();
let search = new URLSearchParams();
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace }), useSearchParams: () => search }));

import { ForgotPassword, ResetPassword } from "./password-reset";

const TOKEN = "t".repeat(43);
const NEW_PW = "Brand-new-passw0rd"; // pragma: allowlist secret

beforeEach(() => {
  authRequest.mockReset();
  replace.mockReset();
  search = new URLSearchParams();
});

describe("ForgotPassword", () => {
  it("asks for a link and answers without saying whether the account exists", async () => {
    authRequest.mockResolvedValue({ requested: true });
    const user = userEvent.setup();
    render(<ForgotPassword />);

    await user.type(screen.getByLabelText("Work email"), " amna@mehran.example ");
    await user.click(screen.getByRole("button", { name: "Email me a reset link" }));
    expect(authRequest).toHaveBeenCalledWith("/forgot-password", { email: "amna@mehran.example" });
    expect(await screen.findByText(/If an account uses/)).toHaveTextContent("amna@mehran.example");
  });

  it("shows why it cannot send", async () => {
    authRequest.mockRejectedValue(new ApiError(503, "Password reset by email is not available yet."));
    const user = userEvent.setup();
    render(<ForgotPassword />);

    await user.type(screen.getByLabelText("Work email"), "a@b.example");
    await user.click(screen.getByRole("button", { name: "Email me a reset link" }));
    expect(await screen.findByText("Password reset by email is not available yet.")).toBeInTheDocument();
  });
});

describe("ResetPassword", () => {
  it("removes the token from the address bar, sets the password and opens sign-in", async () => {
    search = new URLSearchParams({ token: TOKEN });
    const history = vi.spyOn(window.history, "replaceState");
    authRequest.mockResolvedValue({ reset: true });
    const user = userEvent.setup();
    render(<ResetPassword />);

    expect(history).toHaveBeenCalledWith(null, "", "/reset-password");
    const save = screen.getByRole("button", { name: "Set new password" });
    await user.type(screen.getByLabelText("New password"), NEW_PW);
    await user.type(screen.getByLabelText("Repeat the new password"), "something-else-1");
    expect(screen.getByText("The two passwords are not the same.")).toBeInTheDocument();
    expect(save).toBeDisabled();

    await user.clear(screen.getByLabelText("Repeat the new password"));
    await user.type(screen.getByLabelText("Repeat the new password"), NEW_PW);
    await user.click(save);
    expect(authRequest).toHaveBeenCalledWith("/reset-password", { token: TOKEN, new_password: NEW_PW });
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login?reset=1"));
  });

  it("without a token offers a new link; a rejected link shows the reason", async () => {
    const user = userEvent.setup();
    const { unmount } = render(<ResetPassword />);
    expect(screen.getByText(/invalid or has expired/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Ask for a new link" }));
    expect(replace).toHaveBeenCalledWith("/forgot-password");
    unmount();
    replace.mockClear();

    search = new URLSearchParams({ token: TOKEN });
    authRequest.mockRejectedValue(new ApiError(400, "This reset link is invalid or has expired. Ask for a new one."));
    render(<ResetPassword />);
    await user.type(screen.getByLabelText("New password"), NEW_PW);
    await user.type(screen.getByLabelText("Repeat the new password"), NEW_PW);
    await user.click(screen.getByRole("button", { name: "Set new password" }));
    expect(await screen.findByText(/invalid or has expired/)).toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();
  });
});
