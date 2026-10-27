# Deployment: regional stacks and data residency (3.2)

Customers in the EU, the UK and Canada often require that their data stays in their region. The application
supports this by running **one complete, independent stack per region** from the same code. Nothing is shared
between stacks: no database, no storage, no backups, no queue, no cache, no signing keys.

```
                eu.app.example.com                          na.app.example.com
   +--------------------------------------+    +--------------------------------------+
   | API + dashboard + worker              |    | API + dashboard + worker              |
   | DEPLOYMENT_REGION=eu                  |    | DEPLOYMENT_REGION=na                  |
   | PostgreSQL (EU)   backups (EU bucket) |    | PostgreSQL (CA/US) backups (NA bucket)|
   | SMTP / LLM / billing: EU endpoints    |    | SMTP / LLM / billing: NA endpoints    |
   +--------------------------------------+    +--------------------------------------+
                 no replication, no shared services, no cross-region calls
```

## What the code enforces

- `companies.region` is stamped with the stack's `DEPLOYMENT_REGION` when a company registers.
- A stack only serves companies of its own region. For any other company it refuses (HTTP 403) password and SSO
  sign-in, MFA, token refresh, existing access tokens, API keys and SCIM tokens; the nightly jobs, retention purge,
  hard deletes and scheduled ERP syncs skip it. This is defence in depth against a backup restored into the wrong
  region or a misconfigured shared database: such rows exist but are never served.
- `DEPLOYMENT_REGION` is validated at start-up (`eu`, `na`, `uk`, `ca`, `eu-west`...); a malformed value stops the
  API and the worker.

What the code cannot enforce is the infrastructure: that the database, backups, logs and providers of the EU stack
really are in the EU. That is the checklist below.

## Per-region checklist

| Component | Per region | Notes |
|---|---|---|
| DNS | `eu.app.example.com`, `na.app.example.com` (API and dashboard) | Customers bookmark their region. A global landing page may link to the regions; it must not proxy data. |
| `DEPLOYMENT_REGION` | `eu` / `na` / `uk` / `ca` | Must be set before migration 0018 (existing companies are backfilled with it). |
| PostgreSQL | One database in the region | No logical or physical replication to another region. Read replicas only inside the region. |
| Backups | `scripts/backup_db.py` to storage in the region; `BACKUP_ENCRYPTION_KEY` per region | Rotation: `py scripts/backup_db.py prune` daily (deletes backups older than `BACKUP_RETENTION_DAYS`, default 35). |
| Secrets | `JWT_SECRET_KEY`, `API_KEY_PEPPER`, `SSO_ENCRYPTION_KEY`, `INTEGRATIONS_ENCRYPTION_KEY`, `BACKUP_ENCRYPTION_KEY` | **Different per region**, so a token or key of one region is meaningless in another. |
| Rate-limit storage | `RATE_LIMIT_STORAGE_URI` (e.g. Redis) in the region | Holds IPs and API key prefixes briefly. |
| Logs / monitoring | Log storage in the region | Logs carry ids and error classes, not personal data, but IPs reach reverse-proxy logs. |
| Email (alerts) | `SMTP_HOST` of a provider with a data centre in the region | Alert emails contain product names and figures. |
| LLM (AI analyst) | `AI_PROVIDER=ollama` with `OLLAMA_HOST` in the region, or `none` | Prompts contain company facts and the user's question. The hosted providers (`anthropic`, `openai`) use their default API endpoints, which this version cannot point at a regional endpoint: enable them in a region only if their terms (and your DPA annex) cover the transfer. |
| Billing | Paddle / Stripe account; the merchant of record is global | Only the company id and plan go to the provider; the provider holds the billing contact. |
| Webhooks, Slack / Teams, ERP | Configured by the customer | The customer chooses where its own data goes; document it in their DPA annex. |
| Worker | `py worker.py` in the region | Runs the nightly jobs, the privacy job and the syncs for the region's companies only. |

## Moving a company to another region

There is no online migration and no cross-region call. The move is an offline export / import performed by the
operator with the customer's written instruction:

1. The owner exports the data (`POST /privacy/export`, or the Privacy page) as a record of what was moved.
2. The operator copies the company's rows from the source database (same tables as the export, but including the
   columns the export redacts are NOT needed: users set new passwords, re-enrol MFA, API keys / SCIM tokens /
   webhook secrets / integration credentials are re-created) and loads them into the target region's database with
   `region` set to the target region. Ids are re-assigned; keep a mapping.
3. The owner verifies the target stack, then schedules deletion on the source stack
   (`POST /privacy/delete-account`); after the grace period the source rows are hard-deleted and the source
   backups rotate out after `BACKUP_RETENTION_DAYS`.

Until an import tool exists, step 2 is a manual, scripted job; plan it as a professional-services task.

## Account deletion and backups

- `POST /privacy/delete-account` locks the company at once and schedules the hard delete after
  `DELETION_GRACE_DAYS` (default 30). The nightly privacy job then deletes every company row, the users and the
  company, and records a `company_deletion_log` row (no personal data).
- Backups taken before the hard delete still contain the company until they rotate out: run
  `py scripts/backup_db.py prune` daily so nothing is older than `BACKUP_RETENTION_DAYS`. If you ever restore a
  backup, re-delete the companies listed in `company_deletion_log` whose `deleted_at` is after the backup's date
  before letting anyone sign in.
- The response to the deletion request states the backup retention (`backups_expire_at`), so the customer knows
  the final date their data leaves your systems.

## Upgrading an existing installation to 3.2

1. Decide which region the existing installation is (`na` if it runs in North America) and set `DEPLOYMENT_REGION`.
2. `py -m alembic upgrade head` (migration 0018 backfills every company with that region).
3. To add a second region, deploy a new stack with its own database, keys and `DEPLOYMENT_REGION`; new EU customers
   register there. Existing customers that must move follow "Moving a company to another region".

## Operations (3.3)

Per region, also provide: a daily `scripts/backup_db.py` run (the Terraform stack schedules it; docker-compose has a
`backup` service) and `prune`; a monitored `/health/ready`; and the alarms described in
[security/logging-monitoring.md](security/logging-monitoring.md). Infrastructure as code for AWS is in
[../infra/terraform](../infra/terraform/README.md). Backup, restore and RPO / RTO: [security/backup-dr.md](security/backup-dr.md).
