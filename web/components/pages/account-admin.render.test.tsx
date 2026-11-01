import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";

const get = vi.fn();
const post = vi.fn();
const put = vi.fn();
const patch = vi.fn();
const del = vi.fn();
const authRequest = vi.fn();
vi.mock("@/lib/api/client", () => ({
  get: (...args: unknown[]) => get(...args),
  post: (...args: unknown[]) => post(...args),
  put: (...args: unknown[]) => put(...args),
  patch: (...args: unknown[]) => patch(...args),
  del: (...args: unknown[]) => del(...args),
  authRequest: (...args: unknown[]) => authRequest(...args),
}));
let role = "ADMIN";
vi.mock("@/lib/auth/user", () => {
  const perms = () => {
    const canOwn = role === "OWNER";
    const canAdmin = canOwn || role === "ADMIN";
    return { canOwn, canAdmin, canPurchase: canAdmin, canWrite: canAdmin };
  };
  return { usePermissions: perms, useUser: () => ({ id: 7, role, email: "amna@mehran.example.com" }) };
});
const replace = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace }), useSearchParams: () => new URLSearchParams() }));
vi.mock("@/hooks/use-filters", () => ({ useFilters: () => ({ filters: { locationId: null }, setFilters: vi.fn() }) }));
vi.mock("@/hooks/use-locations", () => ({ useLocations: () => ({ data: [] }) }));

import { AccountPage, groupSecret } from "./account";
import { AdministrationPage, trimRate } from "./administration";

function setup(ui: React.ReactElement) {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  for (const fn of [get, post, put, patch, del, authRequest, replace]) fn.mockReset();
  authRequest.mockResolvedValue({});
  role = "ADMIN";
});

// ---------------------------------------------------------------------------------------------------------------------
// My account: two-step sign-in
// ---------------------------------------------------------------------------------------------------------------------

const OFF = { enabled: false, pending: false, recovery_codes_remaining: 0, sso_break_glass: false };
const ON = { enabled: true, pending: false, recovery_codes_remaining: 2, sso_break_glass: false };
const CODES = ["aaaa-1111", "bbbb-2222", "cccc-3333"];

describe("AccountPage", () => {
  it("groups the key for typing", () => {
    expect(groupSecret("JBSWY3DPEHPK3PXP")).toBe("JBSW Y3DP EHPK 3PXP");
  });

  it("turns two-step sign-in on: password, QR code and key, first code, recovery codes, then sign in again", async () => {
    get.mockResolvedValue(OFF);
    post.mockImplementation((path: string) => {
      if (path === "/auth/mfa/enroll") return Promise.resolve({ secret: "JBSWY3DPEHPK3PXP", otpauth_uri: "otpauth://totp/BeaconTwin:amna?secret=JBSWY3DPEHPK3PXP&issuer=BeaconTwin" }); // pragma: allowlist secret
      if (path === "/auth/mfa/activate") return Promise.resolve({ recovery_codes: CODES });
      return Promise.reject(new Error(path));
    });
    const user = userEvent.setup();
    setup(<AccountPage />);

    expect(await screen.findByText("Off")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Your password"), "Str0ngPassword!");
    await user.click(screen.getByRole("button", { name: /set up two-step sign-in/i }));
    expect(post).toHaveBeenCalledWith("/auth/mfa/enroll", { password: "Str0ngPassword!" }); // pragma: allowlist secret

    expect(await screen.findByRole("img", { name: /qr code/i })).toBeInTheDocument();
    expect(screen.getByText("JBSW Y3DP EHPK 3PXP")).toBeInTheDocument();

    await user.type(screen.getByLabelText("6-digit code"), "123 456");
    await user.click(screen.getByRole("button", { name: /turn on two-step sign-in/i }));
    expect(post).toHaveBeenCalledWith("/auth/mfa/activate", { code: "123456" });

    const list = await screen.findByRole("list", { name: "Recovery codes" });
    expect(list).toHaveTextContent("aaaa-1111");
    const done = screen.getByRole("button", { name: /done: sign in again/i });
    expect(done).toBeDisabled();
    await user.click(screen.getByLabelText("I have saved my recovery codes"));
    await user.click(done);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login?mfa=on"));
    expect(authRequest).toHaveBeenCalledWith("/logout");
  });

  it("shows a wrong first code and stays on the step", async () => {
    get.mockResolvedValue(OFF);
    post.mockImplementation((path: string) =>
      path === "/auth/mfa/enroll" ? Promise.resolve({ secret: "JBSWY3DPEHPK3PXP", otpauth_uri: "otpauth://totp/x?secret=JBSWY3DPEHPK3PXP" }) : Promise.reject(new ApiError(422, "The code is not valid.")),
    );
    const user = userEvent.setup();
    setup(<AccountPage />);

    await user.type(await screen.findByLabelText("Your password"), "pw");
    await user.click(screen.getByRole("button", { name: /set up/i }));
    await user.type(await screen.findByLabelText("6-digit code"), "000000");
    await user.click(screen.getByRole("button", { name: /turn on/i }));
    expect(await screen.findByText("The code is not valid.")).toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();
  });

  it("when on: new recovery codes, and turning off with a recovery code signs out", async () => {
    get.mockResolvedValue(ON);
    post.mockImplementation((path: string) => (path === "/auth/mfa/recovery-codes" ? Promise.resolve({ recovery_codes: CODES }) : Promise.resolve(undefined)));
    const user = userEvent.setup();
    setup(<AccountPage />);

    expect(await screen.findByText("On")).toBeInTheDocument();
    expect(screen.getByText(/make new ones soon/)).toBeInTheDocument();

    const [regenPass, offPass] = screen.getAllByLabelText("Password");
    await user.type(regenPass!, "pw");
    await user.type(screen.getByLabelText("Code from the app"), "654321");
    await user.click(screen.getByRole("button", { name: /make new codes/i }));
    expect(post).toHaveBeenCalledWith("/auth/mfa/recovery-codes", { password: "pw", code: "654321" }); // pragma: allowlist secret
    expect(await screen.findByRole("list", { name: "Recovery codes" })).toHaveTextContent("cccc-3333");

    await user.type(offPass!, "pw");
    await user.type(screen.getByLabelText(/or a recovery code/), "aaaa-1111");
    await user.click(screen.getByRole("button", { name: /turn off/i }));
    expect(post).toHaveBeenCalledWith("/auth/mfa/disable", { password: "pw", recovery_code: "aaaa-1111" }); // pragma: allowlist secret
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login?mfa=off"));
  });

  it("changing the password signs out everywhere", async () => {
    get.mockResolvedValue(OFF);
    post.mockResolvedValue(undefined);
    const user = userEvent.setup();
    setup(<AccountPage />);

    await user.type(await screen.findByLabelText("Current password"), "old-password-1");
    await user.type(screen.getByLabelText("New password"), "new-password-12");
    await user.click(screen.getByRole("button", { name: "Change password" }));
    expect(post).toHaveBeenCalledWith("/auth/change-password", { current_password: "old-password-1", new_password: "new-password-12" }); // pragma: allowlist secret
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login?changed=1"));
  });
});

// ---------------------------------------------------------------------------------------------------------------------
// Administration: base currency and exchange rates
// ---------------------------------------------------------------------------------------------------------------------

const SETTINGS = {
  supplier_high_reliability: 0.8, supplier_medium_reliability: 0.9, supplier_high_lead_time: 21, supplier_medium_lead_time: 14,
  coverage_high_days: 7, coverage_medium_days: 14, stockout_buffer_days: 3, service_level: 0.95, review_period_days: 7,
  supplier_selection_rule: "PREFERRED", concentration_high_share: 0.5, concentration_medium_share: 0.3, base_currency: "USD",
  ai_provider: "default", ai_available_providers: ["none"], ai_server_provider: "none", ai_narration_enabled: true, ai_tool_calling_enabled: true,
  default_location_id: null,
};
const RATE = { id: 3, scope: "company", from_currency: "PKR", to_currency: "USD", rate: "0.0036000000", effective_date: "2026-10-01" };

function mockAdmin(rates: unknown[] = [RATE]) {
  get.mockImplementation((path: string) => {
    if (path === "/settings") return Promise.resolve(SETTINGS);
    if (path === "/fx-rates") return Promise.resolve(rates);
    return Promise.resolve([]);
  });
}

describe("AdministrationPage currency", () => {
  it("shows rates without trailing zeros", () => {
    expect([trimRate("0.7387600000"), trimRate("280.5000000000"), trimRate("2"), trimRate(1.5)]).toEqual(["0.73876", "280.5", "2", "1.5"]);
  });

  it("sends the base currency only when it changed", async () => {
    mockAdmin();
    put.mockResolvedValue(SETTINGS);
    const user = userEvent.setup();
    setup(<AdministrationPage />);

    const save = await screen.findByRole("button", { name: "Save settings" });
    await user.click(save);
    expect(put.mock.calls[0]![1]).not.toHaveProperty("base_currency");

    const currency = screen.getByLabelText("Base currency");
    await user.clear(currency);
    await user.type(currency, "pkr");
    await user.click(save);
    await waitFor(() => expect(put.mock.calls[1]![1]).toMatchObject({ base_currency: "PKR" }));
  });

  it("lists, adds and deletes exchange rates into the base currency", async () => {
    mockAdmin();
    post.mockResolvedValue({ created: 1, updated: 0 });
    del.mockResolvedValue(undefined);
    const user = userEvent.setup();
    setup(<AdministrationPage />);

    expect(await screen.findByText("1 PKR = 0.0036 USD")).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith("/fx-rates", { scope: "company", limit: 500 });

    await user.type(screen.getByLabelText("Currency"), "aed");
    await user.type(screen.getByLabelText("1 AED = ? USD"), "0.27");
    await user.click(screen.getByRole("button", { name: "Add rate" }));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/fx-rates/bulk", { items: [expect.objectContaining({ from_currency: "AED", to_currency: "USD", rate: "0.27" })] }),
    );

    await user.click(screen.getByRole("button", { name: "Delete the PKR rate from 2026-10-01" }));
    expect(del).toHaveBeenCalledWith("/fx-rates/3");
  });

  it("viewers see the rates but cannot change them, and there is no password tab any more", async () => {
    role = "VIEWER";
    mockAdmin();
    setup(<AdministrationPage />);

    expect(await screen.findByText("1 PKR = 0.0036 USD")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add rate" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /delete the/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "Password" })).not.toBeInTheDocument();
  });
});

describe("AdministrationPage users: password help for members", () => {
  const me = { id: 7, email: "amna@mehran.example.com", role: "OWNER", is_active: true, mfa_enabled: true, last_login_at: null, created_at: "2026-10-01T00:00:00Z" };
  const member = { id: 9, email: "bilal@mehran.example.com", role: "VIEWER", is_active: true, mfa_enabled: false, last_login_at: null, created_at: "2026-10-02T00:00:00Z" };

  it("owners email a reset link or set a temporary password shown once; not for themselves", async () => {
    role = "OWNER";
    get.mockImplementation((path: string) => {
      if (path === "/settings") return Promise.resolve(SETTINGS);
      if (path === "/users") return Promise.resolve([me, member]);
      return Promise.resolve([]);
    });
    post.mockImplementation((path: string) =>
      path === "/users/9/temporary-password" ? Promise.resolve({ temporary_password: "Tmp-abc123-42" }) : Promise.resolve({ detail: "sent" }),
    );
    const user = userEvent.setup();
    setup(<AdministrationPage />);

    await user.click(await screen.findByRole("tab", { name: "Users" }));
    await user.click(await screen.findByRole("button", { name: "Email a password reset link to bilal@mehran.example.com" }));
    expect(post).toHaveBeenCalledWith("/users/9/send-password-reset");
    expect(await screen.findByText(/was emailed to/)).toHaveTextContent("bilal@mehran.example.com");

    await user.click(screen.getByRole("button", { name: "Set a temporary password for bilal@mehran.example.com" }));
    expect(post).toHaveBeenCalledWith("/users/9/temporary-password");
    expect(await screen.findByText("Tmp-abc123-42")).toBeInTheDocument();

    expect(screen.queryByRole("button", { name: /amna@mehran\.example\.com/ })).not.toBeInTheDocument();
  });

  it("admins do not get the password buttons", async () => {
    get.mockImplementation((path: string) => (path === "/settings" ? Promise.resolve(SETTINGS) : path === "/users" ? Promise.resolve([me, member]) : Promise.resolve([])));
    const user = userEvent.setup();
    setup(<AdministrationPage />);

    await user.click(await screen.findByRole("tab", { name: "Users" }));
    expect(await screen.findByText("bilal@mehran.example.com")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /password reset link/ })).not.toBeInTheDocument();
  });
});
