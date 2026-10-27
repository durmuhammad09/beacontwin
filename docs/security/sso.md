# Single sign-on (OIDC / SAML), MFA and SCIM provisioning (3.1)

This guide is for the account **owner** and the customer's identity team. Everything below is also available in
the dashboard under **Security** (owners see the SSO part).

## 0. Server prerequisites (operator)

| Setting | Purpose |
|---|---|
| `SSO_ENCRYPTION_KEY` | Fernet key that encrypts OIDC client secrets and users' TOTP secrets. Required for MFA and for OIDC providers with a client secret. Generate: `py -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Keep it in a vault, never next to backups. |
| `SSO_ENCRYPTION_KEY_OLD` | Previous key(s) during a rotation (comma separated). Then run `core.sso.reencrypt_all(db)` once and remove them. |
| `SSO_SP_BASE_URL` | Public **https** URL of the API, e.g. `https://api.example.com`. All redirect / ACS / SCIM URLs below are built from it. |
| `SSO_DASHBOARD_URL` | Where the browser goes after sign-in, e.g. `https://app.example.com`. |
| `SSO_CLOCK_SKEW_SECONDS` | Allowed clock difference with the IdP (default 120, max 300). |
| `MFA_ISSUER_NAME`, `MFA_MAX_FAILURES` | Name shown in authenticator apps; wrong codes per user per 15 minutes before the MFA step locks (default 10). |

The server needs outbound HTTPS to the OIDC provider (discovery, JWKS, token endpoint) and DNS to check TXT
records. SAML needs no outbound call.

## 1. Verify your email domain

1. `POST /sso/domains {"domain": "example.com"}` (or Security → Domains → Add).
2. Publish the returned TXT record: name `_scdt-verification.example.com`, value `scdt-verification=<token>`.
3. `POST /sso/domains/{id}/verify` (Check DNS). DNS changes can take minutes to hours.

Rules: public mailbox domains (gmail.com, outlook.com, ...) are refused; a domain can be verified by **one**
company only. Only verified domains route sign-ins to your IdP, and SSO / SCIM only ever sign in or create
users whose email is in one of your verified domains. A user who already belongs to another company is never
linked to yours.

## 2. Add an identity provider

### OpenID Connect (recommended for Entra ID, Okta, Google Workspace)

Register a **web** application at the IdP with redirect URI `<SSO_SP_BASE_URL>/auth/sso/oidc/callback`, scopes
`openid email profile`, then create the config:

```json
POST /sso/configs
{"protocol": "OIDC", "name": "Entra ID", "issuer": "<issuer>", "client_id": "<client id>",
 "client_secret": "<secret>", "default_role": "VIEWER", "jit_provisioning": false}
```

| IdP | issuer | Notes |
|---|---|---|
| Microsoft Entra ID | `https://login.microsoftonline.com/<tenant id>/v2.0` | App registrations → New registration → Web redirect URI. Certificates & secrets → client secret. Use the **tenant-specific** issuer (not `common`). Add the optional `email` claim (Token configuration) or map `preferred_username`: `"attribute_mapping": {"email": "preferred_username"}`. |
| Okta | `https://<your-org>.okta.com` (org server) or `https://<your-org>.okta.com/oauth2/default` | Applications → Create App Integration → OIDC → Web Application; sign-in redirect URI as above; assign the users / groups. |
| Google Workspace | `https://accounts.google.com` | Google Cloud console → APIs & Services → Credentials → OAuth client ID → Web application; authorised redirect URI as above. Restrict the OAuth consent screen to *Internal*. |

The discovery document is read from `<issuer>/.well-known/openid-configuration` (override with
`discovery_url`). The id_token must be signed with an asymmetric key (RS/PS/ES 256-512) from the provider's
JWKS; `iss` must equal the configured issuer exactly, `aud` must contain the client id, the `nonce` must be the
one we sent, and `exp`/`iat`/`nbf` must be within the clock skew. A token with `email_verified: false` is refused.

### SAML 2.0 (any IdP)

Create the config from the IdP's metadata (fills the entity id, SSO URL and signing certificate):

```json
POST /sso/configs
{"protocol": "SAML", "name": "Okta SAML", "metadata_xml": "<EntityDescriptor ...>"}
```

or give `issuer` (IdP entity id), `idp_sso_url` (HTTP-Redirect SSO URL) and `idp_certificates` (PEM). The
response shows what to enter at the IdP:

| IdP field | Value |
|---|---|
| ACS / Single sign-on URL / Reply URL | `<SSO_SP_BASE_URL>/auth/sso/saml/acs` |
| Audience / SP entity id / Identifier | `<SSO_SP_BASE_URL>/auth/sso/saml/<config id>/metadata` (also our SP metadata URL) |
| NameID format | EmailAddress (or map an attribute: `"attribute_mapping": {"email": "<attribute name>"}`) |
| Signing | Sign the assertion and/or the response with SHA-256 or better |

Only SP-initiated sign-in is supported: an IdP-initiated (unsolicited) response is refused. AuthnRequests are
not signed and encrypted assertions are not supported (TLS protects the transport).

## 3. Signing in

The user chooses **Sign in with SSO** and enters their email. `POST /auth/sso/discover` answers only whether the
email's verified domain has SSO; the browser then goes to `GET /auth/sso/{config_id}/start`, the IdP, and back.
The API hands the dashboard a one-time code (`?sso_code=`, 60 seconds) which it exchanges with
`POST /auth/sso/exchange` for the normal access + refresh tokens; no token ever appears in a URL. API clients can
bind the code to themselves by sending `exchange_challenge` (base64url SHA-256 of a random verifier) to `start`
and the `code_verifier` to `exchange`.

Users created by SCIM or at first SSO sign-in (`jit_provisioning`, off by default) have no password. JIT users
get `default_role` (VIEWER or ADMIN, never OWNER).

## 4. Enforcing SSO and the break-glass owner

1. Every owner who must keep password access turns on MFA (Security → Two-step verification, or
   `POST /auth/mfa/enroll` then `/auth/mfa/activate`).
2. `PUT /sso/break-glass/{user_id} {"enabled": true}` for at least one such owner.
3. `PUT /sso/enforcement {"enforce": true}`.

While enforced, password sign-in answers 403 "requires single sign-on" for everyone except break-glass owners,
who always get the MFA step. Switching it on revokes everyone else's refresh tokens (they sign in again through
the IdP; access tokens already issued run out within 30 minutes). Enforcement cannot be switched on without an active provider and a break-glass
owner with MFA, and the last break-glass owner cannot be removed, demoted, deactivated or turn MFA off while it
is on. Deactivating every provider lifts enforcement.

## 5. SCIM provisioning (Entra ID, Okta)

1. `POST /sso/scim-tokens {"name": "Entra provisioning"}` → copy `token` (shown once) and `scim_base_url`
   (`<SSO_SP_BASE_URL>/scim/v2`). Tokens expire after 365 days by default; rotate with
   `POST /sso/scim-tokens/{id}/rotate`, revoke with `DELETE`.
2. **Entra ID**: Enterprise application → Provisioning → Automatic. Tenant URL = `scim_base_url`, Secret token =
   the token. Attribute mappings: `userPrincipalName` (or `mail`) → `userName`, `Switch([IsSoftDeleted], ...)` →
   `active`, `objectId` → `externalId`. Provision groups if you use group roles.
3. **Okta**: the app → General → enable SCIM provisioning → Provisioning → Integration: SCIM connector base URL =
   `scim_base_url`, unique identifier field `userName`, actions Push New Users / Push Profile Updates / Push Groups,
   authentication mode *HTTP Header* with the token. Then To App: enable Create, Update and Deactivate.
4. Map IdP groups to roles: `GET /sso/scim-groups`, then `PATCH /sso/scim-groups/{id} {"role": "ADMIN"}`
   (VIEWER, ADMIN or null). Members of an ADMIN-mapped group are ADMIN, other members VIEWER. SCIM never grants
   OWNER and cannot modify owner accounts (they are managed in the application).

Supported: `/Users` (GET with `filter=userName eq "..."` / `externalId eq "..."`, `startIndex`, `count`; POST,
PUT, PATCH, DELETE), `/Groups` (same, filter `displayName eq "..."`), `/ServiceProviderConfig`, `/ResourceTypes`,
`/Schemas`. `userName` must be an email in a verified domain. Deactivation (`active: false` or DELETE) revokes
the user's refresh tokens and the user's existing access tokens are refused from the next request on. Users are
deactivated, never deleted. Not supported: bulk, sort, ETags, password changes.

## 6. MFA for password users

`POST /auth/mfa/enroll {password}` returns the secret and an `otpauth://` URI (show it as a QR code);
`POST /auth/mfa/activate {code}` turns MFA on and returns 10 recovery codes (shown once, each usable once). Sign-in
then answers `{"mfa_required": true, "mfa_token": ...}`; finish with `POST /auth/mfa/verify {mfa_token, code}` (or
`recovery_code`). A code is never accepted twice; `MFA_MAX_FAILURES` wrong codes lock the step for 15 minutes.
`POST /auth/mfa/disable {password, code|recovery_code}`, `POST /auth/mfa/recovery-codes {password, code}`.
