# BeaconTwin Data Processing Addendum (DRAFT TEMPLATE)

> **DRAFT - NOT YET REVIEWED BY A LAWYER. DO NOT SIGN OR PUBLISH.** For EU/UK business customers (GDPR Art. 28 / UK GDPR). It supersedes the earlier skeleton `dpa-template.md` in content; counsel decides which to keep.

**Placeholders in this file:** [CUSTOMER LEGAL NAME AND ADDRESS], [LEGAL ENTITY NAME], [REGISTERED ADDRESS], [HOSTING PROVIDER, REGION], [EMAIL / SMTP PROVIDER, REGION], [SUBPROCESSOR NOTICE PERIOD, e.g. 30 days], [SCC MODULE AND CLAUSE CHOICES], [UK ADDENDUM], [PRIVACY CONTACT], [EFFECTIVE DATE], [MAIN AGREEMENT NAME/DATE]

---

This Addendum forms part of the BeaconTwin Terms of Service or other agreement ([MAIN AGREEMENT NAME/DATE], the "**Agreement**") between **[CUSTOMER LEGAL NAME AND ADDRESS]** (the "**Customer**", controller) and **[LEGAL ENTITY NAME]**, [REGISTERED ADDRESS] ("**BeaconTwin**", processor). It applies when BeaconTwin processes personal data of the Customer subject to the GDPR, the UK GDPR or similar law. Terms such as "personal data", "controller" and "processor" have their GDPR meaning.

## 1. Subject matter, duration, nature and purpose

1.1 **Subject matter and purpose:** hosting and operating the BeaconTwin supply-chain digital-twin service for the Customer: storing the Customer's inventory, supplier, demand and order data; user authentication (password, MFA, SSO, SCIM); security logging; Customer-configured alerts and emails; optional AI analysis; optional integrations and webhooks configured by the Customer; backups and export.

1.2 **Duration:** the term of the Agreement plus the period needed to delete the data under section 10 (account-deletion grace period of 30 days by default, plus backup expiry, default 35 days).

1.3 **Nature of processing:** storage, retrieval, computation, transmission, backup and deletion.

## 2. Categories of data subjects and personal data

| Data subjects | Personal data |
|---|---|
| Customer's users (employees, contractors) | Name/email, role, password hash, MFA and SSO identifiers, sign-in timestamps, session data, IP address and user agent in the audit log, actions performed |
| Alert recipients | Email address |
| Supplier contacts (portal users) | Name, email, password hash, invitation and sign-in timestamps, notes on orders |
| Individuals named in business data (e.g. sole-trader suppliers) | Name, address or city where entered by the Customer |
| Billing contact | Billing contact data is held by Paddle/Stripe, not by BeaconTwin; BeaconTwin keeps a provider customer reference |

No special categories of data or payment card numbers are intended; the Customer shall not enter them. Demand imported from shops/ERPs is aggregated per product and day and holds no end-customer data. Full inventory: `docs/privacy/data-map.md` (Annex 1).

## 3. Roles

For the data in section 2 the Customer is controller and BeaconTwin is processor. BeaconTwin is independent controller of its own account administration, billing and security records, as described in its Privacy Policy.

## 4. Processor obligations

BeaconTwin shall:

4.1 process personal data only on the Customer's documented instructions, which are this Addendum, the Agreement and the Customer's use and configuration of the service (including integrations, webhooks, AI provider settings and retention settings); and inform the Customer if it believes an instruction infringes data-protection law;

4.2 ensure personnel authorised to process the data are bound to confidentiality;

4.3 implement the measures in Annex 2;

4.4 respect the conditions for engaging subprocessors (section 6);

4.5 taking account of the nature of processing, assist the Customer, through the self-service tools below and reasonable further help, in responding to data-subject requests: full export (`POST /privacy/export`, JSON and CSV), user deactivation, supplier-contact erasure, retention settings, account deletion; BeaconTwin will forward to the Customer any request it receives directly;

4.6 assist with security, breach notification, data protection impact assessments and prior consultation, considering the information available to it;

4.7 make available the information needed to show compliance and allow audits (section 9);

4.8 delete or return data as set out in section 10.

## 5. Customer obligations

The Customer has a lawful basis and has given any required notice for the data it enters and its instructions; is responsible for user roles and credentials; and shall not enter special categories of data or card numbers.

## 6. Subprocessors

6.1 The Customer gives general authorisation for the subprocessors in Annex 3 (kept in `docs/legal/subprocessors.md`).

6.2 BeaconTwin shall give [SUBPROCESSOR NOTICE PERIOD] notice of any addition or replacement. The Customer may object on reasonable data-protection grounds in that period; if not resolved, the Customer may terminate the affected service and receive a refund of prepaid unused fees.

6.3 BeaconTwin imposes data-protection obligations on subprocessors no less protective than this Addendum and remains liable for their performance.

6.4 Customer-directed destinations (the Customer's own ERP, shop, Slack/Teams webhook, webhook endpoint, identity provider) are not subprocessors.

## 7. International transfers

7.1 The Customer's workspace is hosted in the region where it was created ([HOSTING PROVIDER, REGION]); data is not replicated to other regions.

7.2 BeaconTwin is established in Pakistan and its personnel may access data from there for support and operations. For transfers of EU personal data to Pakistan or other countries without adequacy, the parties agree the Standard Contractual Clauses (Commission Decision 2021/914), [SCC MODULE AND CLAUSE CHOICES: Module 2 controller to processor; Module 3 for onward transfers to subprocessors], incorporated here by reference, with the details in the Annexes. For UK data, the [UK ADDENDUM / International Data Transfer Agreement] applies. [Counsel: complete, including docking clause, governing law, supervisory authority, and a transfer impact assessment for Pakistan.]

## 8. Personal data breach

8.1 BeaconTwin shall notify the Customer **without undue delay and, where feasible, within 48 hours** [lawyer: confirm period; internal process aims to enable the Customer to meet its 72-hour deadline] after becoming aware of a personal data breach, by email to the Owner's address.

8.2 The notice shall include, as far as known: the nature of the breach, categories and approximate numbers of data subjects and records, likely consequences, measures taken or proposed, and a contact point; further details follow as they become available.

8.3 BeaconTwin shall take reasonable steps to contain the breach and assist the Customer in its notifications. The Customer decides whether to notify authorities and individuals.

## 9. Audits

BeaconTwin shall make available on request relevant security documentation (policies for access control, backup and recovery, incident response, vendor management, change management, logging) and answer reasonable security questionnaires. BeaconTwin does not hold third-party security certifications (such as SOC 2 or ISO 27001). If the information does not satisfy the Customer, the Customer or an independent auditor bound by confidentiality may audit once per year (or after a breach) on [30] days' notice, at its own cost, during business hours, without access to other customers' data. [Counsel to confirm scope.]

## 10. Deletion and return

10.1 **Return:** during the term and in read-only mode the Owner can export all the company's data (JSON and CSV; credential-type fields are exported as "[redacted]"). Export is self-service and free.

10.2 **Deletion:** on account deletion by the Owner, the workspace is locked and permanently deleted after the grace period (default 30 days); all rows of the company are removed, and BeaconTwin keeps only a deletion log without personal data (former company id, region, dates, row counts). If the Customer's subscription ends without deletion, data is kept read-only and not deleted by the software until the Customer deletes the account or BeaconTwin deletes it under the Agreement.

10.3 **Backups:** encrypted backups containing the data expire on the backup schedule (default retention 35 days, in the same region), after which the data is no longer present. If a backup is restored, deletions made after the backup are re-applied before use.

10.4 BeaconTwin may retain data as required by law, informing the Customer, and continuing to protect it.

## 11. Liability and precedence

Liability under this Addendum is subject to the limits in the Agreement, except where law forbids. In a conflict about personal data this Addendum prevails over the Agreement; the SCCs prevail over both. [Counsel to confirm.]

## 12. General

Governing law and jurisdiction follow the Agreement, except where the SCCs require otherwise [counsel]. This Addendum remains in force while BeaconTwin processes the personal data.

Signed for the Customer: ____________ Name/Title/Date: ____________
Signed for BeaconTwin: ____________ Name/Title/Date: ____________

---

## Annex 1 - Description of processing (see sections 1 and 2)

Frequency: continuous during the term. Retention: see section 10 and the Privacy Policy. Sensitive data: none intended. Competent supervisory authority: [per SCCs].

## Annex 2 - Technical and organisational measures (derived from the software)

1. **Tenant isolation:** every business record is tied to the customer's company; the company is taken from the signed session, not the request; database keys and automated tests check cross-tenant access on every endpoint.
2. **Access control:** roles Owner, Admin, Buyer, Viewer enforced on the server for every request and read fresh from the database; API keys hashed with a secret, limited to Viewer/Admin scope, never Owner; supplier-portal tokens cannot open company endpoints.
3. **Authentication:** Argon2 passwords (10+ characters, letter and number); throttling after 5 failed attempts; access tokens 30 minutes, rotating refresh tokens (7 days) with reuse detection; token versioning to end all sessions; optional TOTP MFA with recovery codes; SSO via OIDC (PKCE, signed tokens) and SAML 2.0 (signature and replay checks) with enforcement; SCIM provisioning and de-provisioning; email verification on self sign-up.
4. **Encryption:** TLS in transit; integration credentials, SSO client secrets and MFA secrets encrypted at rest with application keys; hashes for API keys, SCIM tokens, recovery codes and invitation tokens; backups encrypted (Fernet: AES with HMAC) and, in the AWS deployment, stored in a private, versioned, KMS-encrypted bucket. [Disk/database encryption at rest depends on hosting: HOSTING PROVIDER to confirm; not verifiable from code.]
5. **Logging and monitoring:** audit log of requests with user, company and IP (masked after 30 days by default); sensitive query values redacted; application logs mask tokens, keys and emails and never record request bodies; optional Sentry and OpenTelemetry (off unless configured, without request bodies, headers, cookies, users); health checks.
6. **Network and application security:** per-IP rate limits; security headers; request-size limits; SSRF protection for webhooks, news feeds, geocoding and integrations (HTTPS only, public addresses only, no redirects); XML parsers refuse DTDs and entities; CSV exports neutralise spreadsheet formulas; API documentation endpoints off in production; dependency and container scanning in CI.
7. **Data residency:** one independent stack per region (own database, backups, keys, providers); cross-region sign-in refused; no cross-region replication.
8. **Backup and recovery:** daily encrypted logical backups without credentials, retained 35 days by default, restore tested in CI; recovery targets RPO 15 minutes (point-in-time) / 24 hours (logical), RTO 4 hours (internal targets, not guarantees).
9. **AI processing:** by default no external AI provider. If enabled, only the question and computed company facts are sent; fields about people removed and emails, IPs and phone numbers masked; HTTPS only; keys never logged; answers number-checked; customer can disable per company.
10. **Privacy controls:** company export; configurable retention and IP masking; deletion with grace period; unconfirmed sign-ups removed after 72 hours; supplier contact erasure.
11. **Organisational:** documented policies for access control, change management, incident response, vendor management and backup/DR; secrets from environment variables only, with scanning to keep them out of the repository; [staff confidentiality, training, background checks, penetration testing: owner to complete; not verifiable from code].

## Annex 3 - Authorised subprocessors

| Subprocessor | Service | Data | Location | Used when |
|---|---|---|---|---|
| [HOSTING PROVIDER, REGION] | Hosting, database, backups | all | [ ] | always |
| [EMAIL / SMTP PROVIDER, REGION] | Email delivery | recipient emails, email content | [ ] | when email is used |
| Paddle (merchant of record) [confirm entity] | Online billing | billing contact (collected by Paddle), plan, seats | [ ] | when the Customer buys online |
| Stripe [if used] | Billing | as above | [ ] | if enabled |
| Anthropic [if enabled] | Optional AI answers | question, computed company facts (redacted of personal data) | [ ] | only if enabled for the region and not disabled by the Customer |
| OpenAI [if enabled] | Same | same | [ ] | same |
| Geocoder (OpenStreetMap Nominatim or other) [if enabled] | Address to coordinates | address text | [ ] | only if enabled and the Customer uses geocoding |
| [Log/monitoring, Redis/cache, error tracking providers, if used] | Operations | technical data | [ ] | if used |

Local Ollama models run by BeaconTwin are part of hosting, not a separate subprocessor.
