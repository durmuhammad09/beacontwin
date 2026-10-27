# Backup and disaster recovery policy

## What is backed up

| Layer | What | How | Retention |
|---|---|---|---|
| Managed database | Everything (all tables, credentials included) | RDS automated backups with **point-in-time recovery**, Multi-AZ standby (Terraform: `db_backup_retention_days`, default 14) | 14 days (max 35) |
| Logical backup | All business tables, **without credentials** | `scripts/backup_db.py` daily (EventBridge task in AWS; the `backup` service in docker-compose), Fernet-encrypted with `BACKUP_ENCRYPTION_KEY`, then copied to a private versioned KMS-encrypted S3 bucket in the same region | `BACKUP_RETENTION_DAYS` (default 35) |
| Secrets | Application keys | AWS Secrets Manager (recovery window 30 days). `BACKUP_ENCRYPTION_KEY` must also be escrowed offline | n/a |
| Infrastructure | Everything above as code | Terraform in git | git history |

The logical backup deliberately omits password hashes, MFA secrets, API keys, webhook endpoints, integration credentials,
SSO configuration and SCIM tokens. After restoring **from a logical backup** users have no usable password (they use
"forgot password" or SSO), and owners create new API keys, webhooks, integrations and SSO settings. A restore from the
database's point-in-time recovery has none of these gaps and is the preferred path for a full disaster.

## Targets

| | Target | Basis |
|---|---|---|
| **RPO** (data loss), database loss or corruption | **15 minutes** | RDS point-in-time recovery (transaction logs shipped every ~5 minutes) |
| **RPO**, loss of the whole region's database service and its backups | **24 hours** | the daily logical backup (copy it to a second location: owner to do, see below) |
| **RTO** (time to restore service) | **4 hours** | restore a new RDS instance from PITR or a logical backup, run Terraform, repoint the service |
| **RTO**, single container / zone failure | **minutes** | ECS replaces tasks; Multi-AZ database fails over automatically |

These are targets set by the operator, not measured guarantees; replace them with measured values after the first drill.
Data residency still applies: a recovery stays in the region (`docs/deployment.md`).

## Restore procedures

Logical backup (`scripts/restore_db.py`):

```
py scripts/restore_db.py verify backup_X.scdtbk                       # validates the file and the key, prints row counts
py scripts/restore_db.py restore backup_X.scdtbk --target-url postgresql://user:pw@host/newdb --upgrade-head
```

The target must be an **empty** database; the schema is created at the backup's revision, all rows are loaded in one
transaction, row counts are compared with the backup's footer, and any mismatch rolls everything back. Then set
`DATABASE_URL` to the new database, start the API and worker, and re-delete the companies in `company_deletion_log`
deleted after the backup was taken (privacy rule).

Point-in-time recovery: restore the RDS instance to a new instance at the chosen time (console or CLI), update the
`DATABASE_URL` secret and redeploy.

## Testing (evidence)

- **Every CI run** executes `scripts/restore_test.py`: seeds a sample database, backs it up, restores it into a fresh
  database and compares every table's row count (`restore-test` job).
- `tests/test_observability.py` covers the restore (round trip, non-empty target refused, wrong key, rollback).
- **Owner to do:** a restore drill at least twice a year from a real backup into a scratch database
  (`scripts/restore_test.py --no-seed --source-url <copy> --target-url <empty>` or the commands above); record the date, the
  time it took (the measured RTO) and the result.
- **Owner to do:** copy the S3 backups to a second account / bucket **in the same region** (cross-account protection against
  account compromise), and keep an offline copy of `BACKUP_ENCRYPTION_KEY`. Without the key the backups cannot be read.