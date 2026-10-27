# Personal data inventory (data map)

Version 3.2. Maintained by engineering; review whenever a table or column is added (the export and the account
deletion pick up new tables automatically, this document does not).

**Not legal advice.** The "legal basis" column holds placeholders for the controller / counsel to confirm. In the
customer relationship the customer is normally the **controller** and we are the **processor** for the data they put
into the service; for our own account management (billing contacts, security logs) we may act as controller.

## Where personal data lives

| Table.column | What | Data subjects | Purpose | Retention | Legal basis (placeholder) |
|---|---|---|---|---|---|
| `users.email` | sign-in email | customer staff | authentication, notifications | until the user is removed or the company is deleted | [contract] |
| `users.password_hash` | Argon2 hash | customer staff | authentication | as above; never exported or backed up | [contract] |
| `users.last_login_at`, `created_at` | timestamps | customer staff | security, licence counting | as above | [legitimate interest: security] |
| `users.mfa_*` | encrypted TOTP secret, hashed recovery codes, last used step | customer staff | MFA | as above; never exported or backed up | [contract / security] |
| `users.scim_external_id` | the IdP's id for the user | customer staff | provisioning | as above | [contract] |
| `refresh_tokens` | token id, expiry, revocation per user | customer staff | sessions | 7 days after expiry in practice; deleted with the user / company | [contract] |
| `audit_logs.ip_address` | client IP | customer staff, anyone calling the API | security, abuse prevention | masked to /24 (IPv4) or /48 (IPv6) after `ip_mask_after_days` (default 30); row deleted after `audit_log_retention_days` (default: kept) | [legitimate interest: security] |
| `audit_logs.user_agent` | browser / client string | as above | security | removed when the IP is masked | [legitimate interest: security] |
| `audit_logs.user_id`, `action`, `path`, `details` | who did what; `details` holds query strings, the API key id, and for failed sign-ins (rows without a company) the email typed | as above | security, accountability | company rows: `audit_log_retention_days`; rows without a company: `details` removed after `PRIVACY_IP_MASK_DAYS`, rows deleted after `SYSTEM_AUDIT_LOG_RETENTION_DAYS` (default 365) | [legitimate interest: security] |
| `alert_rules.recipients` | email addresses alerts are sent to | customer staff | notifications | until the rule is changed / deleted | [contract] |
| `alert_rules.webhook_url` | Slack / Teams incoming-webhook URL (a credential, not personal) | - | notifications | until changed; never exported | - |
| `alert_notifications.destination` | SHA-256 of the address / URL (pseudonymous) | customer staff | delivery log | `alert_retention_days` | [contract] |
| `scim_groups.display_name`, `external_id`; `scim_group_members` | IdP group names and membership | customer staff | role mapping | until the IdP removes them / company deleted | [contract] |
| `sso_configs` | IdP settings (issuer, client id, encrypted secret) | - (configuration) | SSO | until deleted | [contract] |
| `sso_events.data` | one-time sign-in state (nonce, PKCE verifier, request id, user id for a login code) | customer staff | SSO | minutes (deleted when used or expired) | [contract] |
| `company_domains.domain` | the company's email domain | - (organisation) | SSO / SCIM | until removed | [contract] |
| `api_keys.created_by`, `revoked_by`, `scim_tokens.*_by`, `*.created_by`, `acknowledged_by`, `resolved_by`, `triggered_by`, `updated_by` | user ids on business records | customer staff | accountability | with the record; nulled / deleted with the user's company | [contract] |
| `subscriptions.provider_customer_id` | pseudonymous id at Paddle / Stripe (the provider holds the billing contact) | customer billing contact | billing | until the company is deleted | [contract] |
| `suppliers.name`, `location`; `locations.city`; `integrations.settings` | business data; may identify a sole trader | supplier contacts | supply-chain planning | customer-controlled | [contract] |
| `webhook_endpoints.url`, `integrations` | customer-chosen endpoints / ERP accounts | - | integrations | customer-controlled; credentials never exported | [contract] |
| `supplier_contacts.email`, `name`, `last_login_at`, `invited_at`, `accepted_at` (3.9) | supplier portal users at the customer's suppliers | supplier staff | portal sign-in, PO emails | until the ADMIN erases the contact (`DELETE /supplier-contacts/{id}`), its supplier is deleted or the company is deleted | [contract / legitimate interest: purchasing] |
| `supplier_contacts.password_hash`, `invite_token_hash`; `supplier_portal_sessions` (3.9) | Argon2 hash, SHA-256 of the invitation, refresh token ids | supplier staff | authentication | as above; hashes never exported or backed up, sessions not backed up | [contract] |
| `purchase_order_events.actor_user_id`, `actor_contact_id`, `note` (3.9) | who changed an order and their note | customer and supplier staff | order history, accountability | with the order; the contact reference is nulled when the contact is erased | [contract] |

Tables not listed hold business data (products, stock, demand, orders, forecasts, snapshots) and no personal
data beyond the `created_by`-style user ids above. Demand imported from Shopify / ERPs is aggregated per product and
day; no end-customer names, addresses or order contents are stored.

## Outside the database

| Place | Personal data | Retention |
|---|---|---|
| Backups (`backups/*.scdtbk`, encrypted) | everything above except credentials | `BACKUP_RETENTION_DAYS` (default 35) via `py scripts/backup_db.py prune` |
| Company export ZIP | everything of the company except credentials | a temporary file, deleted after download (stale files removed by the nightly job after 1 hour); afterwards the customer's responsibility |
| Application logs | user / company ids, error classes; no emails, no request bodies (SQL parameters are hidden) | operator's log retention |
| Reverse proxy / load balancer logs | IPs, URLs | operator's configuration (keep short) |
| Rate-limit storage (`RATE_LIMIT_STORAGE_URI`) | client IP or API key prefix as a counter key | the rate-limit window (minutes) |
| LLM provider (if enabled) | the user's question and computed company facts | the provider's terms; see `docs/legal/subprocessors.md` |
| Email provider (SMTP) | recipient addresses, alert contents | the provider's terms |

## Rights requests (how-to)

| Request | How |
|---|---|
| Access / portability (whole company) | Owner: Privacy page or `POST /privacy/export` (ZIP of JSON + CSV). |
| Access (one user) | Operator: filter the export's `users`, `audit_logs` and `*_by` columns by the user id. |
| Rectification | The user changes their data; owners manage users under Administration. |
| Erasure (one user) | Owners deactivate the user; a full erasure of one user's rows is an operator task (null the `*_by` columns, delete their `audit_logs` and `refresh_tokens`, delete the `users` row). |
| Erasure (one supplier contact, 3.9) | ADMIN: `DELETE /supplier-contacts/{id}` (sessions deleted, history keeps the events without the person). |
| Erasure (whole company) | Owner: `POST /privacy/delete-account`; hard delete after `DELETION_GRACE_DAYS`, backups rotate out after `BACKUP_RETENTION_DAYS`. |
| Restriction | Deactivate the user / schedule deletion (the company is locked). |

## Cookies, consent and analytics (item 6)

- The product has **no analytics, tracking pixels, advertising or third-party scripts**.
- The Streamlit dashboard keeps the session (tokens, cached responses) in **server-side session state**; Streamlit's
  own technical cookies (XSRF protection, session routing) are **strictly necessary** and exempt from consent under
  the ePrivacy Directive / UK PECR / PIPEDA guidance. Streamlit's own usage statistics (on by default, sent from
  the browser to Streamlit's vendor) are switched **off** by `.streamlit/config.toml` (`gatherUsageStats = false`,
  shipped in the release) and by `--browser.gatherUsageStats=false` in `docker-compose.yml`; keep it off.
- The API sets **no cookies**; it uses bearer tokens and API keys in headers.
- **Future web frontend (Next.js):** it must load no analytics, session-replay or marketing script before the user
  opts in through a consent banner (opt-in for EU / UK, with "reject" as easy as "accept"; record the choice and
  its date; allow withdrawal from the footer). Strictly necessary cookies only (session, CSRF, the consent choice
  itself), `Secure`, `HttpOnly` where possible and `SameSite=Lax` or stricter. Any analytics tool chosen must be
  added to `docs/legal/subprocessors.md` and this document first.
