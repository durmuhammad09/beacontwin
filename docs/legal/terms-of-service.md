# BeaconTwin Terms of Service (DRAFT)

> **DRAFT - NOT YET REVIEWED BY A LAWYER. DO NOT PUBLISH.** Written from what the software does, to shorten the lawyer's work. Items in [square brackets] must be completed or decided by counsel.

**Placeholders in this file:** [LEGAL ENTITY NAME], [REGISTERED ADDRESS], [EFFECTIVE DATE], [GOVERNING LAW AND COURTS], [ARBITRATION / DISPUTE FORUM, if any], [LIABILITY CAP AMOUNT/MULTIPLE], [NOTICE PERIOD FOR CHANGES], [HOSTING PROVIDER, REGION], [SUPPORT HOURS AND CHANNEL, if promised], [PAYMENT DETAILS FOR BANK TRANSFER]

---

## 1. Who we are and what this is

1.1 BeaconTwin ("**we**", "**us**") is operated by [LEGAL ENTITY NAME], [REGISTERED ADDRESS], based in Shaheed Benazirabad, Sindh, Pakistan. Contact: beacontwin.sales@gmail.com, WhatsApp +92 304 8230266.

1.2 BeaconTwin is a cloud software service (the "**Service**") that models a business's supply chain: stock, suppliers, demand, purchase orders, risk, forecasts, scenarios and an optional AI assistant. It is for businesses and organisations, not for consumers.

1.3 These terms, together with any order form, invoice or written agreement signed with us (an "**Order Form**"), form the agreement (the "**Agreement**") between us and the organisation that signs up (the "**Customer**"). If an Order Form conflicts with these terms, the Order Form wins for that point. The Privacy Policy and, where it applies, the Data Processing Addendum are part of the Agreement.

1.4 The person who signs up confirms they have authority to bind the Customer.

## 2. Accounts and roles

2.1 **Creating an account.** Signing up through the website creates a company workspace and its first user, the Owner. Self sign-up requires the Owner to confirm their email address by a one-time link. A sign-up whose only user has not confirmed their email within 72 hours is deleted automatically.

2.2 **Roles.** Each user has one role, and what they can do depends on it:

- **Owner**: everything, including adding and removing users, changing roles, billing, single sign-on and SCIM settings, data export, retention settings and deleting the account.
- **Admin**: manages data and settings, and can view users and the audit log; cannot manage users or billing.
- **Buyer**: reads everything and creates and manages purchase orders and the Buyer's own saved scenarios; cannot change settings or users.
- **Viewer**: read-only.

(Roles are enforced by the Service; the Customer chooses who holds which role.)

2.3 **Security of access.** The Customer is responsible for its users, for keeping credentials, API keys, webhook secrets and SCIM tokens confidential, and for everything done through them. The Service offers multi-factor authentication (TOTP) and single sign-on; we recommend the Customer enables them. Tell us promptly if you suspect unauthorised access.

2.4 **Accurate information.** The Customer will give accurate sign-up and billing information and keep it current.

2.5 **Supplier portal.** The Customer may invite its suppliers' staff to a limited supplier portal. Those people are the Customer's invitees; the Customer is responsible for deciding to invite them and for the business data they can see (their own orders).

## 3. Free trial

3.1 New workspaces start with a 14-day free trial of the Growth plan limits [confirm this is still the intended trial plan].

3.2 When the trial ends and no plan has been bought or put in place by us, the workspace becomes **read-only** (see section 8). Nothing is deleted because a trial ends.

3.3 We may limit or refuse more than one trial to the same organisation.

## 4. Plans and limits

4.1 We offer the plans described on our website at the time of purchase (currently Starter, Growth and Enterprise). Each plan has limits, which as of this draft are:

| Plan | Products | Locations | Users | AI questions per month | Integrations |
|---|---|---|---|---|---|
| Starter | 500 | 3 | 3 | 300 | No |
| Growth | 5,000 | 15 | 15 | 3,000 | Yes |
| Enterprise | Unlimited | Unlimited | Unlimited | Unlimited | Yes |

4.2 The Service enforces limits where data is created. Reaching a limit blocks creating more of that item (and AI questions beyond the monthly amount) until the Customer upgrades or removes items; existing data stays available. AI question allowances are counted per calendar month in UTC.

4.3 Extra paid seats may raise a plan's included user count. Enterprise terms (price, volumes, security terms) are agreed in an Order Form.

4.4 We may change plan contents for new purchases. For existing paying Customers, a change that materially reduces what they bought applies from their next renewal and with notice under section 20.

## 5. Fees, invoicing and payment

5.1 **Price.** Fees are those shown on our website for the Customer's region and chosen plan (monthly or yearly), or in the Order Form. In Pakistan prices are in Pakistani rupees (PKR); elsewhere in the currency shown at purchase. A yearly plan is charged as the stated number of months (currently ten times the monthly price, i.e. two months free) [confirm]. Any introductory or founding-customer discount applies only as stated in writing and for the stated period.

5.2 **Taxes.** Prices **exclude** sales tax, VAT, GST, withholding tax and similar taxes. The Customer pays them where they apply [lawyer: confirm treatment of withholding tax and Pakistani sales tax on services, and whether tax invoices must be issued]. Where payment is through our payment partner Paddle (section 5.4), Paddle calculates and collects applicable taxes.

5.3 **Bank transfer against an invoice (Pakistan and by agreement).** For customers who do not pay online, we issue an invoice and put the workspace on the invoiced plan up to and including the last paid day (UTC). The Customer pays by bank transfer to [PAYMENT DETAILS FOR BANK TRANSFER] within [PAYMENT TERM] days of the invoice date. Each paid period is recorded in our system. If the next invoice is not paid by the last paid day, the workspace becomes read-only (section 8) until payment is received and we extend the period. Bank charges are the Customer's cost.

5.4 **Online payment through Paddle.** Outside Pakistan (and for customers who prefer it) subscriptions are bought online through Paddle, which acts as **merchant of record**: Paddle sells the subscription to the Customer, collects payment and taxes, issues invoices and handles refunds and chargebacks under Paddle's own terms, which the Customer accepts at checkout. Card and payment details are entered on Paddle's (or, if used, another provider's) hosted pages and never pass through BeaconTwin's systems. We receive only subscription status, plan and seat count. [If Stripe is later used, the seller will be [LEGAL ENTITY NAME], who then handles tax.]

5.5 **Late payment.** Unpaid invoices may lead to read-only mode (section 8) and, after reasonable notice, suspension (section 14). [Lawyer: late-payment interest, if any.]

5.6 **Refunds.** Fees are non-refundable except where the law requires or we agree in writing, or where Paddle's terms provide. [Lawyer: confirm refund policy and consumer-law interaction for any customer who is in fact an individual.]

5.7 **Price changes.** We may change prices for a renewal period by giving at least [NOTICE PERIOD FOR CHANGES] days' notice before that period starts. The Customer may cancel before the change takes effect.

## 6. Renewal and cancellation

6.1 Subscriptions renew automatically for the same period (monthly or yearly) unless cancelled before the renewal date. Invoiced plans are extended only when the next invoice is paid; if it is not, the workspace becomes read-only as in 5.3.

6.2 The Owner can cancel online subscriptions in the billing portal (Billing page), or the Customer can email us to cancel an invoiced plan. Cancellation takes effect at the end of the paid period; the Customer keeps access until then.

6.3 After the paid period ends the workspace is read-only (section 8). The Customer may delete its account at any time (section 15).

## 7. Customer data

7.1 **Ownership.** As between us and the Customer, the Customer owns all data it or its users put into or generate in the Service from its own data ("**Customer Data**"): products, suppliers, stock, demand, orders, forecasts, scenarios, settings and users' details. We claim no ownership of Customer Data.

7.2 **Licence to us.** The Customer grants us a limited licence to host, copy, process and display Customer Data only to provide the Service, keep it secure, support the Customer, and meet legal obligations, as the Customer instructs through its use of the Service.

7.3 **No use of Customer Data for other purposes.** We do not use Customer Data to train AI models, we do not sell it, and the Service has no feature that aggregates or benchmarks one customer's data with others. We do not use Customer Data in aggregated or anonymised form for our own analytics or product marketing. [If the owner later wants to do so, this clause and the Privacy Policy must change first.] We keep operational information about the Service (security and audit logs, error and performance data, billing records) that identifies users only as described in the Privacy Policy.

7.4 **Customer responsibilities.** The Customer is responsible for the lawfulness and accuracy of Customer Data, and for having the right to give it to us, including any personal data of its staff, suppliers or contacts. The Customer should not upload special categories of personal data (such as health data) or payment card numbers; the Service is not designed for them.

7.5 **Personal data.** For personal data in Customer Data we act as the Customer's processor; for account and billing data we act as controller. See the Privacy Policy and, for EU/UK customers, the Data Processing Addendum.

7.6 **Public data feeds.** If enabled, the Service uses public external information (for example disaster alerts or news feeds the Customer configures) to flag supplier risk. We do not send Customer Data to those feeds; matching happens inside the Service. These feeds are third-party content "as is".

## 8. Read-only mode after a subscription ends

8.1 When a trial has ended without a plan, a subscription is cancelled and its paid period has ended, is paused or has expired, or an invoiced plan has passed its last paid day, the workspace becomes **read-only**.

8.2 In read-only mode the Customer can still sign in, view and export all its data and manage billing, change its password and run calculations that do not store data (such as forecasts and simulations). Creating, changing or deleting data is blocked. Scheduled alert and synchronisation jobs for the workspace do not run. **We do not delete or hide Customer Data because a subscription has ended.**

8.3 Access to full functionality resumes when a valid plan is in place. A subscription that is only "past due" while the payment provider retries a payment keeps write access during that retry period.

8.4 We may delete a workspace that has been read-only for more than [RETENTION PERIOD AFTER LAPSE, e.g. 12 months] after giving the Owner at least [30] days' written notice. [Lawyer/owner: today the software never deletes lapsed workspaces automatically; decide whether to keep this right.]

## 9. Acceptable use

9.1 The Customer and its users must not:

(a) break the law or infringe others' rights through the Service;
(b) upload malware, or attempt to probe, scan or test the Service's security without our written permission (responsible disclosure is welcome via the contact in SECURITY.md);
(c) access another customer's data, or try to bypass roles, plan limits or rate limits;
(d) overload the Service, or use automation other than the documented public API and webhooks;
(e) resell the Service or let people outside the Customer's organisation (other than invited supplier-portal users) use it;
(f) reverse engineer or copy the Service except as the law permits;
(g) send the Service personal data it has no right to give us, or special-category data or card numbers (7.4);
(h) configure outbound webhooks, news feeds or integrations to attack other systems. The Service blocks private addresses, but the Customer remains responsible for what it configures.

9.2 **Integrations.** Connecting an ERP or e-commerce system (for example Shopify, Business Central, NetSuite) is the Customer's choice and instruction. The Customer must keep the right to connect it and remains bound by that vendor's terms. Integration credentials are stored encrypted; the Customer should also revoke our access on the other system when it ends the connection.

## 10. Our service and intellectual property

10.1 We own the Service, its software, design, content and marks (including the name BeaconTwin). The Customer receives a non-exclusive, non-transferable, revocable right to use the Service for its internal business during the term.

10.2 Feedback the Customer gives may be used by us without obligation.

10.3 The Service includes open-source components under their own licences.

## 11. Confidentiality

11.1 Each party will keep the other's non-public information (for Customer: Customer Data and its business information; for us: non-public technical, security and pricing information) confidential, use it only for the Agreement, and share it only with staff, advisers and subprocessors who need it and are bound to confidentiality.

11.2 This does not cover information that is public, already known, independently developed, or lawfully received from others, nor disclosure required by law or authority (with notice where lawful).

11.3 This section survives for [3] years after the Agreement ends, and for trade secrets and Customer Data for as long as they stay confidential.

## 12. Security

12.1 We use technical and organisational measures appropriate to the risk. Those the software provides are described in the Privacy Policy section 9 and, for EU/UK customers, Annex 2 of the Data Processing Addendum. Examples: tenant isolation by company, hashed passwords, optional multi-factor authentication and SSO, encrypted backups, audit logging, rate limiting.

12.2 We do not hold SOC 2, ISO 27001 or any other security certification. Nothing on our website or in marketing should be read as claiming one.

12.3 We will notify the Customer without undue delay after becoming aware of a breach of security affecting its personal data, as set out in the Data Processing Addendum, and cooperate in the response.

12.4 No system is perfectly secure. The Customer must use the security features available to it.

## 13. Availability and support

13.1 We aim to keep the Service running but **offer no uptime guarantee or service level (SLA) unless one is agreed in an Order Form.** The Service may be unavailable for maintenance, updates, provider outages or reasons outside our control.

13.2 Support is by email and WhatsApp [SUPPORT HOURS AND CHANNEL, if promised], on a reasonable-efforts basis unless an Order Form says otherwise.

13.3 Our targets for backup and recovery are internal goals, not promises: logical backups are taken daily and kept for 35 days by default; the recovery targets in our operational documents are 15 minutes (point-in-time recovery) or 24 hours (logical backup) data loss and 4 hours to restore. [Lawyer: decide whether to mention targets at all; recommend not promising them.]

13.4 **Hosting.** The Service is hosted with [HOSTING PROVIDER, REGION]. Each region runs as an independent stack; a company's data stays in the region where it registered (see Privacy Policy).

## 14. AI features and decision support

14.1 The Service includes an AI analyst and forecasting, risk, simulation and recommendation tools. These produce estimates and suggestions from the Customer's own data. They are **decision support only**. They may be wrong, incomplete or out of date, particularly if the underlying data is. The Customer must check results before acting and remains responsible for all business decisions (including purchasing, stock, supplier and pricing decisions).

14.2 By default answers are produced by the Service's own rules without an external AI provider. If an AI provider is enabled (a locally hosted model run by us, or a third-party provider as listed in the subprocessor list), the Service sends it the question and the company facts needed to answer, with personal details such as emails, user names, IP addresses and phone numbers removed or masked; business names (products, suppliers, locations) are sent. Details are in the Privacy Policy. An Owner or Admin can turn off AI narration, tool-calling, or the choice of provider in settings. We do not use Customer Data to train models, and we choose providers whose terms [do not allow training on customer inputs - lawyer/owner to confirm for each provider].

14.3 Numbers in AI answers are checked against the data the model was given; if a number cannot be verified the Service shows the rule-based answer instead. This check reduces but does not remove the risk of error.

14.4 Public risk signals (weather, disasters, news) and tariff, duty and emissions estimates are indicative and based on third-party or user-entered information. Emissions figures are estimates and not an audited report.

## 15. Suspension and termination

15.1 **By the Customer.** The Customer can stop using the Service at any time and cancel as in section 6. The Owner can delete the account (15.5).

15.2 **By us for cause.** We may suspend access (in whole or part) immediately if needed to protect the Service or others, for suspected or actual breach of section 9, or for unpaid fees after notice. We will tell the Customer why where reasonable and restore access once the cause is resolved. We may terminate the Agreement on written notice if a material breach is not fixed within [30] days of notice, or immediately for serious or repeated breach or legal necessity.

15.3 **By us for convenience.** [Lawyer: decide whether we may end the Service for a Customer with [90] days' notice and a refund of prepaid unused fees.]

15.4 **Effect.** On termination the Customer's right to use the Service ends, and unpaid fees remain due.

15.5 **Export and deletion.** Before leaving, the Owner can download a full export of the company's data (ZIP of JSON and CSV files; credentials such as passwords and secrets are exported as "[redacted]"). The Owner can request deletion of the account from the Privacy page (it needs the Owner's password, MFA code if on, and typing the company name). The workspace is locked immediately (only Owners can sign in, read, export or cancel) and, unless cancelled, **permanently deleted after a 30-day grace period** (configurable by us, default 30 days). Deletion removes all of the company's data; we keep only a deletion log (former company id, region, dates and row counts, no personal data). Encrypted backups containing the data are overwritten as they expire, by default within 35 days of deletion. Where a paid online subscription exists, we cancel it on deletion; the Customer should check that nothing further is billed.

15.6 Anything we are required by law to keep (such as invoices and tax records) may be kept for the legally required period.

## 16. Warranties and disclaimer

16.1 Each party confirms it has authority to enter the Agreement.

16.2 We will provide the Service with reasonable skill and care and substantially as described in our documentation.

16.3 **Except as stated, the Service is provided "as is" and "as available".** To the extent the law allows, we disclaim all other warranties, express or implied, including merchantability, fitness for a particular purpose, non-infringement, and that the Service will be uninterrupted or error-free, or that forecasts, risk scores, AI answers or recommendations will be accurate or achieve any business result. [Lawyer: check this is enforceable in each target law.]

## 17. Limitation of liability

17.1 Nothing limits liability that cannot be limited by law (for example for fraud, or death or personal injury caused by negligence).

17.2 Subject to 17.1, neither party is liable for indirect or consequential loss, loss of profit, revenue, goodwill or anticipated savings, or loss of data that could have been avoided by using the export function, arising from the Agreement.

17.3 Subject to 17.1, each party's total liability for all claims arising from the Agreement in any 12 months is limited to [LIABILITY CAP AMOUNT/MULTIPLE, e.g. the fees paid or payable in that period].

17.4 The Customer is responsible for decisions made using the Service and for losses from wrong or incomplete data it entered.

## 18. Indemnity

18.1 The Customer will defend and indemnify us against third-party claims arising from (a) Customer Data or its use in breach of the Agreement or law, or (b) the Customer's breach of section 9.

18.2 We will defend and indemnify the Customer against third-party claims that the Service, used as permitted, infringes that third party's intellectual property rights, provided the Customer promptly notifies us, lets us control the defence and cooperates. We may modify or replace the Service, or end it and refund prepaid fees for the unused period.

18.3 [Lawyer: confirm these are appropriate for each market and add conduct-of-claims wording.]

## 19. Data protection

19.1 Each party will comply with data-protection laws that apply to it. The Privacy Policy describes our roles and handling. Where the GDPR, UK GDPR or similar laws apply to Customer Data, the Data Processing Addendum applies and forms part of the Agreement.

19.2 We process Customer's personal data in the region where the Customer's workspace was created, and do not move it to another region [hosted at HOSTING PROVIDER, REGION].

## 20. Changes to these terms and the Service

20.1 We may update these terms. For material changes we will give at least [NOTICE PERIOD FOR CHANGES] days' notice by email to the Owner or in the Service before they apply to existing Customers. If the Customer does not agree, it may cancel before the change takes effect. Continued use after that date means acceptance.

20.2 We may improve, add or remove features. We will not remove a feature a Customer relies on without reasonable notice where practicable.

## 21. General

21.1 **Governing law and disputes.** [GOVERNING LAW AND COURTS: suggest the laws of Pakistan and the courts of [CITY], Sindh, for Pakistani customers. For customers in the USA, Canada and the EU, the lawyer should decide whether the same law applies, whether to use arbitration, and what mandatory local consumer or data laws override.] [ARBITRATION / DISPUTE FORUM, if any.]

21.2 **Entire agreement; severability; waiver.** The Agreement is the whole agreement on its subject. If a term is unenforceable the rest stays valid. Not enforcing a right is not a waiver.

21.3 **Assignment.** The Customer may not assign the Agreement without our consent. We may assign it to a successor of our business with notice.

21.4 **Force majeure.** Neither party is liable for failure caused by events beyond reasonable control (including power, network or hosting provider failures, natural disaster, government action).

21.5 **Notices.** We send notices to the Owner's email in the Service, and the Customer sends them to beacontwin.sales@gmail.com. [Add a legal notice address once [REGISTERED ADDRESS] is known.]

21.6 **Export controls and sanctions.** The Customer will not use the Service in breach of applicable export and sanctions laws. [Lawyer: confirm.]

21.7 **Third parties.** No third party has rights to enforce the Agreement.

21.8 **Language.** The English version prevails. [Add local-language versions if needed.]

## 22. Contact

[LEGAL ENTITY NAME], [REGISTERED ADDRESS], Shaheed Benazirabad, Sindh, Pakistan
Email: beacontwin.sales@gmail.com | WhatsApp: +92 304 8230266

*Effective date: [EFFECTIVE DATE]*
