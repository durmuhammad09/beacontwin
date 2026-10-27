# Access control policy

Applies to the product (customer users) and to the operators of a deployment.

## Customer users (implemented)

- **Tenant isolation.** Every business row has `company_id`; the company always comes from the signed token, never the
  request. `tests/test_tenant_isolation.py` covers every endpoint.
- **Roles.** `OWNER` (users, billing, SSO, privacy), `ADMIN` (data and settings), `VIEWER` (read only). The role is read
  from the database on every request, so a change or deactivation applies at once. `tests/test_roles.py` fails if a write
  route lacks a role check.
- **Authentication.** Argon2 password hashes; 30-minute access tokens; rotating 7-day refresh tokens (reuse revokes all
  sessions); rate-limited sign-in; optional TOTP MFA; SSO (OIDC / SAML) and SCIM provisioning/deprovisioning (3.1).
- **API keys.** Created by an OWNER, scoped read or admin, stored as an HMAC, shown once, revocable, never able to reach
  users, billing, SSO or key management.
- **Audit trail.** Every authenticated request is written to `audit_logs` (user or API key id, company, method, path,
  status, IP). Owners and admins can read it; retention is configurable per company (`/privacy`).

## Operators (implemented in code / infrastructure)

- **Secrets** live only in environment variables, supplied from AWS Secrets Manager in the Terraform stack
  (`infra/terraform/aws/modules/secrets`); the application refuses to start with weak keys. `.env`, backups and keys are
  blocked from git by `.gitignore`, a pre-commit hook and CI.
- **Least privilege in AWS.** The execution role reads only this stack's secrets; the API and worker roles have no AWS
  permissions; the backup role may only put objects under `backups/` (`modules/iam`).
- **Network.** The database and Redis are in private subnets, reachable only from the application security group; only
  the load balancer is public (HTTPS, TLS 1.2+).
- **Metrics** (`/metrics`) are disabled unless `METRICS_ENABLED=true` and then need a bearer token.

## Owner to do

- Enforce MFA / SSO for all staff accounts on the cloud account, the source repository and the CI provider.
- Grant production access by named role (not shared accounts); review the list at least quarterly and record it.
- Offboarding: remove the leaver from the identity provider, cloud account, repository and Sentry/monitoring tools on the
  last day; rotate any shared secret they could read.
- Rotation: JWT secret (signs everyone out), `API_KEY_PEPPER` (invalidates all API keys: avoid), `SSO_ENCRYPTION_KEY` /
  `INTEGRATIONS_ENCRYPTION_KEY` (supported with the `_OLD` variables and `scripts/rotate_integration_keys.py`), database
  password (change in Secrets Manager and redeploy). Rotate at least yearly and after any suspected exposure.
- Enable CloudTrail, AWS Config and GuardDuty in the account (account-level, not in this stack).