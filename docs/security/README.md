# Security policies (SOC 2 readiness, 3.3)

Short policies that describe what the system **does today**. Items an organisation must still do are marked
**Owner to do**. Nothing here claims a certification; it is the evidence base for one.

| Policy | Topic |
|---|---|
| [access-control.md](access-control.md) | Who can do what: roles, authentication, SSO / MFA, API keys, secrets, offboarding |
| [change-management.md](change-management.md) | How code reaches production: review, CI gates, migrations, releases |
| [incident-response.md](incident-response.md) | Detect, triage, contain, notify, learn |
| [backup-dr.md](backup-dr.md) | Backups, restore tests, RPO / RTO targets |
| [vendor-management.md](vendor-management.md) | Sub-processors and how they are assessed |
| [logging-monitoring.md](logging-monitoring.md) | Logs, metrics, traces, health, alarms, what is never logged |
| [sso.md](sso.md) | SSO, MFA and SCIM guide (3.1) |

Related: [../deployment.md](../deployment.md) (regions), [../privacy/data-map.md](../privacy/data-map.md),
[../../infra/terraform/README.md](../../infra/terraform/README.md), [../../SECURITY.md](../../SECURITY.md) (reporting).