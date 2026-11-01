# BeaconTwin Privacy Policy (DRAFT)

> **DRAFT - NOT YET REVIEWED BY A LAWYER. DO NOT PUBLISH.** Every statement is drawn from the software's behaviour (see README, `core/privacy.py`, `docs/privacy/data-map.md`). Bracketed items need completion by counsel or the owner.

**Placeholders in this file:** [LEGAL ENTITY NAME], [REGISTERED ADDRESS], [EFFECTIVE DATE], [HOSTING PROVIDER, REGION], [EMAIL / SMTP PROVIDER, REGION], [LOG / MONITORING PROVIDER, if any], [PRIVACY CONTACT, if different], [DATA PROTECTION OFFICER / EU AND UK REPRESENTATIVE, if required], [LOCAL-LAW NOTES FOR PAKISTAN], [SUBPROCESSOR TABLE ROWS]

---

## 1. Who we are

1.1 This policy explains how BeaconTwin ("**we**") handles personal data. We are [LEGAL ENTITY NAME], [REGISTERED ADDRESS], Shaheed Benazirabad, Sindh, Pakistan. Contact: beacontwin.sales@gmail.com (WhatsApp +92 304 8230266). [PRIVACY CONTACT / DPO / EU AND UK REPRESENTATIVE if required.]

1.2 It applies to (a) visitors to our website, (b) people who sign up for or use BeaconTwin on behalf of a customer, and (c) people whose details a customer puts into BeaconTwin.

## 2. Our two roles

- **Controller** for account and billing data (who signs up, their sign-in security data, billing and sales contacts, website visits and our own communications). We decide why and how this is used.
- **Processor** (acting on the customer's instructions) for the **customer's business data** entered into the service (products, suppliers, stock, orders and so on), including any personal data in it, such as supplier contacts' names and emails. The customer is the controller of that data; our customer terms and (for EU/UK customers) the Data Processing Addendum govern it. If you are a supplier contact or a customer's employee and want to see or change data a customer holds, contact that customer first; we will help them respond.

## 3. What data we collect

**3.1 Account and user data (we are controller).**
- Name of the company and the sign-in email of each user; users' roles and activity timestamps (created, last sign-in).
- A password stored only as an Argon2 hash (never the password itself); for multi-factor authentication, an encrypted TOTP secret, hashed recovery codes and the last-used code step; sessions (refresh token identifiers and expiry).
- If the customer uses single sign-on or SCIM: the identity provider's user ID and group names/membership.
- Email verification: a one-time token (only its hash is stored) emailed to the sign-up address.

**3.2 Security and audit data (controller for our own security; also processor-held within a workspace).** Every request to the API is recorded in an audit log: the user and company, the action and path, the time, the client **IP address** and **browser/client string (user agent)**, and the query string with sensitive values replaced by "[redacted]" (such as tokens, codes, emails and SAML fields). Failed sign-in attempts with no company record the email that was typed, the IP and user agent. Rate-limit counters hold an IP address or API-key prefix for a few minutes.

**3.3 Billing data.** Plan, seat count, subscription status, trial and paid-period dates, and the payment provider's customer reference. For invoiced customers, the invoice details and payment records we keep for accounting. **Card and payment details are entered on the payment provider's hosted pages and never reach our systems.** The provider (Paddle, as merchant of record) holds the billing contact and payment data.

**3.4 Customer business data (we are processor).** Products, suppliers, locations, stock levels and movements, demand history, bills of materials, purchase orders, forecasts, scenarios, settings, alert rules and recipient emails, supplier-portal contacts (name, email, last sign-in), notes users type, and imported files. When connected, data pulled from the customer's ERP or shop (for example Shopify): locations, products and SKUs, inventory, and **demand aggregated per product and day** (we do not store the shop's end customers' names, addresses or order contents). Integration credentials are stored encrypted.

**3.5 Website and sales contacts.** If you email or WhatsApp us, we receive what you send (name, contact details, message). Our public pages set no analytics or advertising tracking (section 10).

We do not intend to collect special categories of personal data (such as health, biometric or political data) or payment card numbers. Please do not enter them.

## 4. Why we use data, and our legal bases

| Purpose | Data | Legal basis (GDPR / UK GDPR) |
|---|---|---|
| Create and run the account, authenticate users, provide the service | account, session, MFA/SSO data | Contract (Art. 6(1)(b)) |
| Billing, invoicing, tax and accounting records | billing data | Contract; legal obligation (Art. 6(1)(c)) |
| Security, fraud and abuse prevention, audit logs, rate limiting, incident response | audit log, IPs, user agents | Legitimate interests (Art. 6(1)(f)): protecting the service and customers |
| Service emails (verification, alerts the customer configured, monthly summary email to Owners/Admins, invitations, support) | email addresses | Contract; legitimate interests |
| Answer your sales or support request | contact details | Legitimate interests; steps before a contract |
| Improve reliability (error and performance monitoring, if enabled) | technical data without request bodies | Legitimate interests |
| Process customer business data for the customer | customer data | On the customer's instructions (processor) |
| Comply with law, enforce our terms | as needed | Legal obligation; legitimate interests |

We do not sell personal data. We do not use personal data for advertising or to train AI models. We do not make decisions about individuals based solely on automated processing.

**Pakistan and other countries.** For customers and users in Pakistan we handle personal data under the Constitution's and any applicable data-protection and electronic-crime laws in force, and in line with the principles above (lawful, fair, limited to purpose, secure, kept no longer than needed). [LOCAL-LAW NOTES FOR PAKISTAN: counsel to state the current position on a personal data protection statute, registration, cross-border transfer and breach-notification duties.] For Canada and US states, we will follow applicable privacy laws (such as PIPEDA, Quebec's Law 25, and state laws) as they apply to us. [Counsel to confirm.]

## 5. Who we share data with

We share data only where needed to run the service, always under contract, and never for advertising. Categories and the current list ("subprocessors") are:

| Recipient | Purpose | Data | Location | Transfer safeguard |
|---|---|---|---|---|
| [HOSTING PROVIDER, REGION] | Hosting of the application, database and backups | all data | [REGION] | [ ] |
| [EMAIL / SMTP PROVIDER, REGION] | Sending verification, alert, invitation and summary emails | recipient email, email content | [ ] | [ ] |
| Paddle (merchant of record) [confirm legal entity] | Online subscription payment, tax and invoices | billing contact and payment details (collected by Paddle directly); we send plan, seats and our company reference | [per Paddle's terms] | [ ] |
| Stripe [only if used] | Same, if enabled | as above | [ ] | [ ] |
| Ollama (self-hosted model run by us) | AI answers (default optional provider) | see section 8 | part of our hosting | n/a |
| Anthropic / OpenAI [only if enabled for the region] | Optional AI answers | see section 8 | [ ] | [ ] |
| OpenStreetMap Nominatim or other geocoder [only if enabled] | Map coordinates from addresses | the address text | [ ] | [ ] |
| [LOG / MONITORING PROVIDER, if any]; Sentry / OpenTelemetry collector [only if enabled] | Error and performance monitoring | technical data, no request bodies, headers, cookies or users; secrets and emails masked | [ ] | [ ] |
| [Rate-limit / cache provider, e.g. managed Redis, if any] | Rate limiting | IP or key prefix as a counter key | [ ] | [ ] |

Also: **customer-directed transfers.** When a customer connects an ERP/shop, a Slack or Teams webhook, its own webhook endpoint or its identity provider, data flows to those systems on the customer's instruction and they are not our subprocessors. We may disclose data to authorities where legally required, and to advisers or a buyer of our business under confidentiality. Public feeds (weather and disaster alerts) are downloaded by our servers; **no customer data is sent to them**.

## 6. International transfers

6.1 Each customer's workspace is hosted in one region (for example EU, North America, UK, Canada), set when the company registers, and **data does not move between regions**: each region has its own database, backups, keys and providers, and a stack rejects sign-in for another region's company. [HOSTING PROVIDER, REGION.]

6.2 We are based in Pakistan, and our staff may access data from Pakistan for support and operations. For EU/UK personal data this is a transfer to a country without an adequacy decision; we rely on [Standard Contractual Clauses / UK Addendum / other mechanism: counsel to confirm]. Transfers to subprocessors are covered by [ ]. Optional hosted AI providers (section 8) may process data in other countries.

## 7. How long we keep data

| Data | Retention |
|---|---|
| Account, user and customer business data | While the account is active. On account deletion: locked immediately, **permanently deleted after a 30-day grace period** (unless the Owner cancels). |
| Unconfirmed self sign-ups | Company and user deleted after **72 hours** if the email was never confirmed. |
| Email verification link | Works once; expires after 24 hours (default). |
| Sessions | Refresh tokens last 7 days; access tokens 30 minutes. |
| Audit log (company) | IP addresses are **masked after 30 days by default** (to /24 for IPv4 or /48 for IPv6) and browser strings removed; the customer's Owner can set audit-log retention (no less than 90 days) and deletion. Default: log rows kept until the customer sets a limit. |
| Audit log with no company (failed sign-ins) | Typed email removed when the IP is masked (30 days by default); rows deleted after 365 days. |
| Demand history, resolved alerts | Customer sets retention (minimum 180 and 30 days respectively); default is to keep. |
| Alert delivery log | Stores only a hash of the address; kept for the alert retention period. |
| Webhook delivery log | 30 days. |
| External risk events from public feeds | 30 days after they end. |
| Export file | A temporary file deleted after download; stale ones removed within an hour. |
| Backups | Encrypted; kept 35 days by default, so deleted data leaves backups within about 35 days of deletion. |
| Company deletion log | Former company id, region, dates, row counts (no personal data); kept [ ]. |
| Billing and tax records | As required by law [lawyer: state period]. |
| Application logs | Contain user/company ids and error classes, not emails or request bodies; kept [ ] days by the hosting setup. |
| Proxy / load balancer logs | IPs and URLs, kept by our hosting configuration for [ ] days. |

## 8. AI features: what is sent

8.1 By default the AI analyst gives answers computed by the service's own rules inside our stack; **nothing is sent to an AI provider**.

8.2 If the operator enables an AI provider for a region, and the customer has not turned it off in Settings, the service sends the provider only: the user's question, and the facts already computed for that company (for example stock, risk and supplier figures), or the results of tools the service runs for that company. The provider never gets database access. Before sending, the service **drops fields about people** (emails, user ids, user names, notes, IP addresses, user agents, ledger reference ids) and **masks emails, IP addresses and phone numbers** in remaining text. **Product, supplier, location and lot names are business data and are sent**, because answers need them. Requests go over HTTPS; provider keys are never logged. Prompts are not logged unless a debug setting is on (redacted if so).

8.3 Providers the software supports: a local Ollama model run by us (data stays on our infrastructure); Anthropic; OpenAI. Their use is limited to those enabled for the customer's region [OWNER: state which, if any, are enabled]. Each customer's Owner or Admin can disable AI narration, tool calling, or the provider. If a customer's chosen provider is not available, they get the rule-based answer and nothing is sent elsewhere. A built-in check rejects AI answers containing numbers not in the supplied facts.

8.4 We do not use customer data to train models. [Counsel/owner: confirm provider terms for each enabled provider on retention and training.]

## 9. Security

The software provides these measures (we do not hold SOC 2, ISO 27001 or other certifications):

- **Isolation:** every record is tied to its company; the company comes from the signed-in session, never the request; automated tests check every endpoint for cross-tenant access.
- **Authentication:** Argon2 password hashing; minimum password rules; sign-in throttling (lock-out after 5 wrong passwords with growing delays); short-lived access tokens, rotating refresh tokens with reuse detection; optional TOTP multi-factor authentication; SSO (OIDC and SAML) with enforcement; SCIM de-provisioning; session revocation on password change.
- **Access control:** four roles (Owner, Admin, Buyer, Viewer) checked on the server for every request.
- **Encryption:** TLS in transit (HSTS configurable); integration credentials, SSO client secrets and MFA secrets encrypted at rest; API keys, recovery codes and SCIM tokens stored only as hashes; backups encrypted. [HOSTING PROVIDER: state whether database/disk encryption at rest is enabled; not verified from code.]
- **Session cookies** are HttpOnly, so scripts in the page cannot read them.
- **Monitoring:** audit log of every request; rate limiting; logs mask tokens, keys and emails.
- **Backups:** daily encrypted backups without credentials, stored in the same region; restore tests.
- **Web protections:** security headers, request-size limits, protection against server-side request forgery for webhooks and feeds, and XML attack protections.
- **Incident response:** a documented process; affected customers are told without undue delay.

No system is completely secure.

## 10. Cookies and similar technologies

The public website and the app set **only strictly necessary cookies**, and **no analytics, advertising, tracking, session-replay or third-party scripts**. We have verified the application code for this; Streamlit's usage statistics (internal dashboard) are switched off.

| Name | Purpose | Lifetime | Notes |
|---|---|---|---|
| `scdt_at` | Access token for the signed-in session | about 30 minutes | HttpOnly, Secure (in production), SameSite as configured |
| `scdt_rt` | Refresh token to renew the session | up to 7 days | HttpOnly; sent only to the sign-in/refresh/logout endpoints |
| `scdt_mfa` | Holds a short-lived token between password and MFA code steps | minutes | HttpOnly, SameSite=Strict, path `/api/auth` only |
| `scdt_sso` | Binds a single-sign-on login to the browser that started it | 10 minutes | HttpOnly, SameSite=Strict, path `/api/auth` only |

The app also remembers your light/dark theme choice in your browser's local storage (not a cookie, never sent to us) [verify storage key before publication]. Because these are strictly necessary for the service you request, they do not need consent under the ePrivacy rules; if we ever add analytics we will first add a consent banner and update this policy. The public site loads its font from our own server, not from Google.

## 11. Your rights

11.1 Depending on where you live (for example under the GDPR/UK GDPR) you may have the right to access, correct, delete, restrict, port and object to the processing of your personal data, to withdraw consent where we rely on it, and to complain to a data-protection authority. Similar rights exist under other laws. [Counsel to tailor for Pakistan, Canada and US states.]

11.2 **How:** email beacontwin.sales@gmail.com. We will reply within one month (GDPR) or as the applicable law requires, and may need to verify your identity. If your data is customer business data, we will refer you to or help that customer, who controls it.

11.3 **Self-service for customers:** an Owner can export all the company's data (JSON and CSV), change retention and IP-masking settings, deactivate users, erase a supplier contact (Admin), and delete the account.

## 12. Children

The service is for businesses and is not directed at anyone under 18. We do not knowingly collect children's data. If you think we have, tell us and we will delete it.

## 13. Changes to this policy

We will post changes here with a new effective date and, for material changes, tell Owners by email or in the service [NOTICE PERIOD].

## 14. Contact

[LEGAL ENTITY NAME], [REGISTERED ADDRESS], Shaheed Benazirabad, Sindh, Pakistan. Email: beacontwin.sales@gmail.com. WhatsApp +92 304 8230266.

*Effective date: [EFFECTIVE DATE]*
