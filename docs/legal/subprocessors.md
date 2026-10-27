# Subprocessor list - TEMPLATE

> **TEMPLATE - NOT REVIEWED. Needs review by a qualified lawyer before publication.** This is an engineering
> inventory of the third parties the software can send data to, prepared to help counsel. It is not legal advice
> and makes no statement about the adequacy of any transfer mechanism. Fill in the bracketed fields per regional
> stack (see `docs/deployment.md`); delete rows for services you do not enable.

Last updated: [date] - Applies to: [Product name] [region: EU / North America / UK / Canada]

| Subprocessor | Service | Data processed | Location of processing | When used | Transfer mechanism |
|---|---|---|---|---|---|
| [Cloud / hosting provider, e.g. ...] | Hosting of the API, dashboard, worker, PostgreSQL database, backups | All customer data | [region, e.g. Frankfurt, DE / Toronto, CA] | Always | [n/a - in region / SCCs / ...] |
| [Email / SMTP provider] | Alert emails (`SMTP_HOST`) | Recipient email addresses, alert text (product names, figures) | [location] | When an alert rule uses EMAIL | [ ] |
| Paddle.com Market Ltd ([confirm entity]) | Merchant of record, subscription billing (`BILLING_PROVIDER=paddle`) | Company id, plan, seats; the provider collects the billing contact and payment data directly | [location per Paddle's terms] | When billing is on with Paddle | [ ] |
| Stripe ([confirm entity]) | Subscription billing (`BILLING_PROVIDER=stripe`) | As above | [location per Stripe's terms] | When billing is on with Stripe | [ ] |
| Anthropic ([confirm entity]) | AI analyst narration / tool calling (`AI_PROVIDER=anthropic`) | The user's question and computed company facts (products, risk figures); no passwords or credentials | [location per provider terms] | Only if the operator configures it and the company has not opted out (Settings: AI provider) | [ ] |
| OpenAI ([confirm entity]) | As above (`AI_PROVIDER=openai`) | As above | [location per provider terms] | As above | [ ] |
| [Rate-limit / cache provider, e.g. managed Redis] | `RATE_LIMIT_STORAGE_URI` | Client IP or API key prefix as a short-lived counter key | [region] | When configured (else in process memory) | [ ] |
| [Log / monitoring provider] | Application and proxy logs | User / company ids, IPs in proxy logs | [region] | If used | [ ] |
| [DNS resolver] | SSO domain verification (TXT lookup) | The customer's email domain | [ ] | When an owner verifies a domain | [ ] |

## Not subprocessors (customer-directed transfers)

The customer chooses and configures these destinations; data goes there on the customer's instruction:

- Slack / Microsoft Teams incoming webhooks set on alert rules.
- Outbound webhook endpoints (`/webhook-endpoints`).
- ERP / e-commerce systems connected as integrations (Business Central, NetSuite, Shopify, CSV folders).
- The customer's identity provider (OIDC / SAML SSO, SCIM).
- A self-hosted Ollama server (`AI_PROVIDER=ollama`) run by the operator in the region is part of the hosting, not a
  separate subprocessor.

## No analytics

The product uses no analytics, advertising or tracking services (see `docs/privacy/data-map.md`, "Cookies, consent
and analytics"). Adding one requires updating this list and the consent design first.

## Changes

[Describe how customers are notified of new subprocessors (e.g. 30 days' notice by email / a subscription page) and
how they can object - per the DPA.]
