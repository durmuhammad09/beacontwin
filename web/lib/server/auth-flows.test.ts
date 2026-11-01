import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ACCESS_COOKIE, MFA_COOKIE, REFRESH_COOKIE, SSO_VERIFIER_COOKIE } from "./config";
import { currentUser, forgotPassword, login, logout, register, resendVerification, resetPassword, ssoDiscover, ssoExchange, verifyEmail, verifyMfa } from "./auth-flows";
import { resetRefreshState } from "./session";
import { fakeJar, jsonResponse, tokenBody } from "./testing";
import { createHash } from "node:crypto";

const TEST_PW = "test-password-1";  // pragma: allowlist secret
const fetchMock = vi.fn();

beforeEach(() => {
  resetRefreshState();
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubEnv("API_BASE_URL", "http://api.test:8000");
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("login", () => {
  it("stores the tokens only in httpOnly cookies and returns just the user", async () => {
    const jar = fakeJar();
    const tokens = tokenBody(1);
    fetchMock.mockResolvedValue(jsonResponse(tokens));

    const result = await login(jar, { email: "a@example.com", password: TEST_PW });

    expect(result.status).toBe(200);
    expect(JSON.stringify(result.body)).not.toContain("access-1");
    expect(JSON.stringify(result.body)).not.toContain(tokens.refresh_token);
    expect(result.body.user).toBeTruthy();
    expect(jar.store.get(ACCESS_COOKIE)).toBe("access-1");
    expect(jar.store.get(REFRESH_COOKIE)).toBe(tokens.refresh_token);
  });

  it("keeps the MFA token in a path-scoped httpOnly cookie, not in the response", async () => {
    const jar = fakeJar();
    fetchMock.mockResolvedValue(jsonResponse({ mfa_required: true, mfa_token: "mfa-secret-token", expires_in: 300 }));

    const result = await login(jar, { email: "a@example.com", password: TEST_PW });

    expect(result.body).toEqual({ mfa_required: true });
    const write = jar.writes.find((w) => w.name === MFA_COOKIE)!;
    expect(write.value).toBe("mfa-secret-token");
    expect(write.options).toMatchObject({ httpOnly: true, path: "/api/auth", sameSite: "strict", maxAge: 300 });
    expect(jar.store.has(ACCESS_COOKIE)).toBe(false);
  });

  it("passes safe API messages through and never echoes the password", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: "Invalid email or password." }, 401));
    const result = await login(fakeJar(), { email: "a@example.com", password: "hunter2-secret" });  // pragma: allowlist secret
    expect(result.status).toBe(401);
    expect(result.body.detail).toBe("Invalid email or password.");
    expect(JSON.stringify(result)).not.toContain("hunter2-secret");
  });

  it("maps rate limiting and server errors to generic messages", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: "x" }, 429, { "retry-after": "30" }));
    const limited = await login(fakeJar(), { email: "a@example.com", password: TEST_PW });
    expect(limited.status).toBe(429);
    expect(limited.headers?.["retry-after"]).toBe("30");

    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: "SQL error at line 4" }, 500));
    const broken = await login(fakeJar(), { email: "a@example.com", password: TEST_PW });
    expect(broken.status).toBe(502);
    expect(JSON.stringify(broken.body)).not.toContain("SQL");
  });

  it("validates input before calling the API", async () => {
    expect((await login(fakeJar(), { email: "", password: "x" })).status).toBe(422);
    expect((await login(fakeJar(), { email: "a@example.com", password: "x".repeat(200) })).status).toBe(422);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("reports an unreachable API as 502", async () => {
    fetchMock.mockRejectedValue(new Error("ECONNREFUSED"));
    expect((await login(fakeJar(), { email: "a@example.com", password: TEST_PW })).status).toBe(502);
  });
});

describe("register", () => {
  const input = { company_name: "  Acme   Parts ", email: "owner@acme.example", password: TEST_PW, accept_terms: true };

  it("creates the account and keeps the tokens only in httpOnly cookies", async () => {
    const jar = fakeJar();
    const tokens = tokenBody(3);
    fetchMock.mockResolvedValue(jsonResponse(tokens, 201));

    const result = await register(jar, input);

    expect(result.status).toBe(201);
    expect(fetchMock.mock.calls[0]![0]).toBe("http://api.test:8000/auth/register");
    expect(JSON.parse(fetchMock.mock.calls[0]![1].body)).toEqual({ company_name: "Acme   Parts", email: "owner@acme.example", password: TEST_PW, accept_terms: true });
    expect(JSON.stringify(result.body)).not.toContain("access-3");
    expect(JSON.stringify(result.body)).not.toContain(tokens.refresh_token);
    expect(jar.store.get(ACCESS_COOKIE)).toBe("access-3");
  });

  it("shows the API's password rule but never echoes the password", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ detail: [{ loc: ["body", "password"], msg: "Value error, Password must contain at least 10 characters, at least one number." }] }, 422),
    );
    const result = await register(fakeJar(), { ...input, password: "short-pw" });  // pragma: allowlist secret
    expect(result.status).toBe(422);
    expect(result.body.detail).toBe("Password must contain at least 10 characters, at least one number.");
    expect(JSON.stringify(result)).not.toContain("short-pw");
  });

  it("maps other validation errors to fixed messages", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: [{ loc: ["body", "email"], msg: "value is not a valid email address: <script>" }] }, 422));
    expect((await register(fakeJar(), input)).body.detail).toBe("Enter a valid work email.");

    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: [{ loc: ["body", "password"], msg: "<img src=x onerror=alert(1)>" }] }, 422));
    expect((await register(fakeJar(), input)).body.detail).toBe("Choose a stronger password.");
  });

  it("passes the API's refusal through (duplicate email, sign-up disabled)", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: "Self-registration is disabled." }, 403));
    const disabled = await register(fakeJar(), input);
    expect(disabled.status).toBe(403);
    expect(disabled.body.detail).toBe("Self-registration is disabled.");

    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: "SQL error at line 4" }, 500));
    expect((await register(fakeJar(), input)).status).toBe(502);
  });

  it("passes on that the email address must be confirmed first, without a session", async () => {
    const jar = fakeJar();
    fetchMock.mockResolvedValue(jsonResponse({ verification_required: true, email: "owner@acme.example" }, 202));

    const result = await register(jar, input);

    expect(result).toEqual({ status: 202, body: { verification_required: true, email: "owner@acme.example" } });
    expect(jar.store.size).toBe(0);
  });

  it("says sign-up is unavailable when the API cannot send the confirmation email", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: "anything" }, 503));
    const result = await register(fakeJar(), input);
    expect(result.status).toBe(503);
    expect(result.body.detail).toBe("Sign-up is temporarily unavailable. Please try again later.");
  });

  it("validates input before calling the API", async () => {
    expect((await register(fakeJar(), { ...input, company_name: " " })).status).toBe(422);
    expect((await register(fakeJar(), { ...input, email: "" })).status).toBe(422);
    expect((await register(fakeJar(), { ...input, password: "x".repeat(200) })).status).toBe(422);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("email verification", () => {
  it("passes the email_unverified code of a refused sign-in on, and no other code", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: "Verify your email address first.", code: "email_unverified" }, 403));
    const refused = await login(fakeJar(), { email: "a@example.com", password: TEST_PW });
    expect(refused).toEqual({ status: 403, body: { detail: "Verify your email address first.", code: "email_unverified" } });

    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: "No.", code: "<script>" }, 403));
    expect((await login(fakeJar(), { email: "a@example.com", password: TEST_PW })).body).toEqual({ detail: "No." });
  });

  it("trades the emailed token for the session (tokens only in httpOnly cookies)", async () => {
    const jar = fakeJar();
    const tokens = tokenBody(5);
    fetchMock.mockResolvedValue(jsonResponse(tokens));

    const result = await verifyEmail(jar, { token: "t".repeat(43) });

    expect(result.status).toBe(200);
    expect(fetchMock.mock.calls[0]![0]).toBe("http://api.test:8000/auth/verify-email");
    expect(JSON.parse(fetchMock.mock.calls[0]![1].body)).toEqual({ token: "t".repeat(43) });
    expect(JSON.stringify(result.body)).not.toContain(tokens.refresh_token);
    expect(jar.store.get(ACCESS_COOKIE)).toBe("access-5");
  });

  it("passes the API's refusal of a used or expired link on", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: "This confirmation link is invalid or has expired." }, 400));
    const result = await verifyEmail(fakeJar(), { token: "t".repeat(43) });
    expect(result).toEqual({ status: 400, body: { detail: "This confirmation link is invalid or has expired." } });
  });

  it("refuses a malformed token without calling the API", async () => {
    expect((await verifyEmail(fakeJar(), { token: "short" })).status).toBe(400);
    expect((await verifyEmail(fakeJar(), {})).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("asks for a new link with the same answer for every address", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ verification_required: true, email: "a@example.com" }, 202));
    const result = await resendVerification(fakeJar(), { email: "a@example.com" });
    expect(result).toEqual({ status: 202, body: { verification_required: true } });
    expect(fetchMock.mock.calls[0]![0]).toBe("http://api.test:8000/auth/resend-verification");

    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: "x" }, 429, { "retry-after": "60" }));
    expect((await resendVerification(fakeJar(), { email: "a@example.com" })).status).toBe(429);
    expect((await resendVerification(fakeJar(), { email: "" })).status).toBe(422);
  });
});

describe("verifyMfa", () => {
  it("exchanges the cookie's MFA token plus the code for the session", async () => {
    const jar = fakeJar({ [MFA_COOKIE]: "mfa-token-123456" });
    fetchMock.mockResolvedValue(jsonResponse(tokenBody(7)));

    const result = await verifyMfa(jar, { code: "123456" });

    expect(result.status).toBe(200);
    expect(JSON.parse(fetchMock.mock.calls[0]![1].body)).toEqual({ mfa_token: "mfa-token-123456", code: "123456" });
    expect(jar.store.has(MFA_COOKIE)).toBe(false);
    expect(jar.store.get(ACCESS_COOKIE)).toBe("access-7");
  });

  it("asks to sign in again when the MFA cookie is gone", async () => {
    const result = await verifyMfa(fakeJar(), { code: "123456" });
    expect(result.status).toBe(401);
    expect(result.body.code).toBe("signin_expired");
  });

  it("requires exactly one of code / recovery code", async () => {
    const jar = fakeJar({ [MFA_COOKIE]: "t".repeat(20) });
    expect((await verifyMfa(jar, {})).status).toBe(422);
    expect((await verifyMfa(jar, { code: "123456", recovery_code: "r".repeat(20) })).status).toBe(422);
  });

  it("keeps the step open after a wrong code", async () => {
    const jar = fakeJar({ [MFA_COOKIE]: "t".repeat(20) });
    fetchMock.mockResolvedValue(jsonResponse({ detail: "The code is not valid." }, 401));
    const result = await verifyMfa(jar, { code: "000000" });
    expect(result.status).toBe(401);
    expect(jar.store.has(MFA_COOKIE)).toBe(true);
  });
});

describe("SSO", () => {
  it("adds an S256 challenge to the start URL and keeps the verifier in a cookie", async () => {
    const jar = fakeJar();
    fetchMock.mockResolvedValue(jsonResponse({ sso: true, start_url: "https://api.example.com/auth/sso/3/start" }));

    const result = await ssoDiscover(jar, { email: "user@corp.example" });

    const url = new URL(result.body.start_url as string);
    const verifier = jar.store.get(SSO_VERIFIER_COOKIE)!;
    expect(verifier.length).toBeGreaterThanOrEqual(43);
    expect(verifier.length).toBeLessThanOrEqual(128);
    expect(url.searchParams.get("exchange_challenge")).toBe(createHash("sha256").update(verifier).digest("base64url"));
    expect(JSON.stringify(result.body)).not.toContain(verifier);
  });

  it("reports no SSO without setting anything", async () => {
    const jar = fakeJar();
    fetchMock.mockResolvedValue(jsonResponse({ sso: false, start_url: null }));
    expect((await ssoDiscover(jar, { email: "user@corp.example" })).body).toEqual({ sso: false });
    expect(jar.store.size).toBe(0);
  });

  it("refuses a non-http start URL", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ sso: true, start_url: "javascript:alert(1)" }));
    expect((await ssoDiscover(fakeJar(), { email: "user@corp.example" })).status).toBe(502);
  });

  it("trades the one-time code (with the verifier) for the session and uses the verifier once", async () => {
    const jar = fakeJar({ [SSO_VERIFIER_COOKIE]: "v".repeat(64) });
    fetchMock.mockResolvedValue(jsonResponse(tokenBody(9)));

    const result = await ssoExchange(jar, { code: "c".repeat(30) });

    expect(result.status).toBe(200);
    expect(JSON.parse(fetchMock.mock.calls[0]![1].body)).toEqual({ code: "c".repeat(30), code_verifier: "v".repeat(64) });
    expect(jar.store.has(SSO_VERIFIER_COOKIE)).toBe(false);
    expect(jar.store.get(ACCESS_COOKIE)).toBe("access-9");
  });

  it("rejects a malformed code without calling the API", async () => {
    expect((await ssoExchange(fakeJar(), { code: "short" })).status).toBe(422);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("currentUser / logout", () => {
  it("returns the user, refreshing transparently", async () => {
    const jar = fakeJar({ [REFRESH_COOKIE]: "refresh-0" });
    fetchMock.mockImplementation(async (url: string) => (url.endsWith("/auth/refresh") ? jsonResponse(tokenBody(2)) : jsonResponse({ id: 1, email: "a@example.com", role: "OWNER" })));
    const result = await currentUser(jar);
    expect(result.status).toBe(200);
    expect(result.body.user).toMatchObject({ email: "a@example.com" });
    expect(jar.store.get(ACCESS_COOKIE)).toBe("access-2");
  });

  it("answers 401 with a session_expired code when the session is gone", async () => {
    const result = await currentUser(fakeJar());
    expect(result.status).toBe(401);
    expect(result.body.code).toBe("session_expired");
  });

  it("revokes the refresh token at the API and always clears the cookies", async () => {
    const jar = fakeJar({ [ACCESS_COOKIE]: "access-1", [REFRESH_COOKIE]: "refresh-1", [MFA_COOKIE]: "m" });
    fetchMock.mockResolvedValue(jsonResponse({}, 204));
    await logout(jar);
    const call = fetchMock.mock.calls.find(([u]) => String(u).endsWith("/auth/logout"))!;
    expect(JSON.parse(call[1].body)).toEqual({ refresh_token: "refresh-1" });
    expect(jar.store.size).toBe(0);
  });

  it("clears the cookies even when the API is down", async () => {
    const jar = fakeJar({ [ACCESS_COOKIE]: "access-1", [REFRESH_COOKIE]: "refresh-1" });
    fetchMock.mockRejectedValue(new Error("down"));
    const result = await logout(jar);
    expect(result.status).toBe(200);
    expect(jar.store.size).toBe(0);
  });
});

describe("register: terms", () => {
  it("refuses without accepting the terms, before calling the API", async () => {
    const result = await register(fakeJar(), { company_name: "Acme", email: "owner@acme.example", password: TEST_PW });
    expect(result.status).toBe(422);
    expect(result.body.detail).toMatch(/Terms of Service and Privacy Policy/);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("forgotPassword", () => {
  it("asks the API and answers the same for every address", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: "If an account uses this email address..." }, 202));
    const result = await forgotPassword(fakeJar(), { email: "a@example.com" });
    expect(result).toEqual({ status: 202, body: { requested: true } });
    expect(fetchMock.mock.calls[0]![0]).toBe("http://api.test:8000/auth/forgot-password");
  });

  it("explains when the server cannot send email, and refuses an empty address", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: "anything" }, 503));
    const result = await forgotPassword(fakeJar(), { email: "a@example.com" });
    expect(result.status).toBe(503);
    expect(result.body.detail).toMatch(/Ask your company's owner/);
    expect((await forgotPassword(fakeJar(), { email: "" })).status).toBe(422);
  });
});

describe("resetPassword", () => {
  const token = "t".repeat(43);

  it("sets the new password without signing in", async () => {
    const jar = fakeJar();
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }));
    const result = await resetPassword(jar, { token, new_password: TEST_PW });
    expect(result).toEqual({ status: 200, body: { reset: true } });
    expect(JSON.parse(fetchMock.mock.calls[0]![1].body)).toEqual({ token, new_password: TEST_PW });
    expect(jar.store.size).toBe(0);
  });

  it("gives one message for a bad, used or expired link and passes the password rule", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: "whatever the API says" }, 400));
    expect((await resetPassword(fakeJar(), { token, new_password: TEST_PW })).body.detail).toBe("This reset link is invalid or has expired. Ask for a new one.");
    expect((await resetPassword(fakeJar(), { token: "short", new_password: TEST_PW })).status).toBe(400);

    fetchMock.mockResolvedValueOnce(
      jsonResponse({ detail: [{ loc: ["body", "new_password"], msg: "Value error, Password must contain a number." }] }, 422),
    );
    expect((await resetPassword(fakeJar(), { token, new_password: "no-digits-here" })).body.detail).toBe("Password must contain a number."); // pragma: allowlist secret
  });
});
