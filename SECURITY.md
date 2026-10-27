# Security Policy

We take the security of Supply Chain Digital Twin and of our customers' data seriously. Thank you
for helping keep it safe.

## Reporting a vulnerability

**Please do not report security issues in public GitHub issues, discussions or pull requests.**

Email **security@YOUR-COMPANY-DOMAIN** with the subject line `SECURITY: <short summary>`. Please
include:

- the affected component (API endpoint, dashboard page, script) and version or commit
- steps to reproduce, or a proof of concept
- the impact you believe it has (for example, reading another company's data)
- any logs, requests or screenshots that help, with real customer data removed

You can expect:

| Step | Target time |
|---|---|
| Acknowledgement of your report | 2 business days |
| Initial assessment and severity rating | 5 business days |
| Fix or mitigation for critical and high-severity issues | 30 days |
| Notice to you before public disclosure | always |

We will keep you informed while we work on it, and credit you in the release notes if you wish.

## Scope

In scope:

- this repository's API (`main.py`, `api/`, `core/`, `security/`, `ai/`), dashboard and scripts
- **tenant isolation**: any way for one company's users to read or change another company's data,
  including through the AI assistant, is treated as critical
- authentication, sessions, roles and rate limiting
- secrets or customer data leaking through logs, backups, error messages or release packages

Out of scope:

- denial-of-service through very high traffic volume
- reports from automated scanners with no demonstrated impact
- social engineering of staff or customers
- vulnerabilities in third-party services that we do not operate

## Safe harbour

We will not take legal action against good-faith research that:

- only uses accounts you own, or test companies you created
- does not access, change or keep other customers' data beyond what is needed to show the issue,
  and stops as soon as you can show it
- does not degrade service for others
- gives us reasonable time to fix the issue before any disclosure

## Supported versions

Security fixes are applied to the latest release. Customers on self-hosted deployments should
upgrade to the latest release, then run `py -m alembic upgrade head`.

## Our security practices

The README's "Security model" section describes tenant isolation, authentication, roles and
auditing. On the engineering side:

- secrets live only in environment variables; the app refuses to start with a missing, short or
  placeholder `JWT_SECRET_KEY`
- database backups are encrypted (`BACKUP_ENCRYPTION_KEY`) and never contain password hashes or
  session tokens
- pre-commit hooks scan for secrets (detect-secrets) and block `.env`, backup and log files
- release archives are built from an allowlist and re-scanned for secrets before they ship
- every pull request runs the test suite, including the tenant-isolation tests, along with
  linting and secret scanning
