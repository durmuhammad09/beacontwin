# Legal documents

**Published:** the Terms of Service and Privacy Policy were published on the website at /terms and /privacy, effective 2 November 2026, without a lawyer review (owner decision). The served copies are in `web/content/legal/` and must stay identical to `terms-of-service.md` and `privacy-policy.md` here (a test checks this). When you change one, copy it to the other and update the effective date.

The other files here (`data-processing-addendum.md`, `dpa-template.md`, `subprocessors.md`) are still drafts not reviewed by a lawyer and are available to customers on request only. The documents were written from what the software actually does.

## Files

| File | What it is |
|---|---|
| `terms-of-service.md` | B2B subscription terms (accounts and roles, trial, plans, fees, bank transfer and Paddle, read-only mode, acceptable use, data ownership, AI, termination, liability, governing law). |
| `privacy-policy.md` | Public privacy policy: controller/processor roles, data collected, legal bases, sharing, transfers, retention, AI data flow, security, cookies, rights. |
| `data-processing-addendum.md` | DPA template for EU/UK business customers, with the technical measures (Annex 2) and subprocessors (Annex 3). |
| `subprocessors.md`, `dpa-template.md` | Older engineering templates (pre-existing). `data-processing-addendum.md` is the fuller version; counsel decides which to keep and should keep `subprocessors.md` in step. |

Engineering sources used: `README.md` (Security model, Privacy/GDPR, Billing, AI analyst, Backups, Observability), `docs/privacy/data-map.md`, `docs/security/*`, `core/privacy.py`, `web/lib/cookie-names.ts`, `web/lib/server/session.ts`, `web/lib/marketing.ts`.

## Placeholders to fill (all files)

- `[LEGAL ENTITY NAME]` and `[REGISTERED ADDRESS]` (no company form is known yet)
- `[EFFECTIVE DATE]`
- `[HOSTING PROVIDER, REGION]`
- `[EMAIL / SMTP PROVIDER, REGION]`
- `[LOG / MONITORING PROVIDER, if any]`, rate-limit/cache provider, and Sentry/OpenTelemetry (only if enabled)
- `[GOVERNING LAW AND COURTS]`, `[ARBITRATION / DISPUTE FORUM, if any]`
- `[LIABILITY CAP AMOUNT/MULTIPLE]`
- `[NOTICE PERIOD FOR CHANGES]`, `[SUBPROCESSOR NOTICE PERIOD]`, `[PAYMENT TERM]`
- `[PAYMENT DETAILS FOR BANK TRANSFER]`
- `[SUPPORT HOURS AND CHANNEL, if promised]`
- `[RETENTION PERIOD AFTER LAPSE]` (terms 8.4)
- `[LOCAL-LAW NOTES FOR PAKISTAN]`, `[PRIVACY CONTACT]`, `[DATA PROTECTION OFFICER / EU AND UK REPRESENTATIVE, if required]`
- `[SCC MODULE AND CLAUSE CHOICES]`, `[UK ADDENDUM]`
- Subprocessor table rows and which AI/geocoding/billing providers are really enabled per region

## Questions for the lawyer

1. Which entity form should be set up in Pakistan (sole proprietor, SMC-Private, Private Limited), and does it affect liability and the contracting party?
2. Governing law and forum: Pakistan law and Sindh courts for Pakistani customers; what for the USA, Canada and EU? Arbitration? Mandatory local rules (consumer, data, VAT) that override?
3. Pakistan data protection: is there a personal data protection law in force, with registration, cross-border transfer rules or breach duties? What must the privacy policy say?
4. Sales tax on services in Sindh/Pakistan and withholding tax: how should invoices, "prices exclude tax" and withholding be worded? Does a bank-transfer customer need a tax invoice format?
5. EU/UK transfers: with staff in Pakistan, which transfer mechanism (SCCs Module 2 and 3, UK Addendum) and is a transfer impact assessment needed? Is an EU/UK Article 27 representative required once EU customers exist?
6. Is the 48-hour breach-notice commitment in the DPA wise, given the 72-hour regulator deadline? (Internal process says "without undue delay".)
7. Is "no SLA, no certification" acceptable wording, and may we mention backup/recovery targets (RPO/RTO) at all? (Draft recommends not promising them.)
8. Limitation of liability and indemnities: enforceable in each target law? Appropriate cap?
9. Refunds and Paddle: how do the Paddle merchant-of-record terms and our own refund text interact? Is a reseller/MoR clause needed?
10. Read-only mode and deletion: terms 8.4 lets us delete a lapsed workspace after notice. The software never does this automatically. Keep, change period, or remove?
11. AI: for each optional external provider (Anthropic, OpenAI) confirm retention and no-training terms, and the wording about redaction. Business names (products, suppliers) are sent; is that acceptable disclosure?
12. Do we need a cookie notice/banner? The draft says only strictly necessary cookies exist and the theme preference is in local storage; confirm this is exempt in the EU, UK, Canada and Pakistan.
13. Roles: the terms and policy list Owner, Admin, Buyer and Viewer (the code has a fourth role, Buyer, beyond the three the brief named). Confirm the wording.
14. Founding-customer discount (50% for 12 months for the first 10 customers): should this be in the terms or only in a signed order form?
15. Supplier-portal users: customers' suppliers' staff are customer-invited users. Is the customer alone responsible for their notice and legal basis? Any extra wording?
16. Limits on customer data: terms say special-category data and card numbers must not be entered. Is a stronger prohibition or warranty needed?
17. Governing law of DPA and the order of precedence with SCCs.

## Statements in the drafts that could NOT be verified from the code

- Whether the database and disks are **encrypted at rest** (depends on the hosting provider).
- The actual **hosting provider, region, SMTP provider, log provider** and which AI/geocoding/Paddle/Stripe settings are used in production.
- That optional external AI providers are even enabled; their retention and training terms.
- Where the light/dark **theme preference** is stored: the app uses the `next-themes` library, which by default uses browser local storage; the storage key was not checked.
- Cookie lifetimes are derived from token lifetimes (about 30 minutes access, up to 7 days refresh); `Secure` and `SameSite` depend on deployment config (`cookieSettings()`).
- The trial plan (Growth by default in the code, `BILLING_TRIAL_PLAN`), trial length 14 days, 10-month yearly price and the 50% founding offer are taken from `marketing.ts` and the README; confirm the production environment uses them.
- Billing records retention, application-log and proxy-log retention, and deletion-log retention are operator settings, not fixed in code.
- Staff confidentiality, training, penetration testing and similar organisational measures (placeholders in DPA Annex 2).
- Whether the website will show the Terms/Privacy links at sign-up and record acceptance: the signup page does not currently reference terms or privacy (none found in `web/app`); consider adding acceptance text.
- Aggregated/anonymised use of customer data: the code has no such feature, so the terms say we do not do it.
