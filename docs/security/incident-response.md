# Incident response policy

## Detect

Signals available in the system: CloudWatch alarms (5xx, unhealthy containers, database CPU / storage, failed backup),
`/health/ready`, Sentry errors (if configured), Prometheus metrics (error rate, sync and webhook failures), the audit log
(`audit_logs`), and customer or researcher reports (`SECURITY.md`).
**Owner to do:** subscribe a monitored mailbox / pager to the alarm topic (`alarm_email`), and name the on-call person.

## Severity

| Level | Examples | Target response |
|---|---|---|
| SEV1 | Suspected data breach, cross-tenant exposure, credentials leaked, full outage | Immediately; 24x7 |
| SEV2 | Major feature down, backups failing, security control broken | Within 4 hours |
| SEV3 | Degraded performance, single customer affected | Next business day |

## Steps

1. **Triage.** Open an incident record; assign an incident lead; note the time (UTC) and the request ids involved (every
   response carries `X-Request-ID`, and every log line has it with company and user ids).
2. **Contain.** Revoke what is exposed: deactivate users, revoke API keys, rotate the affected secret (see
   access-control.md), disable a webhook endpoint or integration, block the source at the load balancer; if needed scale the
   API to zero. A company can be locked by an owner request (deletion lock) or deactivated (`is_active`).
3. **Investigate.** Use structured logs (filter by `request_id`, `company_id`, `user_id`), the audit log, VPC flow logs and
   CloudTrail. Logs contain no secrets or e-mail addresses by design, so they can be shared with the team.
4. **Eradicate and recover.** Fix, deploy through the normal pipeline (emergency path allowed), restore data from backup /
   point-in-time recovery if needed (backup-dr.md).
5. **Notify.** If personal data was affected: inform the affected customers (controllers) **without undue delay**, and
   support them in notifying the authority within 72 hours (GDPR Art. 33; Canadian and US state rules differ). The
   customer contract (DPA, `docs/legal/dpa-template.md`) states the commitment; counsel decides the wording.
6. **Learn.** Within five working days write a blameless post-mortem: timeline, root cause, what worked, actions with
   owners; add a test or an alarm for the cause.

## Owner to do

Contact list (lead, deputy, legal, DPO, customer-communication owner), a customer notification template, and a yearly
tabletop exercise. Record each incident and exercise as evidence.