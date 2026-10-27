# Change management policy

## Process

1. Every change is made on a branch and merged by pull request. **Owner to do:** enable branch protection (required
   review, required status checks, no force-push) on the main branch; the repository does not enforce it by itself.
2. CI (`.github/workflows/ci.yml`) must pass before merge:
   - `ruff` (style, bugs, security rules) and `detect-secrets`; no tracked `.env`, backups, logs or keys;
   - the full test suite (tenant isolation, roles, security, migrations on PostgreSQL);
   - migrations apply, match the models (`alembic check`), downgrade to base and upgrade again;
   - `pip-audit` on the dependencies and Trivy on the built container image (HIGH / CRITICAL with a fix fail);
   - the restore test (a sample database is backed up, restored into a fresh one and compared);
   - the release package builds and passes its own scan.
3. Dependabot opens weekly update PRs for pip, GitHub Actions, Docker and Terraform; security advisories are patched
   out of band.
4. Database changes are **only** Alembic migrations with a working downgrade, written to be re-runnable. Old migrations are
   never edited.
5. New endpoints must come with role tests and tenant-isolation tests (enforced by the existing suites).

## Release and deployment

- Releases are versioned (`VERSION` in `main.py`, `APP_VERSION` in the dashboard) with an "Upgrading" note in the README
  for every behaviour change; `scripts/package_release.py` builds and scans the package.
- Infrastructure is changed only through Terraform (`infra/terraform`), reviewed like code; `terraform plan` output is
  attached to the PR. ECS deploys use a circuit breaker with automatic rollback.
- The container runs `alembic upgrade head` on start. Take a backup (or confirm the last one) before a release that
  contains a migration.
- Rollback: redeploy the previous image tag; if a migration must be undone, `alembic downgrade <previous>` (each has one)
  after confirming no data would be lost.

## Emergency changes

A fix for an active incident may be merged with one reviewer after the fact; record it in the incident ticket and review
it within two working days.

## Owner to do

Keep a change log of production deployments (who, what, when, ticket). The CI run and the Terraform apply log are the
evidence; retain them for the audit period.