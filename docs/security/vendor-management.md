# Vendor management policy

The software sends data to third parties only when the operator or the customer configures them.
`docs/legal/subprocessors.md` is the inventory (template, to be completed per regional stack); this policy says how
vendors are chosen and reviewed.

## Before onboarding a vendor

1. State what data it receives (see `docs/privacy/data-map.md`) and in which region it processes it. A vendor that cannot
   process in the customer's data region is not enabled for that region.
2. Obtain its security evidence (SOC 2 report or ISO 27001 certificate, pen-test summary) and a DPA with sub-processor
   terms; record any transfer mechanism (SCCs) with counsel.
3. Add it to the sub-processor list and notify customers as the customer contract requires.

## Current vendors (by configuration)

| Vendor | Used for | Data | Always on? |
|---|---|---|---|
| AWS (Terraform stack) | Hosting, database, backups, logs | All customer data, in the region's stack | Yes (if deployed there) |
| SMTP provider | Alert e-mails | Recipient address, alert text | If e-mail alerts are used |
| Paddle or Stripe | Billing | Company id, plan; billing contact held by the provider | If billing is on |
| Anthropic / OpenAI | AI analyst narration | User question, computed facts (no credentials) | Only if configured and not opted out; `ollama` / `none` avoid it |
| Sentry (optional, `SENTRY_DSN`) | Error reports | Scrubbed: no bodies, headers, cookies, users, e-mails or local variables | Only if configured |
| OTLP backend (optional, `OTEL_EXPORTER_OTLP_ENDPOINT`) | Traces | Route templates, SQL text without parameters | Only if configured |
| GitHub, Dependabot, Trivy | Source and CI | Source code, no customer data | Yes |

## Review

**Owner to do:** review each vendor yearly (new report, incidents, region, sub-processors) and record the outcome; remove
vendors that are no longer used and delete their keys. Dependency-level vendors (open-source packages) are covered by
`pip-audit` and Dependabot on every build.