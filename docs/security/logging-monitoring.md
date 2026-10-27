# Logging and monitoring

## Logs

- Format: `LOG_FORMAT=json` (default when `APP_ENV=production`) or `text`. One JSON object per line with `ts` (UTC),
  `level`, `logger`, `message`, `request_id`, `company_id`, `user_id`.
- `X-Request-ID`: a caller-supplied id is kept only if it is 8-64 characters of `A-Z a-z 0-9 . _ -`; otherwise a new id is
  generated. It is echoed in the response header and is on every log line of the request.
- **Never logged:** request bodies, headers, query strings (the access line has the method, the route template, the status
  and the duration), passwords, tokens, keys, e-mail addresses. A redaction filter on the log handler masks bearer tokens,
  JWTs, API keys, `password=` / `token=` style pairs, connection-string passwords and e-mail addresses in every message and
  stack trace, including those of libraries. Database errors are logged without bound parameters.
- uvicorn's own access log is replaced by this line (it would contain raw paths and query strings).
- Ship the container's stdout to your log store (CloudWatch in the Terraform stack, encrypted, `log_retention_days`).

## Metrics (`/metrics`, Prometheus)

Off by default. `METRICS_ENABLED=true` requires `METRICS_TOKEN` (24+ characters) and the scraper sends
`Authorization: Bearer <token>`; without it the endpoint answers 404. The worker serves its own metrics on
`WORKER_METRICS_PORT` (bound to `WORKER_METRICS_HOST`, default 127.0.0.1; private network only).

| Metric | Type | Labels |
|---|---|---|
| `scdt_http_request_duration_seconds` | histogram | method, route template |
| `scdt_http_requests_total` | counter | method, route template, status class |
| `scdt_http_errors_total` (5xx) | counter | method, route template |
| `scdt_job_duration_seconds` | histogram | job, outcome |
| `scdt_integration_sync_failures_total` | counter | integration type, status (FAILED / PARTIAL) |
| `scdt_webhook_delivery_failures_total` | counter | outcome (RETRY / FAILED) |

No company, user or raw-path label exists (cardinality and privacy). With several uvicorn workers set
`PROMETHEUS_MULTIPROC_DIR`.

## Tracing and error reporting (optional)

`OTEL_ENABLED=true` with the standard `OTEL_EXPORTER_OTLP_ENDPOINT` instruments FastAPI, SQLAlchemy and `requests`
(probes and `/metrics` excluded). `SENTRY_DSN` enables Sentry with `send_default_pii=False`, no local variables, no request
bodies, and a `before_send` scrubber. The app starts and works without either.

## Health

| Endpoint | Meaning |
|---|---|
| `GET /health/live` | The process answers; touches nothing (used by the load balancer and container health check) |
| `GET /health/ready` | 200 / 503 with `database`, `redis`, `worker` states only (no hosts or messages). The worker beats every 30 s into `job_runs`; `WORKER_HEARTBEAT_MAX_AGE_SECONDS` (default 300) decides "stale". A missing/stale worker fails readiness only with `HEALTH_REQUIRE_WORKER=true` |
| `GET /health` | The original check (database), unchanged |

## Alarms (Terraform)

API 5xx count, unhealthy containers, database CPU and free storage, backup errors -> SNS topic (`alarm_email`).

## Owner to do

Connect the alarm topic to a monitored channel, set up a Prometheus/Grafana (or CloudWatch) dashboard and an alert on the
error-rate and latency histograms, and retain logs for the audit period (default 365 days).