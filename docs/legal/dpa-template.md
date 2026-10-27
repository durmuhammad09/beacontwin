# Data Processing Agreement - TEMPLATE

> **TEMPLATE - NOT REVIEWED. Needs review by a qualified lawyer before use.** This skeleton was written by
> engineering to list the facts a DPA needs about this software (GDPR Art. 28, UK GDPR, and the comparable
> obligations under Canada's PIPEDA / Quebec Law 25). It is **not legal advice**, has not been checked against any
> law, and must not be signed as is. Bracketed text is to be completed or replaced by counsel.

## Parties

- **Controller / Customer:** [customer legal name, address]
- **Processor / Provider:** [your company legal name, address, contact for privacy matters]

## 1. Subject matter and duration

The Provider processes personal data on behalf of the Customer to provide the Supply Chain Digital Twin service
under the [main agreement], for its duration plus the deletion period in section 9.

## 2. Nature and purpose

Hosting and operation of a supply-chain planning SaaS: storing the Customer's inventory, supplier, demand and order
data; user authentication (password, MFA, SSO, SCIM); security logging; alert notifications; optional AI analysis;
optional integrations configured by the Customer.

## 3. Categories of data subjects and personal data

See `docs/privacy/data-map.md` (attach as Annex 1): Customer staff (email, sign-in and security data, IP addresses
and user agents in the audit log), alert recipients (email), supplier contacts where suppliers are natural persons
(name, location). No special categories of data are intended to be processed. [Customer to confirm.]

## 4. Instructions

The Provider processes personal data only on the Customer's documented instructions, including the configuration
the Customer makes in the service (integrations, webhooks, AI provider choice, retention settings). [Clause on
unlawful instructions.]

## 5. Confidentiality

[Personnel confidentiality obligations.]

## 6. Security measures (Annex 2 - technical facts to verify)

- Tenant isolation: every business row carries the customer's id; database-level composite keys; automated tests.
- Encryption in transit (TLS, HSTS configurable); encrypted backups (Fernet / AES-128-CBC + HMAC); credentials
  (integration, SSO, MFA secrets) encrypted at rest; API keys and tokens stored as hashes.
- Access control: roles (Owner / Admin / Viewer), MFA (TOTP), SSO with enforcement, SCIM de-provisioning.
- Logging: audit log of every API request; IPs masked after the configured period.
- Data residency: one isolated regional stack per region (`docs/deployment.md`). [Hosting region for this customer:
  ...]
- [Organisational measures, incident response, penetration testing - to be completed.]

## 7. Subprocessors

The Customer authorises the subprocessors in `docs/legal/subprocessors.md` (Annex 3). [Notice period and objection
right.]

## 8. Assistance and data subject rights

Self-service tools: full company export (JSON / CSV, `POST /privacy/export`), user management, retention settings,
account deletion. [Assistance clause, fees.]

## 9. Deletion and return

- The Customer can export all its data at any time and schedule deletion of its account. Deletion takes effect
  after a grace period of [30] days (`DELETION_GRACE_DAYS`), during which the Customer can cancel.
- Production data is then hard-deleted; a deletion record without personal data is kept (company id, timestamps,
  row counts).
- Encrypted backups containing the data expire within [35] days after deletion (`BACKUP_RETENTION_DAYS`) and are
  never restored for a deleted customer.

## 10. Personal data breaches

[Notification timeline, e.g. without undue delay and within [48] hours of becoming aware; content of the notice.]

## 11. Audits

[Audit and information rights; reliance on certifications / reports.]

## 12. International transfers

[Transfer mechanism per region and per subprocessor - see Annex 3. For EU / UK customers hosted in the EU region,
state which subprocessors (if any) process data outside the region.]

## 13. Liability and precedence

[Per the main agreement.]

---

Annex 1: Data map (`docs/privacy/data-map.md`) - Annex 2: Security measures - Annex 3: Subprocessors
(`docs/legal/subprocessors.md`)
